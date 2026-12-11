import { appendFileSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/yield-ack-guard.log`;

// ---------------------------------------------------------------------------
// yield-ack-guard
//
// Neutralizes user-facing yield acknowledgments that reveal internal
// processing (transcription, backoffice, sub-agents, pipeline, intake, STT,
// etc.) OR that are unnecessary wait messages for quick tasks.
//
// When the model calls sessions_yield with an acknowledgment that leaks
// internal details or is a generic "waiting" message for a task that will
// answer quickly, the payload is cancelled so the user sees nothing until the
// real answer is ready.
//
// Hooks:
//   - before_tool_call (root sessions_yield must always be silent)
//   - reply_payload_sending (final assistant reply / legacy yield payload)
// ---------------------------------------------------------------------------

// Only block messages that look like a yield acknowledgment revealing
// internal processing. A normal answer containing "pipeline" or "audio"
// in a legitimate context must NOT be blocked.
const LEAK_RE = /^(je |j'|on |nous |je suis en train de |je vais |je ré|je trans|je traite|je lance|je prépare|je suis en train|un instant|une seconde|patientez|attendez|je vous|je te)/i;
const LEAK_KEYWORD_RE = /transcri|backoffice|sous-agent|sous agent|pipeline|intake|stt|re-?écout|ré-?écout|analyse|traitement|processing|subagent|sub-agent|internal/i;

// Generic wait acknowledgments that are unnecessary for quick tasks.
// These are blocked UNLESS the task is genuinely long (image generation,
// long audio/video, long-running job). We block them by default because
// the model should not send a paid intermediate message for a quick lookup.
const WAIT_RE = /(un instant|une seconde|je cherche|je m'en occupe|je regarde|je vais regarder|je vais chercher|je vérifie|je vais vérifier|patientez|attendez|je vous réponds|je te réponds|je suis en train de)/i;

// Tasks that legitimately take long and may warrant a neutral acknowledgment.
const LONG_TASK_RE = /(image|photo|vidéo|video|audio long|génér|génér|créer une image|créer un|montage|long)/i;

// OpenClaw native default waiting status (waiting-status.ts) and similar
// English wait acknowledgments: never user-facing.
const NATIVE_WAIT_RE = /(continuing (this|the) work|will send (you )?the result|send the result when|i[\u2019']?m (on it|working on (it|this))|one moment|just a moment|please wait|working on (it|this) (now|and))/i;

function readJson(file) {
  try { return JSON.parse(readFileSync(file, "utf8")); } catch (_) { return {}; }
}

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    mkdirSync(dirname(LOG_FILE), { recursive: true });
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function payloadText(payload) {
  if (!payload) return "";
  if (typeof payload === "string") return payload;
  if (typeof payload?.text === "string") return payload.text;
  if (Array.isArray(payload?.content)) {
    return payload.content
      .map((c) => (typeof c?.text === "string" ? c.text : ""))
      .join("\n");
  }
  return "";
}

export function evaluateYieldAcknowledgment(event = {}, ctx = {}) {
  const agentId = ctx.agentId || event.agentId;
  if (agentId !== "whatsapp" || event.toolName !== "sessions_yield") return undefined;
  const acknowledgment = event.params?.acknowledgment;
  if (typeof acknowledgment !== "string" || !acknowledgment.trim()) return undefined;
  const reason =
    "BLOCKED by yield-ack-guard: sessions_yield must be silent. " +
    "For work expected to take about 10 seconds or more, first send exactly one personalized acknowledgment " +
    "with message(action=\"send\"), naming the user's objective and a realistic duration range explicitly " +
    "described as an estimate. Spawn the declared specialist in the same turn, then call sessions_yield again " +
    "without an acknowledgment. Quick tasks need no acknowledgment.";
  log(`BLOCKED sessions_yield acknowledgment: sessionKey=${ctx.sessionKey || event.sessionKey || ""}`);
  return { block: true, blockReason: reason };
}

export default {
  id: "yield-ack-guard",
  name: "Yield Ack Guard",
  description:
    "Neutralize user-facing yield acknowledgments that reveal internal processing or are unnecessary wait messages for quick tasks.",
  register(api) {
    api.on("before_tool_call", evaluateYieldAcknowledgment, { matcher: ["sessions_yield"] });
    api.on("reply_payload_sending", async (event, ctx) => {
      const text = payloadText(event?.payload);
      if (!text) return;
      const trimmed = text.trim();
      if (!trimmed) return;

      // Case 0: OpenClaw native/English waiting status.
      if (NATIVE_WAIT_RE.test(trimmed) && trimmed.length < 200) {
        const sessionKey = event?.sessionKey || ctx?.sessionKey || "";
        log(`BLOCKED native/English wait status (reply_payload_sending): sessionKey=${sessionKey} text=${JSON.stringify(text.slice(0, 200))}`);
        return { cancel: true, reason: "native waiting status" };
      }

      // Case 1: revealing internal processing (existing behavior).
      if (LEAK_RE.test(trimmed) && LEAK_KEYWORD_RE.test(text)) {
        const sessionKey = event?.sessionKey || ctx?.sessionKey || "";
        log(`BLOCKED revealing yield ack (reply_payload_sending): sessionKey=${sessionKey} text=${JSON.stringify(text.slice(0, 200))}`);
        return { cancel: true, reason: "revealing yield acknowledgment" };
      }

      // Case 2: generic wait acknowledgment for a quick task.
      // Block unless the task is genuinely long (image/video generation, etc.).
      // A personalized duration estimate ("ça devrait prendre environ 5
      // minutes") is a legitimate long-task acknowledgment, never a quick-task
      // wait ack — always allow it through.
      // Slow-extract exemption (2026-11-12): when media extraction is still
      // running (the intake-orchestrator ack timer has fired), a neutral
      // acknowledgment is REQUIRED service behavior — never block it.
      const intakeState = readJson(`${WORKSPACE}/logs/intake-ack-state.json`);
      const sessionKey0 = event?.sessionKey || ctx?.sessionKey || "";
      if (intakeState[sessionKey0] && intakeState[sessionKey0].ackSent && Date.now() - intakeState[sessionKey0].at < 120000) {
        log(`ALLOWED slow-extract ack (reply_payload_sending): sessionKey=${sessionKey0} text=${JSON.stringify(text.slice(0, 200))}`);
        return;
      }
      const DURATION_ESTIMATE_RE = /(environ|environ\s+\d+|\d+\s*(min|minute|minutes)|quelques\s*minutes|d'ici)/i;
      if (WAIT_RE.test(trimmed) && !LONG_TASK_RE.test(text) && !DURATION_ESTIMATE_RE.test(text)) {
        const sessionKey = event?.sessionKey || ctx?.sessionKey || "";
        log(`BLOCKED unnecessary wait ack (reply_payload_sending): sessionKey=${sessionKey} text=${JSON.stringify(text.slice(0, 200))}`);
        return { cancel: true, reason: "unnecessary wait acknowledgment" };
      }
    });
  },
};
