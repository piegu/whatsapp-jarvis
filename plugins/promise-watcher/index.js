// Quality watcher plugin (post-message, ~0 token).
//
// Two responsibilities, both cheap and non-blocking:
//   1. RUN  — after each outbound root-agent reply, fire the local watcher script
//      (incremental sqlite read + bekko classify + write promises/alerts).
//      Fire-and-forget, no LLM.
//   2. RE-INJECT — at the start of each root-agent turn (before_prompt_build),
//      add open high-confidence promises + recent behavioral notes so
//      the root agent can act on outstanding commitments BEFORE replying.
//
// System-context injection avoids duplicating these notes in every user turn.
// The watcher NEVER blocks or rewrites in real time: it is the posterior
// auditor (spec v1). Guardrails handle real-time blocking/rewriting.
import { execFile, execFileSync } from "node:child_process";
import { homedir } from "node:os";
import { resolve } from "node:path";

const __dirname0 = resolve(new URL(".", import.meta.url).pathname);
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname0, "..", "..");
const PYTHON = process.env.AGENT_PYTHON || `${WORKSPACE}/.venv/bin/python3`;
const WATCHER_RUN = `${WORKSPACE}/scripts/watcher/watcher_run.py`;
const REINJECT = `${WORKSPACE}/scripts/watcher/promise_done.py`;
const ROOT_AGENT = "whatsapp";

// Debounce watcher runs: several outbound hooks can fire within one burst;
// the watcher is incremental, so one run per short window suffices and avoids
// cold-starting the embedding model repeatedly.
const DEBOUNCE_MS = 3000;
let lastWatcherRun = 0;

function runWatcher() {
  const now = Date.now();
  if (now - lastWatcherRun < DEBOUNCE_MS) return;
  lastWatcherRun = now;
  execFile(PYTHON, [WATCHER_RUN, "--json"], { timeout: 90000, maxBuffer: 4 * 1024 * 1024 }, () => {
    // Best-effort; failures are logged by the script and never block replies.
  });
}

function reinjectBlock() {
  try {
    const out = execFileSync(PYTHON, [REINJECT, "reinject"], {
      timeout: 20000,
      maxBuffer: 64 * 1024,
      encoding: "utf8",
    });
    return (out || "").trim() || null;
  } catch (_) {
    return null;
  }
}

export default {
  id: "promise-watcher",
  name: "Promise Watcher",
  description:
    "Quality watcher: post-message capture (local, 0 token) + re-inject open promises into the root agent context. Never blocks, never rewrites.",
  register(api) {
    // ---- Capture: run the incremental watcher after each outbound send ----
    api.on("message_sent", (event, ctx) => {
      if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return;
      runWatcher();
    });

    // The final reply is often delivered as a reply payload; capture there too.
    api.on("reply_payload_sending", (event, ctx) => {
      if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return;
      runWatcher();
    });

    // ---- Re-inject open promises / behavioral notes at turn start ----
    api.on(
      "before_prompt_build",
      async (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return;
        const block = reinjectBlock();
        if (!block) return undefined;
        return { appendSystemContext: block };
      },
      { matcher: [ROOT_AGENT] }
    );
  },
};
