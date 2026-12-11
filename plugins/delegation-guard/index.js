// Restrict Jarvis to explicitly declared sub-agents and enforce persistence
// for web searches before their browser process starts.
import { appendFileSync, readFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { homedir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const CONFIG_FILE = join(homedir(), ".openclaw", "openclaw.json");
const LOG_FILE = join(WORKSPACE, "logs", "delegation-guard.log");
const ROOT_AGENT = "whatsapp";
const WEB_AGENT = "whatsapp_web";

function log(message) {
  try {
    appendFileSync(LOG_FILE, `[${new Date().toISOString()}] ${message}\n`);
  } catch (_) {
    // Logging must never weaken a guard decision.
  }
}

function blocked(reason) {
  return {
    block: true,
    blockReason: `BLOCKED by delegation-guard: ${reason}`,
  };
}

// ---------------------------------------------------------------------------
// Vault site matching (mechanical, at sessions_spawn time).
// Resolves a familiar site name in the delegated task to a vault handle so
// the model never decides which vault entry to use. Two passes:
//   1. normalized regex match on vault aliases (unique -> resolved);
//   2. semantic fallback via the resident bekko embedding server
//      (127.0.0.1:8766/embed, ~20 ms, 0 token). Strict rule: exactly one
//      candidate above the threshold -> resolved; zero or several -> no
//      vault annotation (ordinary web path). Never a best guess.
// The guard never blocks on matching failure: it fails open to the normal
// delegation path.
const EMBED_URL = process.env.VAULT_EMBED_URL || "http://127.0.0.1:8766/embed";
const EMBED_THRESHOLD = 0.85;
const VAULT_PYTHON = join(WORKSPACE, ".venv", "bin", "python3");
const VAULT_SCRIPT = join(WORKSPACE, "scripts", "credentials", "vault.py");
const ALIAS_CANDIDATES_FILE = join(WORKSPACE, "credentials", "sites", "alias_candidates.jsonl");

export function normalizeVaultText(text) {
  const folded = (text || "")
    .normalize("NFKD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, " ");
  return folded.replace(/\s+/g, " ").trim();
}

function loadVaultEntries() {
  try {
    const out = execFileSync(VAULT_PYTHON, [VAULT_SCRIPT, "list"], {
      encoding: "utf8",
      timeout: 10000,
    });
    const data = JSON.parse(out);
    return Array.isArray(data.entries) ? data.entries : [];
  } catch (_) {
    return [];
  }
}

function regexMatches(normalizedTask, aliases) {
  const hits = [];
  for (const alias of aliases) {
    if (!alias) continue;
    const escaped = alias.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp(`(?<![a-z0-9])${escaped}(?![a-z0-9])`);
    if (re.test(normalizedTask)) hits.push(alias);
  }
  return hits;
}

function cosine(a, b) {
  let dot = 0, na = 0, nb = 0;
  for (let i = 0; i < a.length; i++) {
    dot += a[i] * b[i];
    na += a[i] * a[i];
    nb += b[i] * b[i];
  }
  return dot / (Math.sqrt(na) * Math.sqrt(nb) || 1);
}

function embed(text) {
  try {
    const out = execFileSync(
      "curl",
      ["-s", "-m", "5", "-X", "POST", EMBED_URL,
       "-H", "Content-Type: application/json",
       "-d", JSON.stringify({ text })],
      { encoding: "utf8", timeout: 8000 },
    );
    const data = JSON.parse(out);
    return Array.isArray(data.vec) ? data.vec : null;
  } catch (_) {
    return null;
  }
}

// Resolves the vault handle for a task text, or null. Exported for tests.
export function resolveVaultHandle(taskText, entries = loadVaultEntries()) {
  const normalized = normalizeVaultText(taskText);
  if (!normalized || !entries.length) return null;

  // Pass 1: normalized regex over aliases.
  const regexHits = [];
  for (const entry of entries) {
    const aliases = (entry.aliases || []).map(normalizeVaultText).filter(Boolean);
    if (regexMatches(normalized, aliases).length) regexHits.push(entry.handle);
  }
  if (regexHits.length === 1) return { handle: regexHits[0], method: "regex" };
  if (regexHits.length > 1) return null; // ambiguous -> no vault annotation

  // Pass 2: semantic similarity via the resident embedding server.
  const taskVec = embed(normalized);
  if (!taskVec) return null;
  const above = [];
  for (const entry of entries) {
    for (const alias of (entry.aliases || []).map(normalizeVaultText).filter(Boolean)) {
      const vec = embed(alias);
      if (!vec) continue;
      if (cosine(taskVec, vec) >= EMBED_THRESHOLD) {
        above.push(entry.handle);
        break;
      }
    }
  }
  if (above.length === 1) return { handle: above[0], method: "semantic" };
  return null; // zero or several candidates -> no vault annotation
}

// Spawn-time task texts per run key, used by the closed alias-learning loop:
// when a run ends in a successful stealth_fetch invocation on a handle that
// the guard did NOT resolve from the task text, the task formulation is
// appended to alias_candidates.jsonl (metadata only, never a secret) for
// later review via `vault.py alias-add`.
const spawnTasks = new Map();
const SPAWN_TASK_TTL_MS = 6 * 60 * 60 * 1000;

function pruneSpawnTasks(now) {
  for (const [key, entry] of spawnTasks) {
    if (now - entry.at > SPAWN_TASK_TTL_MS) spawnTasks.delete(key);
  }
}

export function resetVaultMatchState() {
  spawnTasks.clear();
}

function runKeyOf(event, ctx) {
  return ctx.runId || event.runId || ctx.sessionKey || event.sessionKey || null;
}

function recordAliasCandidate(runKey, taskText, handle) {
  try {
    const normalized = normalizeVaultText(taskText);
    if (!normalized || !handle) return;
    const line = JSON.stringify({
      at: new Date().toISOString(),
      run: runKey,
      handle,
      candidate: normalized,
    });
    appendFileSync(ALIAS_CANDIDATES_FILE, line + "\n");
  } catch (_) {
    // Learning must never weaken or break the guard.
  }
}

export function readDeclaredAgents(configPath = CONFIG_FILE) {
  const config = JSON.parse(readFileSync(configPath, "utf8"));
  const allowAgents = config?.agents?.entries?.whatsapp?.subagents?.allowAgents;
  if (
    !Array.isArray(allowAgents) ||
    allowAgents.some((id) => typeof id !== "string" || !id.trim() || id !== id.trim())
  ) {
    throw new Error("Invalid root subagents.allowAgents configuration");
  }
  return allowAgents;
}

export function evaluateDelegation(event = {}, ctx = {}, loadAllowedAgents = readDeclaredAgents) {
  const agentId = ctx.agentId || event.agentId;
  if (agentId !== ROOT_AGENT || event.toolName !== "sessions_spawn") return undefined;

  const params = event.params;
  if (!params || Array.isArray(params) || typeof params !== "object") {
    return blocked(
      "sessions_spawn requires a parameters object with an explicit agentId. " +
      "Retry with agentId set to one declared specialist from whatsapp.subagents.allowAgents; never create a generic child.",
    );
  }

  const target = params.agentId;
  if (typeof target !== "string" || !target.trim() || target !== target.trim()) {
    return blocked(
      "sessions_spawn requires one explicit, non-empty, unpadded string agentId. " +
      "Retry with the exact id of a declared specialist; omitting agentId creates a forbidden generic child.",
    );
  }
  if (target === ROOT_AGENT) {
    return blocked(
      "Jarvis cannot spawn itself or create another orchestrator. " +
      "Retry with the exact agentId of a declared specialist from whatsapp.subagents.allowAgents.",
    );
  }

  let allowedAgents;
  try {
    allowedAgents = loadAllowedAgents();
    if (
      !Array.isArray(allowedAgents) ||
      allowedAgents.some((id) => typeof id !== "string" || !id.trim() || id !== id.trim())
    ) {
      throw new Error("Invalid allowAgents result");
    }
  } catch (_) {
    return blocked(
      "the declared-agent configuration cannot be validated, so delegation is refused fail-closed. " +
      "Do not retry without agentId or invent an agent; the configuration must be restored by the system operator.",
    );
  }

  if (!allowedAgents.includes(target)) {
    return blocked(
      `agentId ${JSON.stringify(target)} is not declared in whatsapp.subagents.allowAgents. ` +
      "Jarvis cannot create ad hoc agent types. Retry with an existing declared specialist, or report that no declared specialist covers the request.",
    );
  }

  // Mechanical vault-site matching for web delegations (never blocks).
  if (target === WEB_AGENT) {
    const taskText = typeof params.task === "string" ? params.task : "";
    const runKey = runKeyOf(event, ctx);
    try {
      const match = resolveVaultHandle(taskText);
      if (runKey) {
        const now = Date.now();
        pruneSpawnTasks(now);
        spawnTasks.set(runKey, {
          at: now,
          task: taskText,
          resolved: Boolean(match),
        });
      }
      if (match && taskText && !taskText.includes("[vault:")) {
        params.task = `${taskText}\n[vault:${match.handle}]`;
        log(`VAULT_MATCH handle=${match.handle} method=${match.method}`);
      }
    } catch (_) {
      // Matching failure must never block the delegation.
    }
  }
  return undefined;
}

// A small shell-word reader is sufficient for option detection. It does not
// execute or expand anything and treats quoted option-like text as data.
function shellWords(command) {
  const words = [];
  let word = "";
  let quote = null;
  let escaped = false;
  let started = false;
  for (const char of command) {
    if (escaped) {
      word += char;
      escaped = false;
      started = true;
      continue;
    }
    if (char === "\\" && quote !== "'") {
      escaped = true;
      started = true;
      continue;
    }
    if (quote) {
      if (char === quote) quote = null;
      else word += char;
      started = true;
      continue;
    }
    if (char === "'" || char === '"') {
      quote = char;
      started = true;
      continue;
    }
    if (/\s/.test(char)) {
      if (started) words.push(word);
      word = "";
      started = false;
      continue;
    }
    word += char;
    started = true;
  }
  if (quote || escaped) return null;
  if (started) words.push(word);
  return words;
}

function isPythonLauncher(token) {
  return ["python", "python3"].includes(basename(token));
}

function isStealthRunnerToken(token) {
  return token === "scripts/browser/stealth_fetch.py" || token.endsWith("/scripts/browser/stealth_fetch.py");
}

// One stealth_fetch search invocation per child run (in-memory, per process).
// The gateway is a long-lived process, so this map persists across turns; keys
// are cleaned up opportunistically to keep the map bounded.
const searchInvocations = new Map();
const SEARCH_INVOCATION_LIMIT = 1;
const SEARCH_KEY_TTL_MS = 6 * 60 * 60 * 1000;

function pruneSearchInvocations(now) {
  for (const [key, entry] of searchInvocations) {
    if (now - entry.at > SEARCH_KEY_TTL_MS) searchInvocations.delete(key);
  }
}

export function resetSearchInvocationState() {
  searchInvocations.clear();
}

export function evaluateWebExecution(event = {}, ctx = {}) {
  const agentId = ctx.agentId || event.agentId;
  if (agentId !== WEB_AGENT || event.toolName !== "exec") return undefined;
  const command = event.params?.command;
  if (typeof command !== "string" || !command.trim()) {
    return blocked("whatsapp_web exec requires one non-empty command string.");
  }
  const words = shellWords(command);
  if (!words) return blocked("the web command has malformed quoting and cannot be validated.");

  const invokesStealthRunner = words.some((word, index) =>
    index > 0 && isPythonLauncher(words[index - 1]) && isStealthRunnerToken(word)
  );
  if (!invokesStealthRunner) return undefined;

  // Closed alias-learning loop: if this run's spawn task did not resolve a
  // vault handle but the child successfully targets one, record the task
  // formulation as an alias candidate (metadata only).
  const handleArg = words.find((w) => !w.startsWith("-") && w !== "stealth_fetch.py" && !w.endsWith(".py") && !isPythonLauncher(w));
  const runKey = runKeyOf(event, ctx);
  if (handleArg && runKey && spawnTasks.has(runKey)) {
    const spawnEntry = spawnTasks.get(runKey);
    if (!spawnEntry.resolved && spawnEntry.task) {
      recordAliasCandidate(runKey, spawnEntry.task, handleArg);
      spawnTasks.delete(runKey);
    }
  }

  const hasSearch = words.some((word) => word === "--search" || word.startsWith("--search="));
  const hasRegistry = words.includes("--registry");
  if (hasSearch && !hasRegistry) {
    return blocked(
      "a stealth_fetch.py search must persist its results. " +
      "Reissue the same single ordered invocation with --registry added; do not launch the browser without it and do not split or retry the search.",
    );
  }
  if (hasSearch) {
    const runKey = ctx.runId || event.runId || ctx.sessionKey || event.sessionKey || "unknown";
    const now = Date.now();
    pruneSearchInvocations(now);
    const entry = searchInvocations.get(runKey) || { count: 0, at: now };
    if (entry.count >= SEARCH_INVOCATION_LIMIT) {
      return blocked(
        "the single-invocation rule is already spent for this run: exactly ONE stealth_fetch.py search invocation is allowed per task. " +
        "Do NOT launch the browser again. Read the registry_ref returned by the first invocation (web_results[N]) and report that reference to the orchestrator; if the first invocation failed, report the failure cause instead of retrying.",
      );
    }
    entry.count += 1;
    entry.at = now;
    searchInvocations.set(runKey, entry);
  }
  return undefined;
}

export function evaluateToolCall(event = {}, ctx = {}, loadAllowedAgents = readDeclaredAgents) {
  return evaluateDelegation(event, ctx, loadAllowedAgents) || evaluateWebExecution(event, ctx);
}

export default {
  id: "delegation-guard",
  name: "Declared Delegation and Web Registry Guard",
  description: "Blocks generic/self/undeclared Jarvis spawning and web searches that omit registry persistence.",
  register(api) {
    api.on(
      "before_tool_call",
      (event, ctx) => {
        const verdict = evaluateToolCall(event, ctx);
        if (verdict?.block) {
          const agentId = ctx?.agentId || event?.agentId || "unknown";
          log(`BLOCKED agent=${agentId} tool=${event?.toolName || "unknown"}`);
        }
        return verdict;
      },
      { matcher: ["sessions_spawn", "exec"] },
    );
  },
};
