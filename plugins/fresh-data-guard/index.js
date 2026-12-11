// fresh-data-guard
//
// Runtime enforcement of the AGENTS.md "Fresh data and user action verbs
// (OBLIGATORY)" rule. Text instructions alone proved insufficient: on
// 2026-11-07 the root agent answered "no GitHub email" from compacted session
// context without any live check (session 29e6cc66, seq 2624-2627), then
// complied only after user pushback (seq 2683).
//
// Mechanism (mirrors orchestrator-isolation-guard + message-guardrail-outbound):
//   - before_tool_call (sessions_spawn, root agent only): mark the run as
//     "delegated" and remember the delegation timestamp.
//   - reply_payload_sending / message_sending (root agent, whatsapp channel):
//     if the outbound text ASSERTS the current state of an external source
//     (emails, calendar) and the run shows NO delegation (and no fresh digest
//     snapshot backs the claim), CANCEL the reply and wake the root agent with
//     an instruction to delegate the live check now, then reply with the
//     verified answer.
//
// Fresh digest snapshots (system/digest/{email,calendar}.txt, maintained by
// background jobs and injected by digest-context) are a legitimate fresh-data
// path: when the relevant snapshot is fresh enough, the claim is allowed.
// Failure wording ("I could not check right now") is never a state assertion
// and is always allowed.
import { appendFileSync, mkdirSync, statSync, writeFileSync } from "node:fs";
import { execFile } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/fresh-data-guard.log`;
const DIGEST = `${WORKSPACE}/system/digest`;
const ROOT_AGENT = "whatsapp";

// Snapshot freshness windows — same values as digest-context maxAgeMin.
const SNAPSHOT_MAX_AGE_MIN = { email: 150, calendar: 20 };
// A root delegation within this window counts as a live check for the
// immediately following message-tool send (message_sending ctx may lack runId).
const DELEGATION_WINDOW_MS = 180000;

// State-assertion patterns (FR/EN/PT). Conservative: only absence/presence or
// free/busy assertions about emails/messages/notifications or the calendar.
// Questions, hedges and failure wording do not match.
const EMAIL_CLAIM_RE = /(?<!\p{L})(?:aucun[es]?|pas d['’]|no|nenhum[sa]?|sem)\s+(?:nouveau[x]?s?\s+|novas?\s+)?(?:e-?mails?|mails?|courriels?|mensagens?|messages?|notifica[cç][oõ]es?|notifications?)(?!\p{L})|(?<!\p{L})(?:bo[iî]te(?:\s+de\s+(?:r[eé]ception|mail))?|inbox|caixa(?:\s+de\s+entrada)?)\s+(?:est|is|est[aá]|está|vide|empty|vazia)(?!\p{L})|(?<!\p{L})(?:rien|nothing|nada)\s+dans\s+(?:ta|votre|your|sua)\s+(?:bo[iî]te|inbox|caixa)(?!\p{L})|(?<!\p{L})(?:tu|vous|you)\s+(?:as|avez|have|tem)\s+(?:re[cç]u|received|recebido)\s+(?:un|une|um|uma|an?)\s+(?:e-?mail|mail|mensagem|message)(?!\p{L})/iu;
const CALENDAR_CLAIM_RE = /(?<!\p{L})(?:tu es|vous [eê]tes|you are|voc[eê] (?:est[aá]|está)|je suis)\s+(?:libre|free|disponible|available)(?!\p{L})|(?<!\p{L})(?:aucun|aucune|no|nenhum[sa]?)\s+(?:rendez-?vous|r[eé]union|meeting|compromisso|evento|event)(?!\p{L})|(?<!\p{L})(?:agenda|calendrier|calendar|calend[aá]rio)\s+(?:est|is|est[aá]|está)?\s*(?:vide|empty|vazio)(?!\p{L})/iu;

// Failure / hedge wording: never blocked (AGENTS.md allows saying the check
// could not be done).
const HEDGE_RE = /(?<!\p{L})(?:je ne (?:peux|pourrai)s? pas|impossible de|ne parviens pas|could not|can'?t|unable to|n[aã]o (?:consigo|pude|pude verificar)|vérifier|verificar|check(?:er|ed)?)(?!\p{L})/iu;

const delegatedRuns = new Map(); // runId -> true
let lastDelegationAt = 0;

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    mkdirSync(dirname(LOG_FILE), { recursive: true });
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function snapshotFresh(kind) {
  try {
    const st = statSync(`${DIGEST}/${kind}.txt`);
    const ageMin = (Date.now() - st.mtimeMs) / 60000;
    return ageMin <= SNAPSHOT_MAX_AGE_MIN[kind];
  } catch (_) {
    return false;
  }
}

function detectStateClaim(text) {
  if (typeof text !== "string") return null;
  const t = text.trim();
  if (!t || HEDGE_RE.test(t)) return null;
  if (EMAIL_CLAIM_RE.test(t)) return "email";
  if (CALENDAR_CLAIM_RE.test(t)) return "calendar";
  return null;
}

function runDelegated(runId) {
  if (typeof runId === "string" && runId && delegatedRuns.has(runId)) return true;
  return Date.now() - lastDelegationAt < DELEGATION_WINDOW_MS;
}

function wakeRoot(kind) {
  try {
    const agent = kind === "email" ? "whatsapp_email" : "whatsapp_calendar";
    const msg = [
      "[internal-turn]",
      "Your previous reply asserted the CURRENT state of an external source (fresh-data rule) without any live check in that turn, so it was NOT sent to the user.",
      "",
      `You must now perform the live check yourself: delegate to the ${agent} sub-agent, get the fresh result, then reply to the user with the verified answer in the user's language.`,
      "If the live check genuinely fails, reply plainly that you could not check right now — never assert an unverified state.",
      "Never mention internal details (agents, tools, guards, checks) to the user.",
      "[/internal-turn]",
    ].join("\n");
    const tmp = `${WORKSPACE}/logs/fresh-data-msg-${Date.now()}.txt`;
    mkdirSync(dirname(tmp), { recursive: true });
    writeFileSync(tmp, msg);
    execFile("openclaw", ["agent", "--agent", ROOT_AGENT, "--message-file", tmp], { timeout: 240000 }, (err) => {
      if (err) log(`wakeRoot error: ${err.message}`);
    });
  } catch (e) {
    log(`wakeRoot failed: ${e.message}`);
  }
}

export default {
  id: "fresh-data-guard",
  name: "Fresh Data Guard",
  description:
    "Enforces the AGENTS.md fresh-data rule at runtime: an outbound root-agent reply asserting the current state of emails/calendar is cancelled unless the same run delegated a live check (sessions_spawn) or a fresh digest snapshot backs the claim. On block, the root agent is woken to delegate the live check and reply with the verified answer.",
  register(api) {
    api.on(
      "before_tool_call",
      (event, ctx) => {
        const agentId = ctx.agentId || event.agentId;
        if (agentId !== ROOT_AGENT) return;
        if (event.toolName !== "sessions_spawn") return;
        const runId = event.runId || ctx.runId;
        if (typeof runId === "string" && runId) delegatedRuns.set(runId, true);
        lastDelegationAt = Date.now();
        log(`DELEGATED run=${runId || "unknown"}`);
      },
      { matcher: ["sessions_spawn"] }
    );

    const check = (text, runId, hook) => {
      const kind = detectStateClaim(text);
      if (!kind) return undefined;
      if (snapshotFresh(kind)) {
        log(`ALLOW ${kind} claim backed by fresh snapshot (hook=${hook} run=${runId || "unknown"})`);
        return undefined;
      }
      if (runDelegated(runId)) {
        log(`ALLOW ${kind} claim after delegation (hook=${hook} run=${runId || "unknown"})`);
        return undefined;
      }
      log(`BLOCKED ${kind} state claim without live check (hook=${hook} run=${runId || "unknown"}): ${JSON.stringify(text.slice(0, 160))}`);
      wakeRoot(kind);
      return { cancel: true, cancelReason: `fresh-data rule: ${kind} state asserted without a live check` };
    };

    api.on("message_sending", async (event, ctx) => {
      if (ctx.channelId && ctx.channelId !== "whatsapp") return undefined;
      return check(event.content, ctx.runId, "message_sending");
    });

    api.on("reply_payload_sending", async (event, ctx) => {
      if (event.channel && event.channel !== "whatsapp") return undefined;
      const payload = event.payload || {};
      if (!payload.text) return undefined;
      return check(payload.text, ctx.runId, "reply_payload_sending");
    });
  },
};
