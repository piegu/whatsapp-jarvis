import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/block-set-reminder.log`;

// ---------------------------------------------------------------------------
// block-set-reminder
//
// Mechanically blocks the legacy `set_reminder.py` tool so that NO dated event
// is ever recorded as a one-shot OpenClaw automation. All dated events must go
// to Google Calendar via the whatsapp_calendar sub-agent (MCP google-workspace).
//
// This is a hard technical block (regex on the exec command), NOT a soft
// AGENTS.md instruction: Jarvis cannot bypass it by "remembering" the rule.
//
// Hook:
//   - before_tool_call (exec)  -> block any command invoking set_reminder.py
// ---------------------------------------------------------------------------

const SET_REMINDER_RE = /set_reminder\.py/;

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    mkdirSync(dirname(LOG_FILE), { recursive: true });
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.log(line.trim());
  }
}

function isJarvisAgent(agentId) {
  return agentId === "whatsapp" || (typeof agentId === "string" && agentId.startsWith("whatsapp_"));
}

export default {
  id: "block-set-reminder",
  name: "Block Set Reminder",
  description: "Technically blocks set_reminder.py: any dated event must go through Google Calendar.",
  register(api) {
    api.on(
      "before_tool_call",
      (event, ctx) => {
        const toolName = event.toolName;
        const agentId = ctx.agentId || event.agentId;
        if (!isJarvisAgent(agentId)) {
          return;
        }
        if (toolName !== "exec") {
          return;
        }
        const commandText = typeof event?.params?.command === "string" ? event.params.command : "";
        if (!SET_REMINDER_RE.test(commandText)) {
          return;
        }
        log(`BLOCKED agent=${agentId} exec set_reminder ${commandText.slice(0, 300)}`);
        return {
          block: true,
          blockReason:
            "set_reminder.py is disabled. All dated events/reminders must be recorded in Google Calendar via the whatsapp_calendar sub-agent (google-workspace MCP create-event). Do not use set_reminder. If the user asked for a dated event, delegate to whatsapp_calendar.",
        };
      },
      { matcher: ["exec"] }
    );
  },
};
