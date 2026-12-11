// clock-context
//
// Injects the current date/time into Jarvis's context at the start of every
// root-agent turn (agent_turn_prepare), so Jarvis always knows:
//   - the current UTC date and time (authoritative, unambiguous),
//   - the user's timezone (read from USER.md, single source),
//   - the user's local date/time (derived from the timezone).
//
// Why: Jarvis previously tried to run `exec date` to answer "what time is it?",
// which the orchestrator-isolation-guard blocks (Jarvis is a pure orchestrator).
// That caused a wasted LLM call + latency. Injecting the clock removes the need
// for any tool call for time questions.
//
// Append only the volatile exact time after the current user message. This keeps
// the large system prompt byte-stable for provider prompt caching.
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const USER_MD = `${WORKSPACE}/USER.md`;
const INSTANCE_JSON = `${WORKSPACE}/instance.json`;
const FALLBACK_TZ = "UTC";
const ROOT_AGENT = "whatsapp";

// Matches: `- **Timezone:** <City, Country> — `IANA/Zone` (UTC±N)`
const TZ_RE = /\*\*Timezone:\*\*.*?`([A-Za-z_+\-/]+)`/;

function getTimezone() {
  try {
    const inst = JSON.parse(readFileSync(INSTANCE_JSON, "utf-8"));
    if (typeof inst.user_timezone === "string" && inst.user_timezone) return inst.user_timezone;
  } catch (_) {
    // fall through to USER.md / fallback
  }
  try {
    const text = readFileSync(USER_MD, "utf-8");
    const m = TZ_RE.exec(text);
    if (m) return m[1];
  } catch (_) {
    // fall through to fallback
  }
  return FALLBACK_TZ;
}

function formatInTz(tz, opts) {
  try {
    return new Intl.DateTimeFormat("en-US", { timeZone: tz, ...opts }).format(new Date());
  } catch (_) {
    return "";
  }
}

export default {
  id: "clock-context",
  name: "Clock Context",
  description:
    "Injects the current UTC date/time and the user's local date/time into Jarvis's context at every root-agent turn, so Jarvis always knows the time without running any tool.",
  register(api) {
    api.on(
      "agent_turn_prepare",
      async (event, ctx) => {
        if (ctx.agentId && ctx.agentId !== ROOT_AGENT) return undefined;
        const tz = getTimezone();
        const now = new Date();
        const utc = now.toISOString().replace("T", " ").slice(0, 19) + " UTC";
        const local = formatInTz(tz, {
          year: "numeric", month: "2-digit", day: "2-digit",
          hour: "2-digit", minute: "2-digit", second: "2-digit",
          hour12: false,
        });
        const block =
          "[system-context]\n[CURRENT TIME]\n" +
          `UTC: ${utc}\n` +
          `User timezone: ${tz}\n` +
          `User local time: ${local}\n` +
          "[/CURRENT TIME]\n[/system-context]";
        return { appendContext: block };
      },
      { matcher: [ROOT_AGENT] }
    );
  },
};
