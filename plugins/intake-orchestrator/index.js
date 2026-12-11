import { execFile, spawn } from "node:child_process";
import { existsSync, appendFileSync, readFileSync, writeFileSync, renameSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join, resolve, basename } from "node:path";
import { promisify } from "node:util";
import { homedir } from "node:os";

const execFileAsync = promisify(execFile);

// ---- Paths (ALL relative to the workspace, so Jarvis can be cloned) ----
const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const SCRIPTS = join(WORKSPACE, "scripts", "intake");
const RECEIVE = join(SCRIPTS, "receive-message.py");
const INBOUND_SCAN = join(SCRIPTS, "inbound_scan.py");
const GUARDRAIL_INBOUND = join(SCRIPTS, "guardrail_inbound.py");
const EXTRACT_MEDIA = join(SCRIPTS, "extract_media.py");
const WIKI_ARCHIVER = join(SCRIPTS, "archive-wiki.py");
const CONTEXT_INJECT = join(SCRIPTS, "inject-context.py");
const LIB = join(WORKSPACE, "scripts", "lib");
const RESOLVE_USER_LANG = join(LIB, "resolve_user_language.py");
const INTENT_SERVER = process.env.INTENT_SERVER_URL || "http://127.0.0.1:8766";
const UPDATE_LANGUAGE_STATE = join(WORKSPACE, "scripts", "tools", "update_language_state.py");
const INTENT_DETECT_TIMEOUT_MS = 5000;

const SCAN_OUT_DIR = join(WORKSPACE, "logs", "inbound-scans");
const EXTRACT_OUT_DIR = join(WORKSPACE, "logs", "inbound-extracts");
const LANGUAGE_STATE_FILE = join(WORKSPACE, "logs", "language-state.json");
const LANGUAGE_PENDING_FILE = join(WORKSPACE, "logs", "language-state-pending.jsonl");
const LOG_FILE = join(WORKSPACE, "logs", "intake-orchestrator.log");
const MEDIA_REJECTIONS_FILE = join(WORKSPACE, "logs", "media-rejections.json");
const SCAN_RESULTS_FILE = join(WORKSPACE, "logs", "scan-results.json");
const ACK_STATE_FILE = join(WORKSPACE, "logs", "intake-ack-state.json");

const LANGUAGE_FRESH_MS = 24 * 60 * 60 * 1000;
const EXTRACTION_FRESH_MS = 180000; // only inject extractions started within this window
const PREPARE_WAIT_MS = 60000;     // how long agent_turn_prepare waits for extraction (bounded by EXTRACTION_FRESH_MS)
const EXTRACTION_TIMEOUT_MS = 300000; // 5 min, matches the python run timeout

// The gateway's PATH resolves `python3` to /usr/bin/python3 (system Python),
// which does NOT have the workspace dependencies (docling, sherpa-onnx,
// piper, PyMuPDF...). Use the project venv (~/.venv), portable across hosts;
// override with JARVIS_PYTHON if the venv lives elsewhere.
const PYTHON = process.env.JARVIS_PYTHON || `${WORKSPACE}/.venv/bin/python3`;

// ---- Stage flags (enable/disable each stage independently) ----
function stageFlags(api) {
  // OpenClaw exposes the plugin's own config block (plugins.entries.<id>.config)
  // via api.pluginConfig; api.config is the full OpenClaw config (no .stages).
  const cfg = (api && (api.pluginConfig || api.config)) || {};
  const s = (cfg.stages) || {};
  return {
    receive: s.receive !== false,
    scan: s.scan !== false,
    guardrailInbound: s.guardrailInbound === true,
    extract: s.extract !== false,
    archive: s.archive !== false,
    inject: s.inject !== false,
  };
}

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function readJson(file) {
  try {
    return JSON.parse(readFileSync(file, "utf8"));
  } catch (_) {
    return {};
  }
}

function writeJsonAtomic(file, data) {
  try {
    const tmp = `${file}.tmp`;
    writeFileSync(tmp, JSON.stringify(data));
    renameSync(tmp, file);
  } catch (e) { log(`writeJsonAtomic failed (${file}): ${e?.message}`); }
}

function writeMediaRejection(sessionKey, userNote, stage) {
  const state = readJson(MEDIA_REJECTIONS_FILE);
  state[sessionKey] = { rejected: true, userNote, stage, at: Date.now() };
  writeJsonAtomic(MEDIA_REJECTIONS_FILE, state);
}

function writeScanResults(sessionKey, scanResultPaths) {
  const state = readJson(SCAN_RESULTS_FILE);
  state[sessionKey] = { paths: scanResultPaths, at: Date.now() };
  writeJsonAtomic(SCAN_RESULTS_FILE, state);
}

function hashPath(path) {
  let h = 0;
  for (let i = 0; i < path.length; i++) {
    h = (h * 31 + path.charCodeAt(i)) | 0;
  }
  return (h >>> 0).toString(36);
}

function collectMediaPaths(event) {
  const paths = [];
  const seen = new Set();
  const media = Array.isArray(event.media) ? event.media : [];
  for (const fact of media) {
    const p = fact && (fact.path || fact.url);
    if (typeof p === "string" && p.trim() && !seen.has(p)) {
      seen.add(p);
      paths.push(p);
    }
  }
  return paths;
}

// ---- Slow-extraction acknowledgment (2026-11-12) ---------------------------
// If media extraction takes longer than ~45s, the user must get a neutral
// acknowledgment so silence is never ambiguous. Sent directly via the CLI,
// independent of the LLM. Exactly once per queued entry.
const SLOW_EXTRACT_ACK_MS = 45000; // 2026-11-13: ack only if extraction is STILL running after 45s (was 10s — fired on every slow pipeline, e.g. the 04:28 triple-message incident)
const GUARDRAIL_INBOUND_TIMEOUT_MS = 30000; // 10s was SIGTERM-ing every run (fail-open); 30s restores the pre-2026-11-12 budget
// Localized slow-extract ack texts (2026-11-13): the language is the one
// detected for the CURRENT message (logs/language-state.json state.detected,
// written by receive-message.py at message_received), falling back to the
// user default language. Same priority as the [Language context] rule.
const SLOW_EXTRACT_ACK_TEXTS = {
  fr: "Bien reçu, je traite ta demande. Je reviens dès que c'est prêt.",
  en: "Got it, I'm working on it. I'll get back to you as soon as it's ready.",
  de: "Verstanden, ich kümmere mich darum. Ich melde mich, sobald es fertig ist.",
  es: "Recibido, lo estoy procesando. Te respondo en cuanto esté listo.",
  it: "Ricevuto, ci sto lavorando. Ti rispondo appena è pronto.",
  pt: "Recebido, estou processando. Respondo assim que estiver pronto.",
  nl: "Begrepen, ik ga ermee aan de slag. Ik laat het je weten zodra het klaar is.",
  ja: "受け付けました。準備ができ次第ご連絡します。",
  zh: "已收到，正在处理，准备好后马上回复你。",
  ar: "تم الاستلام، أعمل على طلبك وسأعود إليك بمجرد أن يصبح جاهزًا.",
  ko: "접수했습니다. 준비되는 대로 다시 연락드리겠습니다.",
  ru: "Получил, занимаюсь вашим запросом. Вернусь с ответом, как только он будет готов.",
};
const SLOW_EXTRACT_ACK_FALLBACK_LANG = "en";

function e164FromSessionKey(sessionKey) {
  if (typeof sessionKey !== "string") return "";
  const m = sessionKey.match(/(?:direct|dm|chat):([+\d][\d\s()-]*)$/i);
  return m ? m[1].replace(/[\s()-]/g, "") : "";
}

function slowExtractAckText(lang) {
  return SLOW_EXTRACT_ACK_TEXTS[lang] || SLOW_EXTRACT_ACK_TEXTS[SLOW_EXTRACT_ACK_FALLBACK_LANG];
}

function detectedAckLanguage() {
  // Same priority as the [Language context] line: the language DETECTED for
  // the current message (fresh), else the user default language.
  try {
    const state = readJson(LANGUAGE_STATE_FILE);
    const detected = state.detected;
    if (detected && detected.language && detected.at &&
        (Date.now() - detected.at) < LANGUAGE_FRESH_MS) return detected.language;
    return state.user_default_language || "";
  } catch (_) {
    return "";
  }
}

function sendSlowExtractAck(sessionKey) {
  const target = e164FromSessionKey(sessionKey);
  if (!target) {
    log(`slow-extract ack: no E.164 target in sessionKey=${sessionKey}`);
    return;
  }
  const text = slowExtractAckText(detectedAckLanguage());
  execFile(
    "openclaw",
    ["message", "send", "--channel", "whatsapp", "--target", target, "-m", text],
    { timeout: 30000 },
    (err, stdout, stderr) => {
      const out = `${stdout || ""}\n${stderr || ""}`;
      const delivered = /sent via gateway|message id:|delivered/i.test(out);
      if (err && !delivered) log(`slow-extract ack send failed: ${err.message}`);
      else log(`slow-extract ack sent to ${target}${err ? " (non-zero exit but delivered)" : ""}`);
    }
  );
}

// ---- Stage 2a: SCAN (portier) ----
async function runInboundScan(path) {
  const scanOut = `${SCAN_OUT_DIR}/${hashPath(path)}.json`;
  try {
    const { stdout, stderr } = await execFileAsync(
      PYTHON, [INBOUND_SCAN, path, "--out", scanOut],
      { timeout: EXTRACTION_TIMEOUT_MS, maxBuffer: 20 * 1024 * 1024 }
    );
    if (stderr) log(`scan stderr: ${path} -> ${stderr.trim().slice(0, 300)}`);
    let result;
    try {
      result = JSON.parse(stdout);
    } catch (_) {
      log(`invalid JSON from inbound_scan.py for ${path}`);
      return { path, rejected: true, rejectionStage: "scan", userNote: "I can't process this file." };
    }
    if (result.rejected) {
      log(`REJECTED (${result.rejection_stage}): ${path} -> ${String(result.rejection_detail).slice(0, 160)}`);
      return {
        path, rejected: true,
        rejectionStage: result.rejection_stage,
        userNote: result.user_note || "I can't process this file.",
      };
    }
    return { path, rejected: false, scanResultPath: scanOut, scan: result };
  } catch (err) {
    log(`scan error: ${path} -> ${err.message}`);
    return { path, rejected: true, rejectionStage: "scan", userNote: "I can't process this file." };
  }
}

// ---- Stage 2b: SCAN (semantic verdict) ----
// execFileAsync ignores its `input` option (that option only exists on the
// sync variants), so the guard script used to block forever on stdin and die
// at the 30s timeout. spawn + explicit stdin write is the real fix.
function runGuardrailInbound(message) {
  return new Promise((resolveP) => {
    const child = spawn(PYTHON, [GUARDRAIL_INBOUND], { stdio: ["pipe", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    let settled = false;
    const finish = (result) => {
      if (!settled) { settled = true; clearTimeout(killer); resolveP(result); }
    };
    const killer = setTimeout(() => {
      child.kill("SIGKILL");
      finish({ action: "allow", reasons: [`guardrail inbound timeout (${GUARDRAIL_INBOUND_TIMEOUT_MS / 1000}s, fail-open)`], llm_used: false, technical: true });
    }, GUARDRAIL_INBOUND_TIMEOUT_MS);
    child.stdout.on("data", (d) => { stdout += d; });
    child.stderr.on("data", (d) => { stderr += d; });
    child.on("error", (err) => finish({ action: "allow", reasons: [`guardrail inbound error: ${err.message}`], llm_used: false, technical: true }));
    child.on("close", (code) => {
      try {
        finish(JSON.parse(stdout));
      } catch (_) {
        finish({ action: "allow", reasons: [`guardrail inbound error: exit=${code} ${stderr.trim().slice(0, 200)}`], llm_used: false, technical: true });
      }
    });
    child.stdin.write(message);
    child.stdin.end();
  });
}

async function _unusedRunGuardrailInbound(message) {
  try {
    const { stdout } = await execFileAsync(
      PYTHON, [GUARDRAIL_INBOUND], { input: message, timeout: GUARDRAIL_INBOUND_TIMEOUT_MS, maxBuffer: 4 * 1024 * 1024 }
    );
    const r = JSON.parse(stdout);
    return r;
  } catch (err) {
    const timedOut = err && (err.killed || /timed out|timeout/i.test(err.message || ""));
    const detail = [
      err && err.message,
      err && typeof err.code !== "undefined" ? `exit=${err.code}` : "",
      err && err.signal ? `signal=${err.signal}` : "",
      err && err.stderr ? `stderr=${String(err.stderr).trim().slice(0, 300)}` : "",
    ].filter(Boolean).join(" | ");
    const kind = timedOut ? `guardrail inbound timeout (${GUARDRAIL_INBOUND_TIMEOUT_MS / 1000}s, fail-open)` : "guardrail inbound error";
    log(`${kind}: ${detail}`);
    return { action: "allow", reasons: ["guardrail unavailable (disabled/error)"] };
  }
}

// ---- Stage 3: EXTRACT (vestiaire) ----
async function runExtractMedia(path, scanResultPath) {
  const extractOut = `${EXTRACT_OUT_DIR}/${hashPath(path)}.json`;
  try {
    const extractArgs = [EXTRACT_MEDIA, path];
    if (scanResultPath) extractArgs.push("--scan-result", scanResultPath);
    extractArgs.push("--out", extractOut);
    const { stdout, stderr } = await execFileAsync(
      PYTHON, extractArgs,
      { timeout: EXTRACTION_TIMEOUT_MS, maxBuffer: 20 * 1024 * 1024 }
    );
    if (stderr) log(`extract stderr: ${path} -> ${stderr.trim().slice(0, 300)}`);
    let result;
    try {
      result = JSON.parse(stdout);
    } catch (_) {
      log(`invalid JSON from extract_media.py for ${path}`);
      return { path, processed: false, text: "" };
    }
    return {
      path,
      processed: !!result.processed,
      text: result.processed && result.text ? result.text : "",
      weight: result.weight,
      extractResultPath: extractOut,
      extract: result,
    };
  } catch (err) {
    log(`extract error: ${path} -> ${err.message}`);
    return { path, processed: false, text: "" };
  }
}

// ---- Stage 4: ARCHIVE (wiki) ----
async function runWikiArchiver(path, extractResultPath, force = false, prompt = "") {
  const args = [WIKI_ARCHIVER, path];
  if (extractResultPath) args.push("--extract-result", extractResultPath);
  if (force) args.push("--force");
  if (prompt) args.push("--prompt", prompt);
  try {
    const { stdout } = await execFileAsync(
      PYTHON, args, { timeout: EXTRACTION_TIMEOUT_MS, maxBuffer: 20 * 1024 * 1024 }
    );
    try {
      return JSON.parse(stdout);
    } catch (_) {
      log(`invalid JSON from archive-wiki.py for ${path}`);
      return { archived: false, error: "invalid output" };
    }
  } catch (err) {
    log(`archive error: ${path} -> ${err.message}`);
    return { archived: false, error: err.message };
  }
}

// ---- Stage 5: INJECT (build context block) ----
async function runContextInject({ lang, langSource, text, rejected, userDefaultLang, sensitive, sensitiveReason }) {
  const args = [CONTEXT_INJECT];
  if (lang) args.push("--lang", lang);
  if (langSource) args.push("--lang-source", langSource);
  if (text) args.push("--text", text);
  if (rejected) args.push("--rejected", rejected);
  if (userDefaultLang) args.push("--user-default-language", userDefaultLang);
  if (sensitive) args.push("--sensitive");
  if (sensitiveReason) args.push("--sensitive-reason", sensitiveReason);
  try {
    const { stdout } = await execFileAsync(
      PYTHON, args, { timeout: 15000, maxBuffer: 4 * 1024 * 1024 }
    );
    return JSON.parse(stdout);
  } catch (err) {
    log(`context inject error: ${err.message}`);
    return { prependContext: null, kind: null };
  }
}


async function resolveUserDefaultLanguage() {
  try {
    const { stdout } = await execFileAsync(
      PYTHON, [RESOLVE_USER_LANG], { timeout: 15000, maxBuffer: 4 * 1024 * 1024 }
    );
    const parsed = JSON.parse(stdout);
    return parsed.user_default_language || "";
  } catch (err) {
    log(`resolve_user_language error: ${err.message}`);
    return "";
  }
}

// ---- Language-intent detection (pipeline, 0 tokens) ----
// The PIPELINE detects the language intention (impose / revert / one_shot) +
// the target language, and passes both to Jarvis in context. Jarvis no longer
// detects anything itself. The intent server is 100% local (bekko embeddings).
async function detectIntent(text) {
  try {
    const res = await fetch(`${INTENT_SERVER}/detect`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
      signal: AbortSignal.timeout(INTENT_DETECT_TIMEOUT_MS),
    });
    if (!res.ok) return null;
    return await res.json();
  } catch (err) {
    log(`intent detect error: ${err.message}`);
    return null;
  }
}

// Apply a state-changing intent (impose / revert) via update_language_state.py.
// one_shot / neutral never touch the permanent state.
async function applyLanguageIntent(intent, language, messageLanguage) {
  if (intent !== "impose" && intent !== "revert") return;
  const args = [UPDATE_LANGUAGE_STATE, "--intent", intent];
  if (intent === "impose" && language) args.push("--reply-language", language);
  if (messageLanguage) args.push("--message-language", messageLanguage);
  try {
    await execFileAsync(PYTHON, args, { timeout: 15000, maxBuffer: 4 * 1024 * 1024 });
    log(`language intent applied: ${intent}${language ? " " + language : ""}`);
  } catch (err) {
    log(`update_language_state error (${intent}): ${err.message}`);
  }
}

// ---- Language context (built from logs/language-state.json, new schema) ----
// The single writer is update_language_state.py. This READER builds the
// [Language context] marker Jarvis sees: the active all-next language (level 2
// of the priority) then the last message's reply language (level 1/3/4/5).
function languageContextLine(turnStartedAt, sessionKey) {
  const state = readJson(LANGUAGE_STATE_FILE);
  const now = Date.now();
  const lines = [];
  const allNext = state.reply_language_to_all_next_messages_state;
  if (allNext && allNext.reply_language && allNext.updated_at) {
    try {
      if (now - allNext.updated_at < LANGUAGE_FRESH_MS) {
        lines.push(
          `The user imposed replies in '${allNext.reply_language}' for all next messages — honor it.`
        );
      }
    } catch (_) {}
  }
  // Language-INTENT detected by the pipeline for the CURRENT message
  // (impose / revert / one_shot). one_shot is passed to Jarvis in context only;
  // impose/revert were already applied to the permanent state at
  // message_received, and are surfaced here so Jarvis knows the new regime.
  const intent = sessionKey ? intents.get(sessionKey) : null;
  if (intent && (Date.now() - intent.at) < LANGUAGE_FRESH_MS) {
    if (intent.intent === "one_shot") {
      lines.push(
        `The user asked to reply in '${intent.language}' for THIS message only — reply in that language for this message, then revert to the normal priority.`
      );
      // one_shot is by definition "for THIS message only": consume it now so it
      // is never re-injected into later turns (including internal announce
      // turns that carry no real user message). Without this, a stale one_shot
      // stayed active for LANGUAGE_FRESH_MS (24h) and leaked into unrelated
      // turns, e.g. replying in the wrong language.
      intents.delete(sessionKey);
    } else if (intent.intent === "impose") {
      lines.push(
        `The user imposed replies in '${intent.language}' for all next messages — honor it.`
      );
    } else if (intent.intent === "revert") {
      lines.push(
        `The user reverted the imposed language; fall back to the detected/user default language.`
      );
    }
  }

  // Prefer the language DETECTED for the CURRENT message (state.detected is
  // written by receive-message.py / extract_media.py at message_received,
  // before this turn). The last entry in state.messages is the PREVIOUS
  // message (Jarvis records the current one only during the turn), so using it
  // here would always lag one message behind.
  const detected = state.detected;
  const detectedFresh =
    detected && detected.language &&
    detected.at && (now - detected.at) < LANGUAGE_FRESH_MS;
  if (detectedFresh) {
    lines.push(
      `Detected language of the user's message: ${detected.language} — reply in THAT language unless the user explicitly asked for another one.`
    );
  } else {
    const messages = Array.isArray(state.messages) ? state.messages : [];
    const last = messages[messages.length - 1];
    if (last && last.reply_language && last.reply_language.language) {
      lines.push(
        `Reply language for this message: ${last.reply_language.language} — reply in THAT language unless the user explicitly asked for another one.`
      );
    }
  }
  const sysDefault = state.system_default_language;
  if (sysDefault) {
    lines.push(`System default language: ${sysDefault}`);
  }
  return lines.length ? "[Language context] " + lines.join(" ") + " [/Language context]" : "";
}

// Wake the root agent when a finished extraction is still queued (the
// placeholder turn was suppressed and no turn drained it). The internal-turn
// message makes agent_turn_prepare inject the extracted text into a new turn.
function wakeRootForQueuedExtraction(sessionKey) {
  log(`wakeRootForQueuedExtraction: sessionKey=${sessionKey}`);
  try {
    const msg = [
      "[internal-turn]",
      "A media message from the user finished processing but was never answered (the placeholder turn was suppressed).",
      "",
      "The extracted text is queued for this session. Reply to the user now, in the user's language, based on the injected context. Never mention internal details.",
      "[/internal-turn]",
    ].join("\n");
    const tmp = `${WORKSPACE}/logs/intake-wake-${Date.now()}.txt`;
    writeFileSync(tmp, msg);
    execFile("openclaw", ["agent", "--agent", "whatsapp", "--session-key", sessionKey, "--message-file", tmp], { timeout: 240000 }, (err) => {
      if (err) log(`wakeRootForQueuedExtraction error: ${err.message}`);
    });
  } catch (e) {
    log(`wakeRootForQueuedExtraction failed: ${e.message}`);
  }
}

export default {
  id: "intake-orchestrator",
  name: "Intake Orchestrator",
  description:
    "Orchestrates the pre-Jarvis intake pipeline: receive (language + media paths), scan (AV + type + size via inbound_scan.py, then semantic verdict via guardrail_inbound.py), extract (extract_media.py), archive (archive-wiki.py), and inject (inject-context.py) the prepared context into Jarvis.",
  register(api) {
    const stages = stageFlags(api);

    // ---- Stage 1: RECEIVE (message_received) ----
    api.on(
      "message_received",
      async (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== "whatsapp") return;
        const sessionKey = ctx.sessionKey;
        const paths = collectMediaPaths(event);

        if (!stages.receive) {
          // Even with receive disabled, still start extraction for media so
          // the pipeline can proceed (receive only does language + collect).
          if (paths.length === 0) return;
        }

        // Record the OpenClaw message id + timestamp for update_language_state.py.
        // Jarvis does NOT know these; the script consumes this pending queue when
        // Jarvis calls it. Written at message_received (primary source).
        if (event.messageId || event.timestamp) {
          try {
            appendFileSync(
              LANGUAGE_PENDING_FILE,
              JSON.stringify({ messageId: event.messageId ?? null, timestamp: event.timestamp ?? Date.now() }) + "\n"
            );
          } catch (e) { log(`language pending append failed: ${e?.message}`); }
        }

        // Language detection on the message TEXT (if any) — MUST run for every
        // message, including text-only ones. Started NOW so it runs in parallel.
        const text = typeof event.content === "string" ? event.content.trim() : "";
        if (stages.receive && text) {
          try {
            await execFileAsync(
              PYTHON, [RECEIVE, "--text", text, ...paths.flatMap((p) => ["--media", p])],
              { timeout: 15000, maxBuffer: 4 * 1024 * 1024 }
            );
          } catch (err) {
            log(`receive error: ${err.message}`);
          }
        }

        // Language-INTENT detection (pipeline, 0 tokens): impose / revert /
        // one_shot + target language. Runs on the message text, in parallel
        // with the media pipeline. impose/revert are applied to the permanent
        // state here; one_shot is passed to Jarvis in context (no state change).
        if (stages.receive && text) {
          const intentRes = await detectIntent(text);
          if (intentRes && intentRes.intent && intentRes.intent !== "neutral") {
            if (sessionKey) {
              intents.set(sessionKey, {
                intent: intentRes.intent,
                language: intentRes.language,
                at: Date.now(),
              });
            }
            if (intentRes.intent === "impose" || intentRes.intent === "revert") {
              await applyLanguageIntent(intentRes.intent, intentRes.language, null);
            }
          }
        }

        if (paths.length === 0) return;
        if (!existsSync(INBOUND_SCAN)) {
          log(`inbound_scan.py not found at ${INBOUND_SCAN}`);
          return;
        }
        log(`message_received: sessionKey=${sessionKey || "?"} media=${paths.length}`);

        // Start the intake pipeline for all media of this message (sequential).
        const pipelinePromise = (async () => {
          const pipelineStart = Date.now();
          const texts = [];
          const scanResults = [];
          const mediaRefs = [];
          let rejection = null;
          let sensitive = false;
          let sensitiveReason = "";
          for (const p of paths) {
            if (!existsSync(p)) {
              log(`skip (not local): ${p}`);
              continue;
            }
            log(`processing: ${p} (t+${Date.now() - pipelineStart}ms)`);

            // Stage 2a: SCAN (portier) — AV + type + size, fail-closed.
            const scanRes = stages.scan ? await runInboundScan(p) : { path: p, rejected: false };
            if (stages.scan) log(`scan done: ${p} (t+${Date.now() - pipelineStart}ms)`);
            if (scanRes.rejected) {
              rejection = scanRes;
              continue;
            }

            // Stage 2b: SCAN (semantic verdict) — only if enabled.
            if (stages.guardrailInbound) {
              const guardrailStart = Date.now();
              log(`guardrail inbound start: ${p} (t+${Date.now() - pipelineStart}ms)`);
              const verdict = await runGuardrailInbound(text || "");
              log(`guardrail inbound done: ${p} (t+${Date.now() - pipelineStart}ms, call=${Date.now() - guardrailStart}ms)`);
              if (verdict.action === "block") {
                rejection = {
                  path: p, rejected: true, rejectionStage: "guardrail",
                  userNote: verdict.message || "I can't process this file.",
                };
                continue;
              }
            }

            // Stage 3: EXTRACT (vestiaire) — only if scan passed.
            const extractRes = stages.extract
              ? await runExtractMedia(p, scanRes.scanResultPath)
              : { path: p, processed: false, text: "" };
            if (stages.extract) log(`extract done: ${p} (t+${Date.now() - pipelineStart}ms)`);
            // Heavy files are NOT extracted (extract_media.py returns
            // processed:false, heavy:true): no text to inject, no auto-archive.
            // Jarvis sees the OpenClaw media placeholder and applies its heavy
            // rule (confirm the intention). Only light files are injected.
            if (extractRes.text) texts.push(extractRes.text);
            if (extractRes.extract?.sensitive) {
              sensitive = true;
              sensitiveReason = extractRes.extract.sensitive_reason || sensitiveReason;
            } else if (extractRes.extract?.metadata?.sensitive) {
              sensitive = true;
              sensitiveReason = extractRes.extract.metadata.sensitive_reason || sensitiveReason;
            }
            if (extractRes.extractResultPath) {
              scanResults.push(extractRes.extractResultPath);
              // Filesystem path is NEVER shown to Jarvis. Expose only a ref =
              // the extract record basename; keep_media.py --ref resolves it.
              const base = basename(extractRes.extractResultPath);
              const ref = base.replace(/\.json$/i, "");
              if (ref) mediaRefs.push(ref);
            }

            // Stage 4: ARCHIVE (wiki) — after extraction, light files only.
            // Heavy files are never archived automatically (explicit keep
            // request required, handled by Jarvis -> whatsapp_wiki).
            if (stages.archive && extractRes.extractResultPath && extractRes.weight !== "heavy") {
              await runWikiArchiver(p, extractRes.extractResultPath);
              log(`archive done: ${p} (t+${Date.now() - pipelineStart}ms)`);
            }
          }
          log(`pipeline finished: ${paths.length} path(s) (t+${Date.now() - pipelineStart}ms)`);
          if (rejection) {
            return { rejected: true, userNote: rejection.userNote, rejectionStage: rejection.rejectionStage };
          }
          return { text: texts.join("\n\n"), scanResultPaths: scanResults, mediaRefs, sensitive, sensitiveReason };
        })();

        if (sessionKey) {
          const q = extractions.get(sessionKey) || [];
          const entry = { promise: pipelinePromise, startedAt: Date.now() };
          q.push(entry);
          extractions.set(sessionKey, q);
          // Wake-up guard (2026-11-11): if the placeholder turn was suppressed
          // (before_agent_reply) and no later turn drains this entry, the
          // extracted text would sit in the queue forever and the user would
          // get silence. After the pipeline resolves, if the entry is still
          // queued, wake the root agent with an internal-turn message so
          // agent_turn_prepare injects the extracted text into a new turn.
          // Slow-extract acknowledgment: if the pipeline is still running
          // after 45s, tell the user the message was received (once).
          entry.ackTimer = setTimeout(() => {
            // 2026-11-13 rule: the ack is sent ONLY if the extraction pipeline
            // is STILL running at the threshold (45s). A resolved pipeline
            // means the answer is imminent — silence is not ambiguous and no
            // waiting message is sent.
            if (entry.ackSent || entry.resolved) return;
            entry.ackSent = true;
            log(`slow-extract ack fired for ${sessionKey} (t+${Date.now() - entry.startedAt}ms)`);
            try {
              const state = readJson(ACK_STATE_FILE);
              state[sessionKey] = { ackSent: true, at: Date.now() };
              writeJsonAtomic(ACK_STATE_FILE, state);
            } catch (e) { log(`ack state write failed: ${e?.message}`); }
            sendSlowExtractAck(sessionKey);
          }, SLOW_EXTRACT_ACK_MS);
          const clearAckTimer = () => {
            if (entry.ackTimer) { clearTimeout(entry.ackTimer); entry.ackTimer = null; }
          };
          pipelinePromise.then(() => {
            entry.resolved = true;
            clearAckTimer();
            const now = extractions.get(sessionKey) || [];
            if (now.includes(entry)) {
              log(`pipeline finished but entry still queued for ${sessionKey}; waking root agent`);
              wakeRootForQueuedExtraction(sessionKey);
            }
          }).catch((e) => { entry.resolved = true; clearAckTimer(); log(`pipeline wake check error: ${e?.message}`); });
        }
      },
      { matcher: ["whatsapp"] },
    );

    // ---- Stage 5: PREPARE + INJECT (agent_turn_prepare) ----
    api.on(
      "agent_turn_prepare",
      async (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== "whatsapp") return;
        const sessionKey = ctx.sessionKey;
        log(`agent_turn_prepare: agentId=${ctx.agentId} sessionKey=${sessionKey} queue=${sessionKey ? (extractions.get(sessionKey)?.length ?? 0) : "n/a"}`);
        if (!sessionKey) return;
        const turnStartedAt = Date.now();
        const langLine = languageContextLine(turnStartedAt, sessionKey);
        const userDefaultLang = await resolveUserDefaultLanguage();
        const pendingQueue = extractions.get(sessionKey);
        if (!pendingQueue || pendingQueue.length === 0) {
          return langLine ? { prependContext: "[system-context]\n" + langLine + "\n[/system-context]" } : undefined;
        }
        // JARVIS-FIX: keep the queue entry until every extraction has actually
        // resolved. A timeout must NOT delete the pending entry, otherwise the
        // extraction result is silently lost and the next turn never receives
        // the injected text (the PDF incident of 2026-10-27).
        const stillPending = [];
        const drained = [];

        // Drain ALL pending extractions for this session (FIFO) and merge them
        // into a single prepend block. OpenClaw may coalesce several inbound
        // messages into ONE turn (steerTargetRunId), so every queued extraction
        // must be injected or the later messages are silently lost.
        const texts = [];
        const scanResultPaths = [];
        const rejections = [];
        const seenScanPaths = new Set();
        const mediaRefs = [];
        let sensitive = false;
        let sensitiveReason = "";
        for (const pending of pendingQueue) {
          if (Date.now() - pending.startedAt > EXTRACTION_FRESH_MS) continue;
          let extraction = null;
          try {
            extraction = await Promise.race([
              pending.promise,
              new Promise((resolve) => setTimeout(() => resolve(null), PREPARE_WAIT_MS)),
            ]);
          } catch (_) {
            extraction = null;
          }
          if (!extraction) {
            // Not resolved yet: keep it queued so the NEXT turn injects it.
            stillPending.push(pending);
            continue;
          }
          drained.push(pending);
          if (extraction.rejected) {
            rejections.push(extraction);
            continue;
          }
          if (extraction.text) texts.push(extraction.text);
          if (extraction.sensitive) {
            sensitive = true;
            sensitiveReason = extraction.sensitiveReason || sensitiveReason;
          }
          for (const sp of extraction.scanResultPaths || []) {
            if (!seenScanPaths.has(sp)) {
              seenScanPaths.add(sp);
              scanResultPaths.push(sp);
            }
          }
          for (const ref of extraction.mediaRefs || []) {
            if (ref && !mediaRefs.includes(ref)) mediaRefs.push(ref);
          }
        }

        // Re-queue anything that has not resolved yet (do not lose it).
        if (stillPending.length) {
          extractions.set(sessionKey, stillPending);
        } else {
          extractions.delete(sessionKey);
        }

        const mediaRefLine = mediaRefs.length
          ? "[Inbound media] " + mediaRefs.map((ref) => `ref=${ref}`).join(" ") + " (use keep_media.py --ref <id> only if the user asks to save/keep this specific file; never a filesystem path)."
          : "";

        if (scanResultPaths.length) {
          writeScanResults(sessionKey, scanResultPaths);
        }

        if (rejections.length && texts.length === 0) {
          const userNote = rejections.map((r) => r.userNote || "I can't process this file.").join(" ");
          writeMediaRejection(sessionKey, userNote, rejections[0].rejectionStage || "media");
          log(`injecting rejection notice into session ${sessionKey} (state written)`);
          const block = await runContextInject({
            lang: null, langSource: null, text: null,
            rejected: userNote, userDefaultLang,
          });
          return {
            prependContext:
              "[system-context]\n" +
              (langLine ? langLine + "\n" : "") +
              (mediaRefLine ? mediaRefLine + "\n" : "") +
              (block.prependContext || "") +
              "\n[/system-context]",
          };
        }

        const text = texts.join("\n\n");
        if (!text) {
          return langLine ? { prependContext: "[system-context]\n" + langLine + "\n[/system-context]" } : undefined;
        }
        log(`injecting extracted text (${text.length} chars, ${texts.length} message(s)) into session ${sessionKey}`);
        const block = await runContextInject({
          lang: null, langSource: null, text, rejected: null, userDefaultLang,
          sensitive, sensitiveReason,
        });
        return {
          prependContext:
            "[system-context]\n" +
            (langLine ? langLine + "\n" : "") +
            (mediaRefLine ? mediaRefLine + "\n" : "") +
            (block.prependContext || "") +
            "\n[/system-context]",
        };
      },
      { matcher: ["whatsapp"] },
    );

    // ---- Placeholder-turn suppression (before_agent_reply) ----
    // When an audio/image arrives, OpenClaw starts Jarvis's turn immediately
    // with the native placeholder "Continue the OpenClaw runtime event." while
    // the intake pipeline is still extracting. Jarvis then burns a full LLM
    // turn replying NO_REPLY, and only the NEXT turn (with the injected text)
    // produces the real answer. Suppress that placeholder turn: if the prompt
    // is exactly the placeholder and an extraction is still pending for this
    // session, short-circuit with silence ({ handled: true }) so the real
    // answer comes from the turn that actually carries the extracted text.
    api.on(
      "before_agent_reply",
      (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== "whatsapp") return;
        const sessionKey = ctx.sessionKey;
        if (!sessionKey) return;
        const body = (event && event.cleanedBody || "").trim();
        const isPlaceholder = body === "Continue the OpenClaw runtime event."
          || body === "" // empty media-only turn: extraction still pending
          || (body.includes("[media attached:") && body.includes("[User sent media without caption]"))
          ;
        if (!isPlaceholder) return;
        const q = extractions.get(sessionKey);
        if (!q || q.length === 0) return;
        const pending = hasPendingExtraction(q);
        if (!pending) return;
        log(`suppressing placeholder turn for ${sessionKey} (extraction pending)`);
        return { handled: true, reason: "placeholder-turn-suppressed" };
      },
      { matcher: ["whatsapp"], eligibleTriggers: ["user"] },
    );
  },
};


export function hasPendingExtraction(queue, now = Date.now(), freshMs = EXTRACTION_FRESH_MS) {
  return Array.isArray(queue) && queue.some(
    (entry) => !entry.resolved && now - entry.startedAt <= freshMs,
  );
}

// Pending pipeline state keyed by sessionKey. message_received starts the
// pipeline (fire-and-forget) and APPENDS to a FIFO queue; agent_turn_prepare
// drains the whole queue (with a timeout) so every inbound message's context is
// injected even when OpenClaw coalesces several messages into a single turn.
const extractions = new Map(); // key: sessionKey -> [{ promise, startedAt }, ...]

// Latest detected language-intent per sessionKey (written at message_received,
// read at agent_turn_prepare to enrich the language context). one_shot is
// passed to Jarvis in context; impose/revert are applied to the state and also
// surfaced so Jarvis knows the new regime.
const intents = new Map(); // key: sessionKey -> { intent, language, at }
