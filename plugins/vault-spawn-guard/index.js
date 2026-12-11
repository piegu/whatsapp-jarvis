// Vault Spawn Guard (plugin)
//
// Enforces the root AGENTS.md "Stored credentials are the ONLY way to delegate
// a site task (OBLIGATORY)" rule at runtime. When the orchestrator (root
// `whatsapp` agent) spawns a sub-agent, the delegated task text is checked
// against the vault site metadata (handles, site names, domains — never
// secrets). If the task names a vault site AND instructs the sub-agent to
// bypass the login-first flow (RSS/aggregator fallback, "do NOT log in",
// "without login", direct fetch), the spawn is BLOCKED with a corrective
// reason. The orchestrator must re-delegate a login-first task.
//
// Modeled on orchestrator-isolation-guard (before_tool_call + blockReason).
import { appendFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/vault-spawn-guard.log`;
const PYTHON = `${WORKSPACE}/.venv/bin/python3`;
const VAULT = `${WORKSPACE}/scripts/credentials/vault.py`;
const ORCHESTRATOR_AGENT = "whatsapp";

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

// Vault metadata only (handles, site names, domains). Never secrets.
// Re-read on every spawn: the vault can change between tasks.
function readVaultSites() {
  try {
    const out = execFileSync(PYTHON, [VAULT, "list"], {
      encoding: "utf8",
      timeout: 10000,
    });
    const data = JSON.parse(out);
    return Array.isArray(data.entries) ? data.entries : [];
  } catch (e) {
    log(`vault list failed: ${e.message}`);
    return [];
  }
}

function hostOf(url) {
  try {
    return new URL(url).hostname.toLowerCase();
  } catch (_) {
    return "";
  }
}

// Returns the matched vault entry (or undefined) for a task text.
function matchVaultSite(task, entries) {
  const t = task.toLowerCase();
  for (const e of entries) {
    const tokens = new Set();
    if (e.handle) tokens.add(String(e.handle).toLowerCase());
    if (e.site) tokens.add(String(e.site).toLowerCase());
    for (const u of [e.home_url, e.login_url]) {
      const h = hostOf(u || "");
      if (h) {
        tokens.add(h);
        const parts = h.split(".");
        if (parts.length > 2) tokens.add(parts.slice(-2).join("."));
      }
    }
    for (const tok of tokens) {
      if (tok && tok.length > 2 && t.includes(tok)) return { entry: e, token: tok };
    }
  }
  return undefined;
}

// Fallback phrasings that violate the login-first mandate.
// Each entry pairs a METHOD pattern (the bypass technique) with an IMPERATIVE
// pattern (an instruction to use it). A block requires BOTH: a bare mention of
// "rss" in the task text (e.g. quoting an article title) must NOT block.
const FALLBACK_RULES = [
  { method: /\brss\b/i,          imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\brss\b|\brss\b[^.]{0,40}\b(instead|first|only|not login)/i },
  { method: /\bfeed\b/i,         imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bfeed\b|\bfeed\b[^.]{0,40}\b(instead|first|only)/i },
  { method: /\baggregat/i,       imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\baggregat/i },
  { method: /\bduckduckgo\b/i,   imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bduckduckgo\b/i },
  { method: /\bgoogle\s+news\b/i, imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bgoogle\s+news\b/i },
  { method: /\bnews\.google\b/i,  imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bnews\.google\b/i },
  { method: /\bcached?\s+(copy|page|version)\b/i, imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bcached?\s+(copy|page|version)\b/i },
  { method: /\bdo\s*not\s+log\s*in\b/i, imperative: /\bdo\s*not\s+log\s*in\b/i },
  { method: /\bdon'?t\s+log\s*in\b/i, imperative: /\bdon'?t\s+log\s*in\b/i },
  { method: /\bwithout\s+log(ging)?\s*in\b/i, imperative: /\bwithout\s+log(ging)?\s*in\b/i },
  { method: /\bno\s+login\b/i,  imperative: /\bno\s+login\b/i },
  { method: /\bskip\s+(the\s+)?login\b/i, imperative: /\bskip\s+(the\s+)?login\b/i },
  { method: /\bfallback\b/i,    imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bfallback\b|\bfallback\b[^.]{0,40}\b(to|instead|first|only)/i },
  { method: /\bplain\s+(http|fetch|web_fetch)\b/i, imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bplain\s+(http|fetch|web_fetch)\b/i },
  { method: /\bweb_fetch\b/i,   imperative: /\b(use|try|via|using|instead|prefer|fall\s?back|switch|go)\b[^.]{0,60}\bweb_fetch\b|\bweb_fetch\b[^.]{0,40}\b(instead|first|only|not login)/i },
];

export default {
  id: "vault-spawn-guard",
  name: "Vault Spawn Guard",
  description:
    "Blocks sessions_spawn task text from the root orchestrator that names a vault site and instructs the sub-agent to bypass the mandatory login-first flow (RSS/aggregator/cached copy/do-not-log-in). The orchestrator must re-delegate a login-first task.",
  register(api) {
    api.on(
      "before_tool_call",
      (event, ctx) => {
        if (event.toolName !== "sessions_spawn") return;
        const agentId = ctx.agentId || event.agentId;
        if (agentId !== ORCHESTRATOR_AGENT) return;
        const task = (event.params || {}).task;
        if (typeof task !== "string" || task.trim() === "") return;

        const entries = readVaultSites();
        if (!entries.length) return;
        const m = matchVaultSite(task, entries);
        if (!m) return;

        const hit = FALLBACK_RULES.find((r) => r.method.test(task) && r.imperative.test(task));
        if (!hit) return;

        const e = m.entry;
        log(
          `BLOCKED agent=${agentId} site=${e.site} handle=${e.handle} token=${m.token} pattern=${hit.method} task=${JSON.stringify(task.slice(0, 300))}`
        );
        return {
          block: true,
          blockReason:
            `BLOCKED by vault-spawn-guard: the task text names the vault site "${e.site}" (handle ${e.handle}) and instructs the sub-agent to bypass the mandatory login-first flow (matched fallback pattern: ${hit}). ` +
            `The vault holds credentials for this site; the ONLY valid delegation is a login-first task: the sub-agent navigates to the vault login_url injected in its own context, verifies the session, then searches/reads the site. ` +
            `You MUST NEVER instruct the sub-agent to use RSS, an aggregator, a cached copy, a direct URL without login, or any other fallback — not because of a previous block, timeout, or CAPTCHA. ` +
            `Re-delegate with the site name and the task verbatim from the user's request, with no fallback instructions. If the sub-agent then reports a genuine login failure, relay the cause to the user and propose the private form link.`,
        };
      },
      { matcher: ["sessions_spawn"] }
    );
  },
};
