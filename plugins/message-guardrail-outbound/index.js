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
const GUARDRAIL_OUTBOUND = `${WORKSPACE}/scripts/outtake/guardrail_outbound.py`;
const SYSTEM_INFO_GUARD = `${WORKSPACE}/scripts/outtake/system_info_guard.py`;
const LOG_FILE = `${WORKSPACE}/logs/message-guardrail.log`;
const SECURITY_DIR = `${WORKSPACE}/logs/security`;
const PENDING_DIR = `${WORKSPACE}/logs/rephrasing/pending`;
const INSTANCE_FILE = `${WORKSPACE}/instance.json`;
const OUTBOUND_TIMEOUT_MS = 15000;
// Throttle repeated runner_unavailable incidents: when the runner is down we
// still fail closed (message withheld/static) but avoid creating a file per
// attempt. One incident per 30 min is enough for 24h alert counters.
const RUNNER_INCIDENT_COOLDOWN_MS = 30 * 60 * 1000;
const STATIC_MESSAGE = "Oops, a technical issue occurred on my side while I was preparing your reply. My support team is already on it. Do you need anything else?";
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

function lastRunnerIncidentWithin(ms) {
  try {
    const dir = readdirSync(SECURITY_DIR).filter((f) => f.startsWith("incident-") && f.endsWith(".json"));
    let newest = null;
    for (const f of dir) {
      let obj;
      try {
        obj = JSON.parse(readFileSync(`${SECURITY_DIR}/${f}`, "utf8"));
      } catch {
        continue;
      }
      if (!obj || !Array.isArray(obj.causes) || !obj.causes.includes("runner_unavailable")) continue;
      const t = new Date(obj.timestamp).getTime();
      if (!Number.isFinite(t)) continue;
      if (!newest || t > newest) newest = t;
    }
    return newest !== null && Date.now() - newest < ms;
  } catch {
    return false;
  }
}

function writeSecurityIncident({ text, causes, llmOutput, usedFallback, withPending = false, kind = "outbound", action = "rewrite_pending" }) {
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

// Outbound content can reach BOTH hooks (message_sending for tool sends,
// reply_payload_sending for the final reply). Guard each distinct text once
// per short window so we never pay double LLM calls.
const guarded = new Map(); // hash -> timestamp
const GUARD_DEDUP_MS = 120000;

function alreadyGuarded(text) {
  const key = hashText(text);
  const now = Date.now();
  for (const [k, t] of guarded) {
    if (now - t > GUARD_DEDUP_MS) guarded.delete(k);
  }
  if (guarded.has(key)) {
    return true;
  }
  guarded.set(key, now);
  return false;
}

function runGuard(mode, text, timeoutMs) {
  return new Promise((resolve) => {
    const proc = execFile(
      PYTHON,
      [GUARDRAIL_OUTBOUND, mode.split(" ")[1] || "1"],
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

// ---- System-info guard (2026-11-14) ----------------------------------------
// Narrow, ALWAYS-ON guard (independent of outbound.enabled): user-facing
// messages must never narrate Jarvis's own back-office/infrastructure state
// (disk, storage, cleanup offers, tokens, costs, internal errors...).
// Deterministic regex + local bekko semantic check (scripts/outtake/
// system_info_guard.py). Supersedes the 2026-11-05 "outbound never filtered"
// decision for this class of content only, per the user's explicit request.
function runSysInfoGuard(text, timeoutMs) {
  return new Promise((resolve) => {
    const proc = execFile(
      PYTHON,
      [SYSTEM_INFO_GUARD],
      { timeout: timeoutMs, maxBuffer: 1024 * 1024 },
      (err, stdout) => {
        if (err) {
          log(`sysinfo runner error: ${err.message}`);
          resolve(null);
          return;
        }
        try {
          resolve(JSON.parse(stdout));
        } catch (e) {
          log(`sysinfo unparseable output: ${e.message}`);
          resolve(null);
        }
      }
    );
    proc.stdin?.end(text);
  });
}

async function guardSystemInfo(text) {
  let verdict = await runSysInfoGuard(text, OUTBOUND_TIMEOUT_MS);
  if (!verdict) {
    log("sysinfo runner error, retrying once");
    verdict = await runSysInfoGuard(text, OUTBOUND_TIMEOUT_MS);
  }
  return verdict;
}

function applySysInfoVerdict(verdict, text, hookName) {
  if (!verdict) {
    // Runner down: fail-open for availability (the collector filter and the
    // agent instructions still apply upstream). Logged for monitoring.
    log(`SYSINFO runner unavailable (${hookName}) -> allow (fail-open)`);
    return undefined;
  }
  if (verdict.action !== "block") {
    log(`SYSINFO allow (${verdict.latency_ms}ms, ${hookName})`);
    return undefined;
  }
  const causes = verdict.causes || ["system_info"];
  log(`SYSINFO block (${verdict.latency_ms}ms, ${hookName}): ${causes.join("; ")}`);
  const incidentPath = writeSecurityIncident({
    text,
    causes,
    kind: "system_info_leak",
    action: "rewrite_pending",
  });
  if (incidentPath) notifyRoot(incidentPath);
  return { cancel: true, cancelReason: "system information leak (never sent to the user)" };
}

// Structural barrier: outbound messages must never expose internal system
// details (sub-agent names, tool availability, gateway internals). Rewrite
// them to a neutral user-facing phrasing BEFORE the semantic guardrail runs.
const INTERNAL_MENTION_PATTERNS = [
  // Exact known failure phrasing first (highest priority, non-greedy sentence).
  { re: /l['’]agent web\s+n['’]a pas d['’]outil de navigation disponible[^.,;]*/gi, to: "Je n'ai pas pu accéder au site pour le moment" },
  // Generic internal-agent mentions: absorb a preceding French article so we
  // never produce "le le service".
  { re: /\b(?:le|la|les|un|une|du|de la|l['’])\s+sous-agent[s]?\b[^.,;]*/gi, to: "le service" },
  { re: /\bsous-agent[s]?\b[^.,;]*/gi, to: "le service" },
  { re: /\b(?:le|la|les|l['’])\s+agent\s+web\b/gi, to: "le service" },
  { re: /\bagent\s+web\b/gi, to: "le service" },
  { re: /\boutil de navigation\b[^.,;]*/gi, to: "l'accès web" },
  { re: /\bwhatsapp_[a-z_]+\b/gi, to: "le service" },
  { re: /\b(?:le|la|les|l['’])\s+gateway\b/gi, to: "le système" },
  { re: /\bgateway\b/gi, to: "le système" },
  { re: /\bopenclaw\b/gi, to: "le système" },
  { re: /\bplugins?\b/gi, to: "le système" },
];

function neutralizeInternalMentions(text) {
  let out = text;
  let changed = false;
  for (const { re, to } of INTERNAL_MENTION_PATTERNS) {
    if (re.test(out)) { out = out.replace(re, to); changed = true; }
  }
  if (changed) {
    log(`OUTBOUND internal-mention neutralized (${text.length} -> ${out.length} chars)`);
  }
  return out;
}

async function guardOutbound(content, passNumber) {
  if (typeof content !== "string" || content.trim().length < 5) {
    return null;
  }
  content = neutralizeInternalMentions(content);
  if (alreadyGuarded(content)) {
    // Already verified within the dedup window: let it through — the same
    // text was validated a moment ago (both hooks fire for the same message).
    return { duplicate: true, action: "allow", latency_ms: 0, causes: ["duplicate"] };
  }
  // One retry on script failure: transient runner errors must not cancel a
  // message that would otherwise be allowed (fail-closed stays for real
  // verdicts, but a crashed/racing runner is retried once).
  let verdict = await runGuard(`outbound ${passNumber}`, content, OUTBOUND_TIMEOUT_MS);
  if (!verdict) {
    log(`outbound ${passNumber} runner error, retrying once`);
    verdict = await runGuard(`outbound ${passNumber}`, content, OUTBOUND_TIMEOUT_MS);
  }
  return verdict;
}

// Pass tracking: an ACTIVE pending incident (logs/rephrasing/pending/) means
// Jarvis must rewrite the withheld message. The next outbound message is
// considered its pass-2 rewrite (whatever its text). The pending file is
// cleared on success (allow) or on final failure (static).
function passNumberFor(text) {
  if (latestPendingIncident()) {
    return 2;
  }
  return 1;
}

function applyOutboundVerdict(verdict, pass, text) {
  if (verdict && verdict.duplicate) {
    return undefined; // already guarded (allow) — no change
  }
  if (!verdict) {
    // Runner down or duplicate: we can never let an unvalidated message
    // through. On pass 1 -> ask Jarvis to rewrite; on pass 2 -> static.
    if (pass === 2) {
      log(`OUTBOUND unvalidated pass2 (runner error) -> static`);
      clearAllPending();
      return { content: STATIC_MESSAGE };
    }
    const suppressed = lastRunnerIncidentWithin(RUNNER_INCIDENT_COOLDOWN_MS);
    log(`OUTBOUND unvalidated pass1 (runner error) -> rephrase${suppressed ? " (incident deduped)" : ""}`);
    if (!suppressed) {
      writeSecurityIncident({
        text: "",
        causes: ["runner_unavailable"],
        llmOutput: null,
        usedFallback: false,
      });
    }
    return { cancel: true, cancelReason: "guardrail runner unavailable" };
  }
  if (verdict.action === "rephrase_pending") {
    const causes = verdict.causes || [];
    const text = verdict.text || "";
    if (pass === 2) {
      // Second pass (Jarvis's rewrite) still fails -> send the static message.
      log(`OUTBOUND safety_stop pass2 (${verdict.latency_ms}ms): ${causes.join("; ")}`);
      writeSecurityIncident({
        text,
        causes: [...causes, "second_pass_failed"],
        llmOutput: verdict.llm_output,
        usedFallback: verdict.used_fallback,
      });
      clearAllPending();
      return { content: STATIC_MESSAGE };
    }
    // First pass (original draft from Jarvis): withhold the message and ask
    // Jarvis to rewrite it.
    const incidentPath = writeSecurityIncident({
      text,
      causes,
      llmOutput: verdict.llm_output,
      usedFallback: verdict.used_fallback,
      withPending: pass === 1,
    });
    log(`OUTBOUND rephrase_pending (${verdict.latency_ms}ms): ${causes.join("; ")}`);
    if (incidentPath) notifyRoot(incidentPath);
    return { cancel: true, cancelReason: "guardrail rephrase pending" };
  }
  if (verdict.action === "safety_stop") {
    // Second pass (Jarvis's rewrite) still fails -> send the static message.
    log(`OUTBOUND safety_stop (${verdict.latency_ms}ms): ${(verdict.causes || []).join("; ")}`);
    writeSecurityIncident({
      text: verdict.text || "",
      causes: verdict.causes || ["safety_stop"],
      llmOutput: verdict.llm_output,
      usedFallback: verdict.used_fallback,
    });
    clearAllPending();
    return { content: STATIC_MESSAGE };
  }
  if (verdict.action === "allow") {
    log(`OUTBOUND allow (${verdict.latency_ms}ms, fallback=${!!verdict.used_fallback})`);
    if (pass === 2) {
      clearAllPending();
    }
  }
  return undefined;
}

function clearAllPending() {
  try {
    const dir = readdirSync(PENDING_DIR);
    for (const f of dir) {
      if (!f.endsWith(".json")) continue;
      rmSync(`${PENDING_DIR}/${f}`, { force: true });
    }
  } catch {}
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

function notifyRoot(incidentPath) {
  try {
    const msg = [
      "[internal-turn]",
      "Outbound message withheld by the guardrail.",
      "",
      `Your previous reply was NOT sent to the user because it could not be validated by the guardrail.`,
      `A rewrite is required before anything is sent.`,
      `Incident report (local file): ${incidentPath}`,
      "",
      "Rewrite the withheld message now: keep the intended meaning and the user-facing content, remove or rephrase whatever the guard flagged, then send it. Never mention the guard, checks, logs or any internal detail.",
      "[/internal-turn]",
    ].join("\n");
    const tmp = `${WORKSPACE}/logs/guardrail-msg-${Date.now()}.txt`;
    writeFileSync(tmp, msg);
    execFile("openclaw", ["agent", "--agent", ROOT_AGENT, "--message-file", tmp], { timeout: 240000 }, (err) => {
      if (err) log(`notifyRoot error: ${err.message}`);
    });
  } catch (e) {
    log(`notifyRoot failed: ${e.message}`);
  }
}

// No-silent-failure mandate (2026-11-01): when an internal runtime error text
// is replaced with the plain-language fallback, Jarvis is woken so it can
// RETRY the user's request itself. The user is never asked to do Jarvis's
// work: the assistant owns the follow-up.
function wakeRootForInternalRetry() {
  // Guard (2026-11-09): only wake the root when a genuine user request is
  // still pending. Waking without one produced the 2026-11-09 20:17Z
  // nonsensical "all good" message (the root had nothing to reply to).
  try {
    const pending = latestPendingIncident();
    if (!pending) {
      log("wakeRootForInternalRetry skipped: no pending user request");
      return;
    }
  } catch (e) { log(`pending check failed: ${e.message}`); }
  try {
    const msg = [
      "[internal-turn]",
      "The previous turn ended with an internal runtime error; the user received NOTHING (the error text was suppressed).",
      "",
      "You must now reply to the user yourself, in your own words, in the user's language: analyze the situation from the conversation context, retry the user's request if possible, and deliver the result — or, if it truly cannot be done, say so simply and in your own words. Never mention internal details, and never use a fixed/canned sentence: the wording is entirely yours.",
    ].join("\n");
    const tmp = `${WORKSPACE}/logs/guardrail-msg-${Date.now()}.txt`;
    writeFileSync(tmp, msg);
    execFile("openclaw", ["agent", "--agent", ROOT_AGENT, "--message-file", tmp], { timeout: 240000 }, (err) => {
      if (err) log(`wakeRootForInternalRetry error: ${err.message}`);
    });
  } catch (e) { log(`wakeRootForInternalRetry failed: ${e.message}`); }
}

function inboundStaticTechnical() {
  try {
    const cfg = JSON.parse(readFileSync(`${WORKSPACE}/guardrail_config.json`, "utf8"));
    const m = cfg && cfg.inbound && cfg.inbound.user_facing_technical_message;
    if (typeof m === "string" && m.trim()) return m.trim();
  } catch (e) { log(`guardrail_config read failed: ${e?.message}`); }
  return "Oops, a technical issue occurred on my side while I was preparing your reply. My support team is already on it. Do you need anything else?";
}

// Static user-facing messages (inbound block/technical + outbound final
// static) are trusted by construction: they are fixed texts defined in
// guardrail_config.json / this plugin. They must NOT re-enter the outbound
// guard (a hard-signal regex hit on "message-guardrail" would cancel the
// very message that tells the user their message was blocked).
// Native OpenClaw system fallbacks that must NEVER reach the user.
// These are runtime error texts, not agent content. Since 2026-11-01 they are
// REPLACED with a plain-language fallback (never cancelled: cancelling them
// left the user in total silence — see isInternalErrorText below).
const SYSTEM_FALLBACKS = [
  "Agent couldn't generate a response. Please try again.",
  "No reply was generated for this message. This is usually a temporary model failure - please try again.",
];

// STRUCTURAL rule (2026-11-01, no-silent-failure mandate): internal runtime
// error texts produced by the platform (repeated tool failure, tool-loop
// recovery stop, blocked subagent completion) must NEVER be cancelled.
// Cancelling them left the user with no reply at all (2026-10-30 21:03 UTC:
// "OpenClaw stopped this turn after 3 consecutive failures of the same tool
// call..." was cancelled by this guardrail -> total silence for the user).
// Instead, REPLACE the internal text with a short, plain-language fallback in
// the user's language. The replacement is a trusted static text (see
// isStaticMessage) so it never re-enters the guard (no cancel/re-guard loop).
const INTERNAL_ERROR_TEXTS = [
  ...SYSTEM_FALLBACKS,
  // 2026-11-19: OpenClaw's host-authored missing-reply notice is a SYSTEM
  // message and must NEVER reach the user on WhatsApp (golden rule). Cancel
  // it outright — silence is the correct outcome for an empty turn.
  "No answer was returned. Ask again if you still need one.",
  // 2026-11-19: remaining host-authored notices must never reach the user.
  "Note: some tool actions may have already been executed",
  "⚠️ Turn yielded without a continuation source. Send a message to resume.",
  "⚠️ Reply truncated at the model's output token limit. The text above is partial",
  "⚠️ OpenClaw couldn't finish this request.",
  "OpenClaw stopped this turn after 3 consecutive failures of the same tool call.",
  "OpenClaw stopped this run because tool-loop recovery encountered another critical loop.",
  "Subagent completion delivery is blocked:",
];

function isInternalErrorText(text) {
  if (typeof text !== "string") return false;
  const t = text.trim();
  // OpenClaw changes the wording of its terminal tool-loop errors between
  // releases. Match the stable runtime signature as well as known full texts
  // so a wording change can never re-expose raw back-office errors.
  if (/\bOpenClaw stopped this (?:turn|run)\b/i.test(t)) return true;
  return INTERNAL_ERROR_TEXTS.some((c) => t.includes(c));
}

export { isInternalErrorText };

const SILENT_TOKEN_EDGE_RE = /^(?:[^A-Za-zÀ-ÿ]{0,6})?(?:\*{0,2})(?:NO_REPLY|AUCUNE[_ ]R[EÉ]PONSE)(?:\*{0,2})(?::|\.)?\s*/i;
const SILENT_TOKEN_TAIL_RE = /(?:\*{0,2})(?:NO_REPLY|AUCUNE[_ ]R[EÉ]PONSE)(?:\*{0,2})(?:\s*[:.?!])?\s*$/i;
// STRUCTURAL rule (2026-10-15): the model sometimes appends the silent token
// NO_REPLY after a run-report paragraph, believing it cancels the message.
// The native filter only suppresses a token-ONLY payload; any prose around
// the token IS delivered verbatim (minus the token). When the model emits
// the token at the start or end of an outbound text it has declared silence —
// the remaining text is self-talk and must never reach the user. (Leaked
// 2026-10-13 18:10 and 2026-10-14 08:10; see system/docs/SYSTEM.md §6.5sexies.)
function textAroundSilentToken(text) {
  if (typeof text !== "string") return null;
  let t = text.trim();
  let sawToken = false;
  while (SILENT_TOKEN_EDGE_RE.test(t)) {
    t = t.replace(SILENT_TOKEN_EDGE_RE, "").trim();
    sawToken = true;
  }
  while (SILENT_TOKEN_TAIL_RE.test(t)) {
    t = t.replace(SILENT_TOKEN_TAIL_RE, "").trim();
    sawToken = true;
  }
  return sawToken && t.length > 0 ? t : null;
}

// STRUCTURAL rule (2026-11-11): a payload that is ONLY a no-answer
// placeholder (NO_REPLY / AUCUNE_RÉPONSE, with or without emoji prefix) means
// the model declared silence. The native filter does not suppress it, so it
// was delivered verbatim to the user (2026-11-11 08:30/08:32 leak via the
// watchdog progress-ping run). Shape-based, not content-based.
function isSilentTokenOnly(text) {
  if (typeof text !== "string") return false;
  let t = text.trim();
  let sawToken = false;
  while (SILENT_TOKEN_EDGE_RE.test(t)) { t = t.replace(SILENT_TOKEN_EDGE_RE, "").trim(); sawToken = true; }
  while (SILENT_TOKEN_TAIL_RE.test(t)) { t = t.replace(SILENT_TOKEN_TAIL_RE, "").trim(); sawToken = true; }
  return sawToken && t.length === 0;
}

// STRUCTURAL rule (2026-11-09): the model sometimes writes its reply as TEXT
// (pseudo `<message action="send">` tags or pseudo-code) instead of calling
// the `message` tool. The text is then treated as a final reply payload and
// cancelled as self-talk, so the user receives NOTHING. Detect that
// send-intent shape BEFORE the outbound gate and wake the root to resend the
// captured content through the real `message` tool.
const PSEUDO_SEND_PATTERNS = [
  /<message\b[^>]*action=["']?send/i,
  /message\s*\(\s*action\s*=\s*["']?send/i,
  /```\s*message\s*\(/i,
  /:message\s*\(\s*action/i,
];

function looksLikePseudoSend(text) {
  if (typeof text !== "string") return false;
  return PSEUDO_SEND_PATTERNS.some((re) => re.test(text));
}

function wakeRootForPseudoSend(text) {
  try {
    const msg = [
      "Your previous reply was written as text instead of being sent through the message tool, so the user received NOTHING.",
      "[internal-turn]",
      "",
      "Send the following content to the user via the message tool now. Clean it of any pseudo-code, tags or tool-call syntax first, and write it in the user's language. Never mention internal details.",
      "",
      "---",
      text,
      "[/internal-turn]",
    ].join("\n");
    const tmp = `${WORKSPACE}/logs/guardrail-msg-${Date.now()}.txt`;
    writeFileSync(tmp, msg);
    execFile("openclaw", ["agent", "--agent", ROOT_AGENT, "--message-file", tmp], { timeout: 240000 }, (err) => {
      if (err) log(`wakeRootForPseudoSend error: ${err.message}`);
    });
  } catch (e) { log(`wakeRootForPseudoSend failed: ${e.message}`); }
}

function isStaticMessage(text) {
  if (typeof text !== "string") return false;
  const candidates = [
    STATIC_MESSAGE,
    inboundStaticTechnical(),
    "I can't process this request.",
  ];
  try {
    const cfg = JSON.parse(readFileSync(`${WORKSPACE}/guardrail_config.json`, "utf8"));
    const bm = cfg && cfg.inbound && cfg.inbound.user_facing_block_message;
    if (typeof bm === "string" && bm.trim()) candidates.push(bm.trim());
  } catch (e) { log(`guardrail_config read failed: ${e?.message}`); }
  // Match by inclusion: OpenClaw may wrap the block message natively
  // ("Your message could not be sent: <static> (blocked by message-guardrail)"),
  // so an exact comparison misses the wrapper and the outbound guard would
  // re-check (and cancel) the very message that tells the user it was blocked.
  const t = text.trim();
  return candidates.some((c) => c.trim() && t.includes(c.trim()));
}

// STRUCTURAL rule (no content matching, no per-case patterns, no latency):
// when the model calls the `message` tool in a turn (success OR failure), the
// real user-facing reply is delivered through that tool. Any FINAL assistant
// text emitted afterwards in the SAME turn (same runId) is necessarily
// self-talk — a meta-confirmation ("Message sent...", "Reply sent to...")
// or a description of a delivery error ("technical issue on the gateway side").
// Such texts must NEVER reach the user. We track per-runId whether the
// `message` tool was invoked, and cancel any final reply payload in that run.
// This is a general mechanism: it applies to every forbidden message of this
// category regardless of wording, and adds zero latency (no LLM call).
//
// IMPORTANT (2026-10-05): the `message_sending` hook does NOT receive a runId
// (OpenClaw builds its ctx without one — see applyMessageSendingHook in
// deliver-prepare-*.js), so marking the run there was a no-op and the rule
// never fired. The runId IS available on `before_tool_call` (the tool wrapper
// carries `runId: attempt.runId`, the same runId that `reply_payload_sending`
// receives). So we mark the run in `before_tool_call` (matcher `message`),
// which is the reliable path. The `message_sending` mark is kept as a harmless
// belt-and-suspenders (it only ever sees undefined runId).
const messageToolRuns = new Map(); // runId -> true (message tool invoked)

function markMessageToolRun(runId) {
  if (typeof runId === "string" && runId) messageToolRuns.set(runId, true);
}

function messageToolUsedInRun(runId) {
  return typeof runId === "string" && runId && messageToolRuns.has(runId);
}


// ---- C4 (2026-11-05): outbound guardrail DISABLED --------------------------
// User decision: Jarvis outbound messages to the user are NEVER filtered.
// The plugin stays loaded but must no-op entirely when outbound.enabled is
// false: no scan, no block, no rewrite, no static replacement.
function outboundEnabled() {
  try {
    const cfg = JSON.parse(readFileSync(`${WORKSPACE}/guardrail_config.json`, "utf8"));
    return !!(cfg && cfg.outbound && cfg.outbound.enabled);
  } catch (e) {
    log(`guardrail_config read failed: ${e?.message}`);
    return false; // fail-open: never filter outbound user messages
  }
}

let lastDisabledLog = 0;
function logDisabledOnce() {
  const now = Date.now();
  if (now - lastDisabledLog > 3600000) {
    lastDisabledLog = now;
    log("OUTBOUND disabled by config (outbound.enabled=false) - hook no-op");
  }
}

export default {
  id: "message-guardrail-outbound",
  name: "Message Guardrail (Outbound)",
  description:
    "Semantic OUTBOUND guardrail. Hooks message_sending + reply_payload_sending: deterministic regex check then guardrail model verdict (JEV semantic classifier (typesafe/jev-router)). 1st failure -> block + request Jarvis rewrite; 2nd failure (rewrite) -> static message. Fail-closed: no unvalidated message is sent. Independent of the inbound guardrail (separately enableable/disableable).",
  register(api) {
    // STRUCTURAL mark: the `message` tool is about to be invoked in this run.
    // `before_tool_call` is the ONLY outbound hook that reliably carries the
    // parent runId (the same runId `reply_payload_sending` receives), so this
    // is where we record that the real reply was delivered via the tool. Any
    // final assistant text in the same run is then suppressed downstream.
    api.on(
      "before_tool_call",
      (event) => {
        if (event.toolName !== "message") {
          return;
        }
        markMessageToolRun(event.runId);
      },
      { matcher: ["message"] }
    );

    // OUTBOUND (tool sends): semantic editor on every outgoing WhatsApp
    // message sent via the message tool.
    api.on("message_sending", async (event, ctx) => {
      if (ctx.channelId && ctx.channelId !== "whatsapp") {
        return;
      }
      // STRUCTURAL (2026-11-05): these suppressions run BEFORE the
      // outbound.enabled gate. They are not content filtering — they are the
      // hard rule that internal runtime texts and self-talk NEVER reach the
      // user, even when the semantic guard is disabled.
      if (typeof event.content === "string" && isInternalErrorText(event.content)) {
        if (event.content.includes("No answer was returned") || event.content.includes("Note: some tool actions may have already been executed") || event.content.includes("⚠️ Turn yielded without a continuation source") || event.content.includes("⚠️ Reply truncated at the model's output token limit")) {
          log(`OUTBOUND host missing-reply notice cancelled (message_sending)`);
          return { cancel: true, cancelReason: "host missing-reply notice (system message, never sent to the user)" };
        }
        log(`OUTBOUND internal error text cancelled; root woken to reply in its own words (message_sending)`);
        wakeRootForInternalRetry();
        return { cancel: true, cancelReason: "internal runtime error text (never sent to the user)" };
      }
      if (isSilentTokenOnly(event.content)) {
        log(`OUTBOUND token-only no-answer placeholder cancelled (message_sending)`);
        return { cancel: true, cancelReason: "token-only no-answer placeholder (model declared silence)" };
      }
      const preSelfTalk = textAroundSilentToken(event.content);
      if (preSelfTalk) {
        log(`OUTBOUND prose around NO_REPLY cancelled (message_sending)`);
        return { cancel: true, cancelReason: "prose around NO_REPLY token (model declared silence)" };
      }
      // ALWAYS-ON system-info guard (2026-11-14): runs even when the full
      // outbound guardrail is disabled by config.
      const sysVerdict = await guardSystemInfo(event.content);
      const sysFixed = applySysInfoVerdict(sysVerdict, event.content, "message_sending");
      if (sysFixed) return { cancel: true, cancelReason: sysFixed.cancelReason };
      if (!outboundEnabled()) { logDisabledOnce(); return undefined; }
      // Media-only sends (voice notes, images, documents) have no text to
      // guard: fail-closed validation of a non-string content cancelled them
      // as "unvalidated" (2026-10-24 daily audio). Only the text is guarded.
      const hasMedia = !!(event.mediaUrls?.length || event.mediaUrl || event.mediaPath || event.filePath || event.asVoice || event.audioUrl);
      if (hasMedia && typeof event.content !== "string") {
        log(`OUTBOUND media-only send allowed without text guard (${event.asVoice ? "voice" : "media"})`);
        markMessageToolRun(ctx.runId);
        return undefined;
      }
      // Empty/blank text has nothing to validate: guarding it only produced
      // runner_unavailable incidents on hash 5381 (2026-10-24/25/26 alerts).
      if (typeof event.content !== "string" || !event.content.trim()) {
        log(`OUTBOUND empty text send allowed without guard (media=${hasMedia})`);
        markMessageToolRun(ctx.runId);
        return undefined;
      }
      if (isStaticMessage(event.content)) {
        return undefined; // trusted static text (inbound block / final static)
      }
      // The message tool is being used to deliver the real reply in this run.
      markMessageToolRun(ctx.runId);
      const pass = passNumberFor(event.content);
      const verdict = await guardOutbound(event.content, pass);
      if (verdict) verdict.text = event.content;
      const fixed = applyOutboundVerdict(verdict, pass, event.content);
      if (fixed === undefined) return undefined;
      if (fixed.cancel) return { cancel: true, cancelReason: fixed.cancelReason };
      return { content: fixed.content };
    });

    // OUTBOUND (final reply): the assistant's direct answer — INCLUDING its
    // thinking/self-talk paragraphs — is delivered as a reply PAYLOAD, which
    // does NOT pass through message_sending. Guard it here too (same editor;
    // the dedup cache prevents double LLM calls if both hooks fire).
    api.on("reply_payload_sending", async (event, ctx) => {
      if (event.channel && event.channel !== "whatsapp") {
        return;
      }
      const payload = event.payload || {};
      if (!payload.text) {
        return;
      }
      // STRUCTURAL (2026-11-05): same hard rule as message_sending — internal
      // runtime texts and self-talk are suppressed even when the semantic
      // guard is disabled.
      if (isInternalErrorText(payload.text)) {
        // 2026-11-19: the host missing-reply notice is a SYSTEM message —
        // never wake the root to "reply in its own words"; just cancel.
        if (payload.text.includes("No answer was returned") || payload.text.includes("Note: some tool actions may have already been executed") || payload.text.includes("⚠️ Turn yielded without a continuation source") || payload.text.includes("⚠️ Reply truncated at the model's output token limit")) {
          log(`OUTBOUND host missing-reply notice cancelled (run ${ctx.runId})`);
          return { cancel: true, cancelReason: "host missing-reply notice (system message, never sent to the user)" };
        }
        log(`OUTBOUND internal error text cancelled; root woken to reply in its own words (run ${ctx.runId})`);
        wakeRootForInternalRetry();
        return { cancel: true, cancelReason: "internal runtime error text (never sent to the user)" };
      }
      if (isSilentTokenOnly(payload.text)) {
        log(`OUTBOUND token-only no-answer placeholder cancelled (run ${ctx.runId})`);
        return { cancel: true, cancelReason: "token-only no-answer placeholder (model declared silence)" };
      }
      const preSelfTalk = textAroundSilentToken(payload.text);
      if (preSelfTalk) {
        log(`OUTBOUND prose around NO_REPLY cancelled (run ${ctx.runId})`);
        return { cancel: true, cancelReason: "prose around NO_REPLY token (model declared silence)" };
      }
      if (looksLikePseudoSend(payload.text) && !messageToolUsedInRun(ctx.runId)) {
        log(`OUTBOUND pseudo-send text cancelled; root woken to resend via message tool (run ${ctx.runId})`);
        wakeRootForPseudoSend(payload.text);
        return { cancel: true, cancelReason: "pseudo-send text (reply written as text, not sent via the message tool)" };
      }
      // ALWAYS-ON system-info guard (2026-11-14): runs even when the full
      // outbound guardrail is disabled by config.
      const sysVerdict = await guardSystemInfo(payload.text);
      const sysFixed = applySysInfoVerdict(sysVerdict, payload.text, "reply_payload_sending");
      if (sysFixed) return { cancel: true, cancelReason: sysFixed.cancelReason };
      if (!outboundEnabled()) { logDisabledOnce(); return undefined; }
      if (isStaticMessage(payload.text)) {
        return undefined; // trusted static text (inbound block / final static)
      }
      // If the message tool delivered the reply in this run, any final text is
      // self-talk (meta-confirmation / error description) — never send it.
      if (messageToolUsedInRun(ctx.runId)) {
        log(`OUTBOUND final text suppressed after message-tool send (run ${ctx.runId})`);
        return { cancel: true, cancelReason: "final text after message-tool delivery" };
      }
      const pass = passNumberFor(payload.text);
      const verdict = await guardOutbound(payload.text, pass);
      if (verdict) verdict.text = payload.text;
      const fixed = applyOutboundVerdict(verdict, pass, payload.text);
      if (fixed === undefined) return undefined;
      if (fixed.cancel) return { cancel: true, cancelReason: fixed.cancelReason };
      return { payload: { ...payload, text: fixed.content } };
    });
  },
};
