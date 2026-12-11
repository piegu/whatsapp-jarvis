// Context Tool Masking (plugin)
// Removes the sub-agent business tools from Jarvis's (whatsapp) model context.
//
// WHY: OpenClaw's tools.deny only BLOCKS execution — the denied tools are still
// listed in the model prompt, so Jarvis can see (and try to use) tools it must
// not touch. This plugin goes further: it NARROWS the tool surface submitted to
// the model via the typed `before_prompt_build` hook, so the business tools
// (exec/read/write/edit/process/apply_patch, web_fetch/web_search/browser, and
// the google-workspace MCP) never appear in Jarvis's context at all.
//
// Scope: root `whatsapp` agent ONLY. Sub-agents (whatsapp_web, whatsapp_email,
// whatsapp_calendar, ...) keep their business tools — they are the ones that
// actually execute the work.
//
// Strategy: return a WHITELIST (toolsAllow) = every tool Jarvis may see, minus
// the business tools. Anything not listed is hidden from the prompt. Denied
// tools are listed too — harmless, since tools.deny already hides them — and
// this keeps the whitelist stable if a deny entry is ever removed.
import { appendFileSync } from "node:fs";
import { dirname, resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = join(WORKSPACE, "logs", "context-tool-masking.log");

const TARGET_AGENT = "whatsapp";

// Every tool OpenClaw can expose (core + denied + plugin + memory + wiki).
const ALL_TOOLS = [
  // Core tools
  "agents_list", "agents_wait", "apply_patch", "ask_user", "computer",
  "conversations_list", "conversations_send", "conversations_turn",
  "create_goal", "dashboard", "dismiss_task", "edit", "exec", "gateway",
  "get_goal", "github_identity_status", "github_publish", "heartbeat_respond",
  "image_generate", "message", "mobile_ui", "music_generate", "nodes",
  "openclaw", "pdf", "portal", "process", "progress_card", "read", "screen",
  "secrets", "session_status", "sessions", "sessions_history", "sessions_list",
  "sessions_search", "sessions_send", "sessions_spawn", "sessions_yield",
  "show_widget", "skill_workshop", "structured_output", "subagents",
  "suggest_task", "terminal", "transcripts", "tts", "update_goal",
  "video_generate", "view_image", "web_fetch", "web_search", "write",
  // Denied non-core tools (listed for stability; tools.deny already hides them)
  "automations", "canvas", "clawhub", "dir_fetch", "dir_list", "file_fetch",
  "file_write", "healthcheck", "intent", "node_inference", "notion", "spike",
  "taskflow", "tmux", "weather", "whatsapp_login",
  // Plugin tools
  "anticipation_resolve", "understanding_read", "user_search",
  // Memory
  "memory_get", "memory_search",
  // Wiki (read-only surface)
  "wiki", "wiki_get", "wiki_search",
  // Browser (handled exclusively by whatsapp_web)
  "browser",
];

// Business tools that belong to sub-agents only. Jarvis must never see them.
const BUSINESS_TOOLS = [
  "apply_patch", "edit", "exec", "process", "read", "write",
  "web_fetch", "web_search", "browser",
  "web_watch_propose", "web_watch_list", "web_watch_edit",
  "web_watch_set_schedule", "web_watch_set_channel",
  "web_watch_finalize", "web_watch_apply_cron", "web_watch_cancel",
  "web_watch_sync_cron",
];

// Keep the model surface aligned with the orchestrator contract in AGENTS.md.
// Execution, UI, media-generation and administrative tools remain available to
// the platform and specialist agents, but are not useful choices for Jarvis.
const WHITELIST = [
  "agents_list", "agents_wait", "subagents",
  "sessions_spawn", "sessions_yield",
  "message", "conversations_send",
  "understanding_read", "user_search",
  "memory_get", "memory_search",
  "wiki", "wiki_get", "wiki_search", "wiki_status", "wiki_lint",
];

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

export default {
  id: "context-tool-masking",
  name: "Context Tool Masking",
  description:
    "Narrow the tool surface submitted to the model for the root whatsapp agent so sub-agent business tools (exec/read/write/edit/process/apply_patch, web_fetch/web_search/browser, google-workspace) never appear in Jarvis's context. Sub-agents keep their tools.",
  register(api) {
    api.on(
      "before_prompt_build",
      async (event, ctx) => {
        const agentId = ctx.agentId;
        if (agentId !== TARGET_AGENT) {
          return;
        }
        log(`MASKED agent=${agentId} tools=${WHITELIST.length} allowed`);
        return { toolsAllow: WHITELIST };
      }
    );
  },
};
