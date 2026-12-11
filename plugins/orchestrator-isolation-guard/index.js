// Orchestrator Isolation Guard (plugin)
// Enforces Jarvis as a PURE ORCHESTRATOR: the root whatsapp agent must never
// execute local scripts, touch the filesystem, or call the google-workspace MCP
// (Gmail/Calendar) directly. It delegates ALL execution and domain work to
// sub-agents (whatsapp_multimedia, whatsapp_docs, whatsapp_wiki, whatsapp_web,
// whatsapp_calendar, whatsapp_email, ...).
//
// WHY a plugin and not tools.deny: OpenClaw's tools.deny is INHERITED
// parent -> child. Adding exec/read/write/edit/process or google-workspace__*
// to Jarvis's deny list would propagate to every sub-agent and break them
// (sub-agents NEED the google-workspace MCP and their local scripts). This
// plugin blocks these tools ONLY on the root whatsapp agent, leaving
// sub-agents intact.
//
// Modeled exactly on browser-isolation-guard (which restricts the browser tool
// to whatsapp_web only).
import { appendFileSync } from "node:fs";
import { dirname, resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = join(WORKSPACE, "logs", "orchestrator-isolation-guard.log");

const ORCHESTRATOR_AGENT = "whatsapp";
const BLOCKED_TOOLS = ["exec", "read", "write", "edit", "process", "apply_patch", "wiki_apply"];

// All google-workspace MCP tools (Gmail + Calendar) exposed by the MCP
// toolFilter. Jarvis must NEVER call these directly — it delegates to
// whatsapp_email / whatsapp_calendar.
const BLOCKED_GOOGLE_WORKSPACE_TOOLS = [
  "google-workspace__batch-update-emails",
  "google-workspace__create-contact",
  "google-workspace__create-draft",
  "google-workspace__create-event",
  "google-workspace__create-label",
  "google-workspace__delete-contact",
  "google-workspace__delete-email",
  "google-workspace__delete-event",
  "google-workspace__delete-label",
  "google-workspace__get-contact",
  "google-workspace__get-email",
  "google-workspace__get-freebusy",
  "google-workspace__list-calendars",
  "google-workspace__list-colors",
  "google-workspace__list-contacts",
  "google-workspace__list-emails",
  "google-workspace__list-events",
  "google-workspace__list-labels",
  "google-workspace__search-events",
  "google-workspace__send-draft",
  "google-workspace__send-email",
  "google-workspace__update-contact",
  "google-workspace__update-draft",
  "google-workspace__update-email",
  "google-workspace__update-event",
  "google-workspace__update-label",
];

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function blockReason(toolName) {
  if (toolName.startsWith("google-workspace__")) {
    return `Jarvis is a pure orchestrator and does not access Gmail or Google Calendar directly. The "${toolName}" tool is blocked on the root agent. Delegate the task to the appropriate sub-agent (whatsapp_email for Gmail, whatsapp_calendar for Calendar) via sessions_spawn.`;
  }
  return `Jarvis is a pure orchestrator and does not execute local scripts or touch the filesystem directly. The "${toolName}" tool is blocked on the root agent. Delegate the task to the appropriate sub-agent (whatsapp_multimedia, whatsapp_docs, whatsapp_wiki, whatsapp_web, or whatsapp_calendar) via sessions_spawn.`;
}

export default {
  id: "orchestrator-isolation-guard",
  name: "Orchestrator Isolation Guard",
  description:
    "Block direct execution tools (exec/read/write/edit/process/apply_patch) AND the google-workspace MCP (Gmail/Calendar) on the root whatsapp agent only, so Jarvis acts as a pure orchestrator. Sub-agents keep these tools.",
  register(api) {
    api.on(
      "before_tool_call",
      async (event, ctx) => {
        const toolName = event.toolName;
        const isBlocked =
          BLOCKED_TOOLS.includes(toolName) ||
          BLOCKED_GOOGLE_WORKSPACE_TOOLS.includes(toolName);
        if (!isBlocked) {
          return;
        }
        const agentId = ctx.agentId || event.agentId;
        if (agentId !== ORCHESTRATOR_AGENT) {
          return;
        }
        log(`BLOCKED agent=${agentId} tool=${toolName}`);
        return {
          block: true,
          blockReason: blockReason(toolName),
        };
      },
      { matcher: [...BLOCKED_TOOLS, ...BLOCKED_GOOGLE_WORKSPACE_TOOLS] }
    );
  },
};
