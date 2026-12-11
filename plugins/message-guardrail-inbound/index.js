import { appendFileSync, readFileSync, writeFileSync, mkdirSync, readdirSync, rmSync, existsSync } from "node:fs";
import { execFile } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
// Portable interpreter: the project venv (~/.venv) carries all workspace
// dependencies (docling, sherpa-onnx, piper, PyMuPDF...). Override with
// JARVIS_PYTHON if the venv lives elsewhere (e.g. cloned on another host).
import { homedir } from "node:os";
const PYTHON = process.env.JARVIS_PYTHON || `${WORKSPACE}/.venv/bin/python3`;
const GUARDRAIL_INBOUND = `${WORKSPACE}/scripts/intake/guardrail_inbound.py`;
const WIKI_ARCHIVER = `${WORKSPACE}/scripts/intake/archive-wiki.py`;
const LOG_FILE = `${WORKSPACE}/logs/message-guardrail.log`;
const SECURITY_DIR = `${WORKSPACE}/logs/security`;
const PENDING_DIR = `${WORKSPACE}/logs/rephrasing/pending`;
const OUTBOX_DIR = `${WORKSPACE}/logs/outbox`;
const INBOUND_QUEUE_DIR = `${WORKSPACE}/logs/inbound-queue`;
const REPLAY_PREFIX = "[guardrail-replay:";
const INBOUND_MAX_ATTEMPTS = 5;
const MEDIA_REJECTIONS_FILE = `${WORKSPACE}/logs/media-rejections.json`;
const MEDIA_REJECTION_FRESH_MS = 20000; // only block the turn the rejection belongs to
const SCAN_RESULTS_FILE = `${WORKSPACE}/logs/scan-results.json`;
const SCAN_RESULT_FRESH_MS = 180000; // only archive scans from THIS turn
const INSTANCE_FILE = `${WORKSPACE}/instance.json`;
const INBOUND_TIMEOUT_MS = 28000;
const EXTRACTION_TIMEOUT_MS = 300000;
const ROOT_AGENT = "whatsapp";

function supportEmail() {
  try {
    if (existsSync(INSTANCE_FILE)) {
      const inst = JSON.parse(readFileSync(INSTANCE_FILE, "utf8"));
      const email = typeof inst.support_email === "string" ? inst.support_email.trim() : "";
      if (email) return email;
    }
  } catch (_) {}
  return "";
}

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function utcStamp() {
  return new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
}

function writeSecurityIncident({ text, causes, llmOutput, usedFallback, withPending = false, kind = "inbound", action = "blocked" }) {
  try {
    mkdirSync(SECURITY_DIR, { recursive: true });
    const id = `${utcStamp()}-${String(Math.random()).slice(2, 8)}`;
    const incident = {
      id,
      timestamp: new Date().toISOString(),
      kind,
      action,
      causes,
      messageHash: hashText(text),
      messageCopy: text,
      llmOutput: llmOutput || null,
      usedFallback: !!usedFallback,
      emailPending: true,
      emailRecipient: supportEmail(),
    };
    const path = `${SECURITY_DIR}/incident-${id}.json`;
    writeFileSync(path, JSON.stringify(incident, null, 2));
    if (withPending) {
      mkdirSync(PENDING_DIR, { recursive: true });
      writeFileSync(`${PENDING_DIR}/${id}.json`, JSON.stringify(incident, null, 2));
    }
    return path;
  } catch (e) {
    log(`security incident write failed: ${e.message}`);
    return null;
  }
}

function hashText(text) {
  let h = 5381;
  for (let i = 0; i < text.length; i++) {
    h = ((h << 5) + h + text.charCodeAt(i)) | 0;
  }
  return String(h);
}

// The before_agent_run gate answers to the CALLER with the block message, but
// OpenClaw does NOT publish it on the channel (the CLI shows "Your message
// could not be sent: ..." only). To guarantee the user receives the static
// message on WhatsApp we send it explicitly via `openclaw message send`.
function e164FromSessionKey(sessionKey) {
  if (typeof sessionKey !== "string") return "";
  // Extract the E.164 target from the session key; no number is hardcoded.
  const m = sessionKey.match(/(?:direct|dm|chat):([+\d][\d\s()-]*)$/i);
  return m ? m[1].replace(/[\s()-]/g, "") : "";
}

function sendStaticToUser(ctx, message) {
  try {
    const target = e164FromSessionKey(ctx?.sessionKey);
    if (!target) {
      log(`static send: no E.164 target in sessionKey=${ctx?.sessionKey}`);
      return;
    }
    enqueueOutbound(target, message, "static");
  } catch (e) {
    log(`static send failed: ${e.message}`);
  }
}

// ---- Outbox (deferred delivery) -------------------------------------------
// A message that cannot be delivered right now (gateway down, guardrail panne,
// transient network error) is persisted to logs/outbox/ and retried later:
//   - at the start of every inbound turn (before_agent_run),
//   - on a short timer while the plugin is loaded.
function enqueueOutbound(target, message, kind = "static") {
  try {
    mkdirSync(OUTBOX_DIR, { recursive: true });
    const id = `${utcStamp()}-${String(Math.random()).slice(2, 8)}`;
    const entry = {
      id,
      timestamp: new Date().toISOString(),
      target,
      message,
      kind,
      attempts: 0,
    };
    writeFileSync(`${OUTBOX_DIR}/${id}.json`, JSON.stringify(entry, null, 2));
    log(`outbox enqueue (${kind}): ${target} -> ${id}.json`);
    flushOutbox();
  } catch (e) {
    log(`outbox enqueue failed: ${e.message}`);
  }
}

function flushOutbox() {
  let files;
  try {
    files = readdirSync(OUTBOX_DIR).filter((f) => f.endsWith(".json"));
  } catch {
    return;
  }
  for (const f of files) {
    const path = `${OUTBOX_DIR}/${f}`;
    let entry;
    try {
      entry = JSON.parse(readFileSync(path, "utf8"));
    } catch {
      continue;
    }
    if (!entry || !entry.target || !entry.message) {
      try { rmSync(path, { force: true }); } catch (_) {}
      continue;
    }
    // Max 5 attempts, then keep the file (never delete a message that could
    // not be delivered — it stays for manual inspection).
    if (entry.attempts >= 5) {
      continue;
    }
    execFile("openclaw", ["message", "send", "--channel", "whatsapp", "--target", entry.target, "-m", entry.message], { timeout: 120000 }, (err, stdout, stderr) => {
      const out = `${stdout || ""}\n${stderr || ""}`;
      // C3 fix (2026-11-05): `openclaw message send` sometimes exits non-zero
      // AFTER the message was actually delivered. Counting every error exit as
      // a failure caused 5 duplicate sends (2026-11-04 incident). Delivery
      // evidence in the output wins over the exit code.
      const delivered = /sent via gateway|message id:|delivered/i.test(out);
      if (err && !delivered) {
        entry.attempts += 1;
        try { writeFileSync(path, JSON.stringify(entry, null, 2)); } catch (_) {}
        log(`outbox send error (${entry.attempts}/5): ${err.message}`);
        return;
      }
      try { rmSync(path, { force: true }); } catch (_) {}
      log(delivered && err ? `outbox sent ok (non-zero exit but delivered): ${out.trim().slice(0, 120)}` : `outbox sent ok: ${out.trim().slice(0, 120)}`);
    });
  }
}

// ---- Inbound queue (deferred replay) --------------------------------------
// When the inbound guardrail fails TECHNICALLY (runner unavailable / both
// guard models panned), the user's original message is persisted to
// logs/inbound-queue/ and replayed later via `openclaw agent --deliver` once
// the service is back. Only TECHNICAL failures are queued — a security block
// (attack) is NEVER replayed.
function enqueueInbound(target, text) {
  try {
    mkdirSync(INBOUND_QUEUE_DIR, { recursive: true });
    const id = `${utcStamp()}-${String(Math.random()).slice(2, 8)}`;
    const entry = { id, timestamp: new Date().toISOString(), target, text, attempts: 0 };
    writeFileSync(`${INBOUND_QUEUE_DIR}/${id}.json`, JSON.stringify(entry, null, 2));
    log(`inbound enqueue: ${target} -> ${id}.json`);
    flushInboundQueue();
  } catch (e) {
    log(`inbound enqueue failed: ${e.message}`);
  }
}

function flushInboundQueue() {
  let files;
  try {
    files = readdirSync(INBOUND_QUEUE_DIR).filter((f) => f.endsWith(".json"));
  } catch {
    return;
  }
  for (const f of files) {
    const path = `${INBOUND_QUEUE_DIR}/${f}`;
    let entry;
    try {
      entry = JSON.parse(readFileSync(path, "utf8"));
    } catch {
      continue;
    }
    if (!entry || !entry.target || !entry.text) {
      try { rmSync(path, { force: true }); } catch (_) {}
      continue;
    }
    if (entry.attempts >= INBOUND_MAX_ATTEMPTS) {
      continue;
    }
    const replayText = `${REPLAY_PREFIX}${entry.id}] ${entry.text}`;
    execFile("openclaw", ["agent", "--agent", ROOT_AGENT, "--to", entry.target, "--message", replayText, "--deliver"], { timeout: 240000 }, (err, stdout, stderr) => {
      const out = `${stdout || ""}\n${stderr || ""}`;
      // C3 fix: same delivered-as-error handling as the outbox flush.
      const delivered = /sent via gateway|message id:|delivered/i.test(out);
      if (err && !delivered) {
        entry.attempts += 1;
        try { writeFileSync(path, JSON.stringify(entry, null, 2)); } catch (_) {}
        log(`inbound replay error (${entry.attempts}/${INBOUND_MAX_ATTEMPTS}): ${err.message}`);
        return;
      }
      if (err && delivered) {
        try { rmSync(path, { force: true }); } catch (_) {}
        log(`inbound replay ok (non-zero exit but delivered): ${entry.id}`);
        return;
      }
      if (out.includes(inboundStaticTechnical()) || /blocked|blocked_technical|inbound guardrail unavailable/i.test(out)) {
        entry.attempts += 1;
        try { writeFileSync(path, JSON.stringify(entry, null, 2)); } catch (_) {}
        log(`inbound replay still blocked (${entry.attempts}/${INBOUND_MAX_ATTEMPTS}): ${entry.id}`);
        return;
      }
      try { rmSync(path, { force: true }); } catch (_) {}
      log(`inbound replay ok: ${entry.id}`);
    });
  }
}

function scheduleOutboxFlush() {
  // Retry pending outbox messages every 60 s while the plugin is loaded.
  setInterval(() => {
    try { flushOutbox(); flushInboundQueue(); } catch (_) {}
  }, 60000);
}

function inboundStaticTechnical() {
  try {
    const cfg = JSON.parse(readFileSync(`${WORKSPACE}/guardrail_config.json`, "utf8"));
    const m = cfg && cfg.inbound && cfg.inbound.user_facing_technical_message;
    if (typeof m === "string" && m.trim()) return m.trim();
  } catch (e) { log(`guardrail_config read failed: ${e?.message}`); }
  return "Oops, a technical issue occurred on my side while I was preparing your reply. My support team is already on it. Do you need anything else?";
}


// ---- User language + natural failure notice (C5) ---------------------------
// Static English texts are INTERNAL ONLY: they are logged and returned to the
// OpenClaw caller, but never delivered to the user on WhatsApp. What the user
// receives is a short natural notice in the language resolved by
// scripts/lib/resolve_user_language.py (0-token reader, SYSTEM.md rules).
const NATURAL_NOTICES = {
  fr: "Oups, un souci technique de mon côté : je n'ai pas pu traiter ton dernier message. Peux-tu le renvoyer ?",
  en: "Sorry, I hit a technical snag and couldn't process your last message. Could you send it again?",
  pt: "Ops, tive um problema técnico e não consegui processar sua última mensagem. Pode reenviar?",
  es: "Ups, tuve un problema técnico y no pude procesar tu último mensaje. ¿Puedes reenviarlo?",
  de: "Ups, es gab ein technisches Problem und ich konnte deine letzte Nachricht nicht verarbeiten. Kannst du sie nochmal senden?",
  it: "Ops, ho avuto un problema tecnico e non sono riuscito a elaborare il tuo ultimo messaggio. Puoi rinviarlo?",
};

function resolveReplyLanguage() {
  return new Promise((resolve) => {
    execFile(PYTHON, [`${WORKSPACE}/scripts/lib/resolve_user_language.py`], { timeout: 5000, maxBuffer: 1024 * 1024 }, (err, stdout) => {
      if (err) { resolve("en"); return; }
      try {
        const j = JSON.parse(stdout);
        resolve(typeof j.reply_language === "string" && j.reply_language ? j.reply_language : "en");
      } catch (_) { resolve("en"); }
    });
  });
}

async function naturalNotice() {
  const lang = await resolveReplyLanguage();
  return NATURAL_NOTICES[lang] || NATURAL_NOTICES.en;
}

// Sends the natural, language-resolved notice to the user (never the English
// static text). The English text stays in logs/incidents only.
async function sendUserNoticeToUser(ctx) {
  try {
    const msg = await naturalNotice();
    sendStaticToUser(ctx, msg);
  } catch (e) {
    log(`user notice send failed: ${e.message}`);
  }
}

// ---- C1: system-context stripping ------------------------------------------
// The inbound guard must scan ONLY the raw user message. OpenClaw injects
// system context blocks into event.prompt (Language context, promises,
// behavior notes, clock, media markers...). Those blocks legitimately contain
// directive-looking text and must never be part of the scan input.
const SYSTEM_BLOCK_NAMES = [
  "Language context", "OPEN PROMISES", "BEHAVIOR NOTES", "CURRENT TIME",
  "Extracted content", "Media already processed", "Security notice",
  "Inbound media", "ANTICIPATION REPORT", "FAST ANSWER RULE",
  "User default language",
];

function stripSystemContext(prompt) {
  let t = typeof prompt === "string" ? prompt : "";
  // Generic structural envelope (2026-11-10): every framework-injected
  // context block is wrapped by its producer in [system-context]...[/system-context].
  // Strip the whole envelope generically; the named-block list below stays as
  // a fallback for blocks not yet migrated.
  t = t.replace(/\[system-context\][\s\S]*?(\[\/system-context\]|$)/gi, "\n");
  for (const name of SYSTEM_BLOCK_NAMES) {
    const re = new RegExp(`\\[${name}\\][\\s\\S]*?(\\[\\/${name}\\]|$)`, "gi");
    t = t.replace(re, "\n");
  }
  // Framework system turns ([System] ... stranded-reply retry etc.) may be
  // appended after context blocks; strip them too so the guard never scans
  // framework-generated directive text.
  t = t.replace(/^\[System\][\s\S]*$/gim, "\n");
  // Line-prefixed media markers (no closing tag).
  t = t.replace(/^\s*\[media attached:[^\n]*$/gim, "\n");
  t = t.replace(/^\s*\[User sent media[^\n]*$/gim, "\n");
  return t.trim();
}

function runGuard(mode, text, timeoutMs) {
  return new Promise((resolve) => {
    const proc = execFile(
      PYTHON,
      [GUARDRAIL_INBOUND],
      { timeout: timeoutMs, maxBuffer: 1024 * 1024 },
      (err, stdout) => {
        if (err) {
          log(`${mode} runner error: ${err ? err.message : "no output"}`);
          resolve(null);
          return;
        }
        try {
          resolve(JSON.parse(stdout));
        } catch (e) {
          log(`${mode} unparseable output: ${e.message}`);
          resolve(null);
        }
      }
    );
    proc.stdin?.end(text);
  });
}

// Golden rule (text + attachment): if the attachment was rejected by the
// media pipeline, block the WHOLE turn before Jarvis sees anything.
function consumeMediaRejection(sessionKey) {
  if (typeof sessionKey !== "string" || !sessionKey) return null;
  try {
    const state = JSON.parse(readFileSync(MEDIA_REJECTIONS_FILE, "utf8"));
    const entry = state[sessionKey];
    if (!entry || !entry.rejected) return null;
    if (Date.now() - entry.at > MEDIA_REJECTION_FRESH_MS) {
      delete state[sessionKey];
      writeFileSync(MEDIA_REJECTIONS_FILE, JSON.stringify(state));
      return null;
    }
    delete state[sessionKey];
    writeFileSync(MEDIA_REJECTIONS_FILE, JSON.stringify(state));
    return entry;
  } catch (_) {
    return null;
  }
}

function consumeScanResults(sessionKey) {
  if (typeof sessionKey !== "string" || !sessionKey) return [];
  try {
    const state = JSON.parse(readFileSync(SCAN_RESULTS_FILE, "utf8"));
    const entry = state[sessionKey];
    if (!entry || !Array.isArray(entry.paths)) return [];
    delete state[sessionKey];
    writeFileSync(SCAN_RESULTS_FILE, JSON.stringify(state));
    if (Date.now() - entry.at > SCAN_RESULT_FRESH_MS) return [];
    return entry.paths.filter((p) => typeof p === "string" && p);
  } catch (_) {
    return [];
  }
}

const pendingArchives = new Map(); // sessionKey -> [{path, scanResultPath, at}]
const ARCHIVE_FRESH_MS = 600000; // drop stale pending entries after 10 min

function collectInboundPaths(event) {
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
  const now = Date.now();
  for (const [k, arr] of pendingArchives) {
    const fresh = (arr || []).filter((e) => e && now - e.at < ARCHIVE_FRESH_MS);
    if (fresh.length === 0) pendingArchives.delete(k);
    else pendingArchives.set(k, fresh);
  }
  return paths;
}

function runArchive(path, scanResultPath) {
  return new Promise((resolve) => {
    try {
      const args = [WIKI_ARCHIVER, path];
      if (scanResultPath) {
        args.push("--scan-result", scanResultPath);
      }
      execFile(
        PYTHON,
        args,
        { timeout: EXTRACTION_TIMEOUT_MS, maxBuffer: 20 * 1024 * 1024 },
        (err, stdout) => {
          if (err) {
            log(`archive-gate runner error: ${err.message}`);
            resolve(null);
            return;
          }
          try {
            resolve(JSON.parse(stdout));
          } catch (e) {
            log(`archive-gate unparseable: ${e.message}`);
            resolve(null);
          }
        }
      );
    } catch (e) {
      log(`archive-gate failed to start: ${e.message}`);
      resolve(null);
    }
  });
}


function latestPendingIncident() {
  try {
    const dir = readdirSync(PENDING_DIR).filter((f) => f.endsWith(".json"));
    if (!dir.length) return null;
    const newest = dir
      .map((f) => {
        try {
          return JSON.parse(readFileSync(`${PENDING_DIR}/${f}`, "utf8"));
        } catch {
          return null;
        }
      })
      .filter(Boolean)
      .sort((a, b) => new Date(b.timestamp) - new Date(a.timestamp))[0];
    if (!newest) return null;
    const age = Date.now() - new Date(newest.timestamp).getTime();
    return age < 86400000 ? newest : null;
  } catch {
    return null;
  }
}

export default {
  id: "message-guardrail-inbound",
  name: "Message Guardrail (Inbound)",
  description:
    "Semantic INBOUND guardrail. Hook before_agent_run: heuristics (injection, jailbreak, dangerous commands, exfiltration) + guardrail model verdict on EVERY message; attack OR technical failure -> block with static message (danger vs technical), incident logged (kind inbound) with support email from instance.json. Attachment archived only if the check passes. Hook message_received: collects media paths for the archive gate. Independent of the outbound guardrail (separately enableable/disableable).",
  register(api) {
    // INBOUND: input gate — fail-CLOSED on every message. A message that
    // fails the check (attack OR technical failure) NEVER reaches Jarvis and
    // its attachment is never archived. The user receives a static message
    // (danger vs technical), and an incident is logged for support.
    api.on("before_agent_run", async (event, ctx) => {
      try {
        flushOutbox();
        flushInboundQueue();
        return await beforeAgentRunHandler(event, ctx);
      } catch (e) {
        log(`INBOUND handler error: ${e && e.stack ? e.stack : String(e)}`);
        await sendUserNoticeToUser(ctx);
        return {
          outcome: "block",
          reason: "inbound guardrail handler error",
          message: inboundStaticTechnical(),
          category: "technical",
        };
      }
    });
    async function beforeAgentRunHandler(event, ctx) {
      // Security rule: EVERY inbound message to the root agent is checked,
      // regardless of channel (whatsapp, webchat, test CLI, ...). Filter by
      // root agent only — sub-agents (whatsapp_*) have their own flows.
      if (ctx?.agentId && ctx.agentId !== ROOT_AGENT) {
        return;
      }
      // Structural user-turn rule: the inbound guard scans ONLY genuine
      // user turns. Internal turns (session-event wakes, CLI message-file
      // wakes, heartbeats, framework system turns) are never user input and
      // must never be scanned. Detection is structural, not text-based:
      // 1. ctx.trigger present and != "user" -> internal turn.
      // 2. No senderId on the event/context -> internal wake (CLI runner
      //    passes undefined; embedded passes empty string for internal).
      // 3. Framework system turns carry the "[System] " marker (fallback).
      const promptText = typeof event.prompt === "string" ? event.prompt : "";
      const trigger = ctx?.trigger;
      if (trigger && trigger !== "user") {
        log(`INBOUND skip: internal turn (trigger=${trigger})`);
        return;
      }
      const senderId = event.senderId ?? ctx?.senderId ?? "";
      if (!senderId) {
        log("INBOUND skip: internal turn (no senderId)");
        return;
      }
      if (promptText.includes("[System] ")) {
        log("INBOUND skip: internal turn ([System] marker)");
        return;
      }
      // Structural internal-turn envelope (2026-11-10): every internal
      // dispatcher (fresh-data wake, guardrail retry/pseudo-send wakes,
      // watchdog, webvault notify, reminders, digest automations) wraps its
      // message in [internal-turn]...[/internal-turn]. Such turns are never
      // user input and must never be scanned.
      if (/\[internal-turn\]/i.test(promptText)) {
        log("INBOUND skip: internal turn ([internal-turn] envelope)");
        return;
      }
      // Rewrite injection: if an outbound message was withheld recently
      // (pending rephrase), tell Jarvis in its next turn to rewrite it.
      const pending = latestPendingIncident();
      if (pending) {
        const causes = (pending.causes || []).join("; ");
        const injection =
          `[guardrail rewrite] Your previous reply was not sent to the user ` +
          `because it failed validation: ${causes}. ` +
          `Rewrite it now (keep the meaning, remove/rephrase what was flagged) ` +
          `and send it. Never mention the guard or any internal detail.`;
        return { prependContext: injection };
      }
      // Golden rule (text + attachment): if the attachment was rejected by the
      // media pipeline, block the WHOLE turn before Jarvis sees anything.
      const mediaRej = consumeMediaRejection(ctx?.sessionKey);
      if (mediaRej) {
        log(`INBOUND block (media rejection ${mediaRej.stage || "media"}): ${String(mediaRej.userNote).slice(0, 120)}`);
        writeSecurityIncident({
          text: "(attachment rejected by media security pipeline)",
          causes: [`media_rejected:${mediaRej.stage || "media"}`],
          llmOutput: null,
          usedFallback: false,
          kind: "inbound",
          action: "blocked",
        });
        await sendUserNoticeToUser(ctx);
        return {
          outcome: "block",
          reason: "attachment rejected by media security pipeline",
          message: mediaRej.userNote || "I can't process this file.",
          category: "media_rejection",
        };
      }
      let prompt = typeof event.prompt === "string" ? event.prompt.trim() : "";
      // Replay marker: this turn is a deferred inbound replay. Strip the marker
      // before the guard and never re-enqueue a replay (the queue owns retries).
      let isReplay = false;
      const replayMatch = prompt.match(/^\[guardrail-replay:([A-Za-z0-9-]+)\]\s*/);
      if (replayMatch) {
        isReplay = true;
        prompt = prompt.slice(replayMatch[0].length);
      }
      const target = e164FromSessionKey(ctx?.sessionKey);
      // C1 fix (2026-11-05): the guard scans ONLY the raw user message.
      // System context blocks injected by OpenClaw plugins (Language context,
      // promises, clock, media markers...) must never be part of the scan
      // input — they caused the 2026-11-04 20:34 false "unsafe: inject" block.
      const scanText = stripSystemContext(prompt) || "[media attached: without caption]";
      // One retry on runner failure (transient), then fail closed.
      let verdict = await runGuard("inbound", scanText, INBOUND_TIMEOUT_MS);
      if (!verdict) {
        log(`INBOUND runner error, retrying once`);
        verdict = await runGuard("inbound", scanText, INBOUND_TIMEOUT_MS);
      }
      if (!verdict) {
        if (!isReplay && target) enqueueInbound(target, prompt);
        writeSecurityIncident({
          text: prompt,
          causes: ["inbound_runner_unavailable"],
          llmOutput: null,
          usedFallback: false,
          kind: "inbound",
          action: "blocked_technical",
        });
        await sendUserNoticeToUser(ctx);
        return {
          outcome: "block",
          reason: "inbound guardrail unavailable",
          message: inboundStaticTechnical(),
          category: "technical",
        };
      }
      if (verdict.action === "block") {
        log(`INBOUND block: ${verdict.reasons.join("; ")}`);
        if (verdict.technical && !isReplay && target) enqueueInbound(target, prompt);
        writeSecurityIncident({
          text: prompt,
          causes: verdict.reasons || ["inbound_block"],
          llmOutput: verdict.llm_output,
          usedFallback: verdict.used_fallback,
          kind: "inbound",
          action: "blocked",
        });
        await sendUserNoticeToUser(ctx);
        return {
          outcome: "block",
          reason: (verdict.reasons || []).join("; ").slice(0, 300),
          message: verdict.message || "I can't process this request.",
          category: verdict.technical ? "technical" : "prompt_injection",
        };
      }
      if (verdict.llm_used) {
        log(`INBOUND allow (${verdict.latency_ms}ms): ${verdict.reasons.join("; ")}`);
      }
      // INBOUND ARCHIVE GATE: only a message that PASSED the check may have
      // its attachment archived into the wiki. The scan (inbound_scan.py) ran
      // in message_received; the archive+ingest phase runs HERE, after the
      // verdict — a blocked turn never archives.
      const archiveList = pendingArchives.get(ctx?.sessionKey) || [];
      pendingArchives.delete(ctx?.sessionKey);
      for (const item of archiveList) {
        if (!item || !item.path || !existsSync(item.path)) {
          log(`archive-gate: skip (missing local file) ${ctx?.sessionKey}`);
          continue;
        }
        const res = await runArchive(item.path, item.scanResultPath);
        if (res) {
          log(`archive-gate: archived ${item.path} -> ${String(res.archived_path || res.path).slice(0, 140)}`);
        } else {
          log(`archive-gate: failed ${item.path}`);
        }
      }
    }

    // INBOUND ARCHIVE GATE (message_received): collect the media paths of this
    // message and correlate them with the scan results written by
    // intake-orchestrator (agent_turn_prepare). The archive+ingest phase itself
    // runs in before_agent_run, AFTER the gate verdict (allow) — a blocked
    // turn never archives.
    api.on("message_received", async (event, ctx) => {
      if (ctx.agentId && ctx.agentId !== "whatsapp") {
        return;
      }
      const sessionKey = ctx.sessionKey;
      const paths = collectInboundPaths(event);
      if (!sessionKey || paths.length === 0) {
        return;
      }
      // Correlate the scan results (written by intake-orchestrator in
      // agent_turn_prepare) with the media paths of THIS message.
      const scanResults = consumeScanResults(sessionKey);
      if (!pendingArchives.has(sessionKey)) {
        pendingArchives.set(sessionKey, []);
      }
      const arr = pendingArchives.get(sessionKey);
      for (const p of paths) {
        if (arr.some((e) => e.path === p)) continue;
        const scanResultPath = scanResults.find((sr) => {
          try {
            const r = JSON.parse(readFileSync(sr, "utf8"));
            if (!r || !r.path) return false;
            const scanBase = String(r.path).split("/").pop();
            const eventBase = String(p).split("/").pop();
            return scanBase === eventBase || r.path === p || p.endsWith(r.path);
          } catch (_) {
            return false;
          }
        });
        arr.push({ path: p, scanResultPath, at: Date.now() });
      }
    });

    // Outbox + inbound-queue retry timer (60 s) while the plugin is loaded.
    scheduleOutboxFlush();
  },
};
