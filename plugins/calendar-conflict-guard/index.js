// ---------------------------------------------------------------------------
// calendar-conflict-guard
//
// Hard technical guard for the whatsapp_calendar sub-agent: before any
// google-workspace__create-event / update-event call, query the Google
// Calendar freebusy API and BLOCK the write when the requested window
// overlaps an existing busy block. The sub-agent can only override the block
// when the user explicitly confirmed the overlap: the event description must
// then contain the literal marker [overlap-confirmed].
//
// For update-event, the event's own current window is excluded from the
// conflict check (moving an event must not conflict with itself).
//
// Token handling: this plugin NEVER refreshes the OAuth token (single-owner
// rule — only the vendored mcp-google server and google-token-refresh write
// tokens.json). On 401 it re-reads tokens.json once (google-token-refresh may
// have refreshed it in the background) and retries; if still unauthorized the
// check fails open with a logged warning (the AGENTS.md instruction to check
// get-freebusy remains the second line of defense).
// ---------------------------------------------------------------------------

import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { mkdirSync, appendFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKSPACE = process.env.JARVIS_WORKSPACE || resolve(__dirname, "..", "..");
const LOG_FILE = `${WORKSPACE}/logs/calendar-conflict-guard.log`;
const TOKEN_PATH = `${homedir()}/.config/google-calendar-mcp/tokens.json`;

const TARGET_TOOLS = [
  "google-workspace__create-event",
  "google-workspace__update-event",
];

const OVERLAP_MARKER = "[overlap-confirmed]";

function log(msg) {
  const line = `[${new Date().toISOString()}] ${msg}\n`;
  try {
    mkdirSync(dirname(LOG_FILE), { recursive: true });
    appendFileSync(LOG_FILE, line);
  } catch (_) {
    console.error("[calendar-conflict-guard]", msg);
  }
}

function isCalendarAgent(agentId) {
  return agentId === "whatsapp_calendar";
}

function parseDate(value) {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

async function loadAccessToken() {
  const raw = await readFile(TOKEN_PATH, "utf-8");
  const tokens = JSON.parse(raw);
  if (!tokens.access_token) throw new Error("tokens.json missing access_token");
  return tokens.access_token;
}

async function freebusy(calendarId, timeMin, timeMax, accessToken) {
  const res = await fetch("https://www.googleapis.com/calendar/v3/freeBusy", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${accessToken}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      timeMin,
      timeMax,
      items: [{ id: calendarId }],
    }),
  });
  if (res.status === 401) {
    const err = new Error("unauthorized");
    err.status = 401;
    throw err;
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`freebusy HTTP ${res.status}: ${text.slice(0, 300)}`);
  }
  const data = await res.json();
  const cal = data.calendars && data.calendars[calendarId];
  return (cal && cal.busy) || [];
}

async function getEventWindow(calendarId, eventId, accessToken) {
  const res = await fetch(
    `https://www.googleapis.com/calendar/v3/calendars/${encodeURIComponent(calendarId)}/events/${encodeURIComponent(eventId)}`,
    { headers: { Authorization: `Bearer ${accessToken}` } }
  );
  if (!res.ok) return null;
  const ev = await res.json();
  const s = ev.start && (ev.start.dateTime || ev.start.date);
  const e = ev.end && (ev.end.dateTime || ev.end.date);
  if (!s || !e) return null;
  return { start: new Date(s), end: new Date(e) };
}

function isAllDayBlock(b) {
  const bs = parseDate(b.start);
  const be = parseDate(b.end);
  if (!bs || !be) return false;
  const isMidnightStart = bs.toISOString().endsWith("T00:00:00.000Z");
  const durationH = (be - bs) / 3600000;
  return isMidnightStart && durationH > 0 && durationH % 24 === 0;
}

// JARVIS fix 2026-11-19: all-day events (e.g. a trip spanning several days)
// must never block a specific timed slot. freebusy reports them as midnight-
// anchored blocks whose duration is a whole number of days; exclude them.
function nonAllDay(busy) {
  return busy.filter((b) => !isAllDayBlock(b));
}

function overlaps(start, end, busy) {
  return busy.some((b) => {
    const bs = parseDate(b.start);
    const be = parseDate(b.end);
    if (!bs || !be) return false;
    return start < be && end > bs;
  });
}

function overlapsExcluding(start, end, busy, own) {
  if (!own) return overlaps(start, end, busy);
  return busy.some((b) => {
    const bs = parseDate(b.start);
    const be = parseDate(b.end);
    if (!bs || !be) return false;
    // Skip busy blocks fully contained in the event's own current window
    // (the event itself). Partial overlaps with other events still count.
    if (bs >= own.start && be <= own.end) return false;
    return start < be && end > bs;
  });
}

function fmt(d) {
  return d.toISOString();
}

export default {
  id: "calendar-conflict-guard",
  name: "Calendar Conflict Guard",
  description:
    "Blocks create-event/update-event when the requested slot overlaps an existing Google Calendar event; [overlap-confirmed] in the description overrides.",
  register(api) {
    api.on(
      "before_tool_call",
      async (event, ctx) => {
        const toolName = event.toolName;
        const agentId = ctx.agentId || event.agentId;
        if (!TARGET_TOOLS.includes(toolName)) return;
        if (!isCalendarAgent(agentId)) return;

        const params = event.params || {};
        const calendarId = params.calendarId || process.env.JARVIS_CALENDAR_ID || "primary";
        const start = parseDate(params.start);
        const end = parseDate(params.end);
        if (!start || !end || end <= start) return; // malformed -> let MCP validate

        const description = typeof params.description === "string" ? params.description : "";
        if (description.includes(OVERLAP_MARKER)) {
          log(`ALLOWED (marker) agent=${agentId} tool=${toolName} ${fmt(start)} -> ${fmt(end)}`);
          return;
        }

        // Widen the freebusy window slightly so boundary-touching blocks are seen.
        const timeMin = new Date(start.getTime() - 60_000).toISOString();
        const timeMax = new Date(end.getTime() + 60_000).toISOString();

        let accessToken;
        try {
          accessToken = await loadAccessToken();
        } catch (e) {
          log(`FAIL-OPEN (token read) agent=${agentId} tool=${toolName}: ${e.message}`);
          return;
        }

        let busy;
        try {
          busy = await freebusy(calendarId, timeMin, timeMax, accessToken);
        } catch (e) {
          if (e.status === 401) {
            // google-token-refresh may have refreshed the token on disk; retry once.
            try {
              accessToken = await loadAccessToken();
              busy = await freebusy(calendarId, timeMin, timeMax, accessToken);
            } catch (e2) {
              log(`FAIL-OPEN (401 retry) agent=${agentId} tool=${toolName}: ${e2.message}`);
              return;
            }
          } else {
            log(`FAIL-OPEN (freebusy) agent=${agentId} tool=${toolName}: ${e.message}`);
            return;
          }
        }

        let own = null;
        if (toolName === "google-workspace__update-event" && params.eventId) {
          try {
            own = await getEventWindow(calendarId, params.eventId, accessToken);
          } catch (_) {
            own = null;
          }
        }

        const effectiveBusy = nonAllDay(busy);
        const conflict = overlapsExcluding(start, end, effectiveBusy, own);
        if (!conflict) {
          log(`ALLOWED agent=${agentId} tool=${toolName} ${fmt(start)} -> ${fmt(end)}`);
          return;
        }

        const conflictList = effectiveBusy
          .filter((b) => {
            const bs = parseDate(b.start);
            const be = parseDate(b.end);
            if (!bs || !be) return false;
            if (own && bs >= own.start && be <= own.end) return false;
            return start < be && end > bs;
          })
          .map((b) => `${b.start} -> ${b.end}`)
          .join("; ");

        log(
          `BLOCKED agent=${agentId} tool=${toolName} ${fmt(start)} -> ${fmt(end)} conflicts=[${conflictList}]`
        );
        return {
          block: true,
          blockReason:
            `CONFLICT: the requested slot ${fmt(start)} -> ${fmt(end)} overlaps an existing calendar event (${conflictList}). ` +
            `Do NOT create/modify the event as-is. Propose the nearest free slot(s) to the user instead. ` +
            `Only if the user EXPLICITLY confirms they want the overlapping time anyway, retry the same call with the literal marker ${OVERLAP_MARKER} added at the end of the event description.`,
        };
      },
      { matcher: TARGET_TOOLS }
    );
  },
};
