// Anti-false-negative outbound guard (§6.6, §1295).
//
// When Jarvis (or a sub-agent) tells the user that a site is unreachable or
// blocked, but the web registry holds a recent successful result for that
// same site, the message is a false negative: real data existed and was not
// used. This guard blocks the message fail-closed and wakes the root agent
// with the registry reference so the real result is delivered instead.
import { appendFileSync, readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { execFile } from "node:child_process";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = join(WORKSPACE, "logs", "web-results-false-negative-guard.log");
const REGISTRY_FILE = join(WORKSPACE, "system", "web", "web_results.jsonl");
const OPENCLAW_BIN = process.env.OPENCLAW_BIN || "openclaw";
const ROOT_AGENT = "whatsapp";
const RESULT_MAX_AGE_MS = 60 * 60 * 1000; // 1 hour

// Optional aliases can be supplied as JSON, for example:
// JARVIS_SITE_ALIASES='{"example":["example","example.com"]}'.
// The registry handle itself always works without configuration.
let SITE_ALIASES = {};
try {
  SITE_ALIASES = JSON.parse(process.env.JARVIS_SITE_ALIASES || "{}");
} catch (_) {
  SITE_ALIASES = {};
}

const FAILURE_PATTERNS = [
  /(?:connexion|connection|accès|access|site).*(?:échou|bloqu|impossible|n['’]a pas abouti|ne (?:répond|fonctionne) pas)/i,
  /(?:échou|bloqu|impossible|n['’]a pas abouti|ne (?:répond|fonctionne) pas).*(?:connexion|connection|accès|access|site)/i,
  /site (?:bloque|refuse)/i,
  /(?:je|j['’]).*(?:renonc|abandonn|impossible).*(?:site|connexion|recherche)/i,
  /(?:unreachable|blocked|could not (?:connect|reach)|gave up)/i,
];

function log(message) {
  try {
    appendFileSync(LOG_FILE, `[${new Date().toISOString()}] ${message}\n`);
  } catch (_) {
    // Logging must never weaken a guard decision.
  }
}

function recentSuccessfulSite() {
  let raw;
  try {
    raw = readFileSync(REGISTRY_FILE, "utf8");
  } catch (_) {
    return null;
  }
  const cutoff = Date.now() - RESULT_MAX_AGE_MS;
  let newest = null;
  for (const line of raw.split("\n")) {
    if (!line.trim()) continue;
    let block;
    try {
      block = JSON.parse(line);
    } catch (_) {
      continue;
    }
    if (!block || block.status !== "ok" || !Array.isArray(block.items) || block.items.length === 0) continue;
    const created = Date.parse(block.created_at || "");
    if (!Number.isFinite(created) || created < cutoff) continue;
    if (!newest || created > newest.created) {
      newest = { created, site: String(block.site || ""), id: block.id, query: String(block.query || "") };
    }
  }
  return newest;
}

function mentionsFailure(text) {
  return FAILURE_PATTERNS.some((pattern) => pattern.test(text));
}

function mentionsRecentSite(text, site) {
  const aliases = SITE_ALIASES[site];
  if (!aliases) return site ? text.toLowerCase().includes(site) : false;
  return aliases.some((alias) => text.toLowerCase().includes(alias));
}

function wakeRoot(registryRef) {
  const msg =
    "Anti-false-negative wake.\n" +
    `A failure message about a site was blocked because the web registry holds a recent successful result (${registryRef}).\n` +
    "Read that registry block, synthesize the real result for the user, and send it via the message tool. " +
    "Do NOT tell the user the site is unreachable: the data exists. If the result does not actually answer the request, say what was found and what is missing.";
  const tmp = join(WORKSPACE, "tmp", `false-negative-wake-${Date.now()}.txt`);
  try {
    mkdirSync(join(WORKSPACE, "tmp"), { recursive: true });
    writeFileSync(tmp, "[internal-turn]\n" + msg + "\n[/internal-turn]\n");
    execFile(
      OPENCLAW_BIN,
      ["agent", "--agent", ROOT_AGENT, "--message-file", tmp],
      { timeout: 240000 },
      (err) => log(`wake root rc=${err ? (err.code ?? "error") : 0} ref=${registryRef}`),
    );
  } catch (err) {
    log(`wake root failed: ${err?.message || err}`);
  }
}

function verdictFor(text) {
  if (typeof text !== "string" || !mentionsFailure(text)) return undefined;
  const recent = recentSuccessfulSite();
  if (!recent) return undefined;
  if (!mentionsRecentSite(text, recent.site)) return undefined;
  return recent;
}

export function evaluateOutboundText(text) {
  return verdictFor(text);
}

export default {
  id: "web-results-false-negative-guard",
  name: "Web Results False-Negative Guard",
  description:
    "Blocks user-facing 'site unreachable/blocked' messages when the web registry holds a recent successful result for that site; wakes the root to deliver the real result.",
  register(api) {
    const check = (text, runId) => {
      const recent = verdictFor(text);
      if (!recent) return undefined;
      const ref = `web_results[${recent.id}]`;
      log(`BLOCKED false-negative message (run ${runId || "unknown"}) ref=${ref} site=${recent.site}`);
      wakeRoot(ref);
      return {
        cancel: true,
        cancelReason: `false negative: recent successful web result exists (${ref})`,
      };
    };
    api.on("message_sending", (event, ctx) => {
      if (ctx.channelId && ctx.channelId !== "whatsapp") return undefined;
      return check(event.content, ctx.runId);
    });
    api.on("reply_payload_sending", (event, ctx) => {
      if (event.channel && event.channel !== "whatsapp") return undefined;
      const payload = event.payload || {};
      if (!payload.text) return undefined;
      return check(payload.text, ctx.runId);
    });
  },
};
