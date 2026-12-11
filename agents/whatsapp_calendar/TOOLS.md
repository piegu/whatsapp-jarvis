# TOOLS.md - Calendar Agent

## Google Calendar (MCP)

- **Access:** `google-workspace` MCP server (native OpenClaw MCP, OAuth-authenticated, token stored locally with auto-refresh).
- **Tools (Calendar only):**
  - `google-workspace__list-calendars` — list accessible calendars
  - `google-workspace__list-events` — list events from one or more calendars
  - `google-workspace__create-event` — create single or recurring events
  - `google-workspace__update-event` — update events (incl. single instances of recurring)
  - `google-workspace__delete-event` — delete events
  - `google-workspace__search-events` — search events by text
  - `google-workspace__get-freebusy` — check availability across calendars
  - `google-workspace__list-colors` — list available event colors
- **Operations:** create, read, update, delete events; check availability (free/busy); recurring events.
- **Credentials:** OAuth via `client_secret.json` (stored at `<workspace>/credentials/`), token auto-refreshed.

## Scheduling

- **Tool:** `openclaw automations` (native scheduler)
- **Action:** `action_schedule`
- **Usage:** `openclaw automations create "<cron>" "<prompt>" --agent whatsapp_calendar --announce --channel whatsapp --to <contact>`
- **Recurrence types:** `--at` (one-time), `--every` (fixed interval), `--cron` (cron expression with `--tz`)

## Timezone

- The user's timezone is defined in `USER.md` (shared workspace) — the single source of truth. Never hardcode it here.
- Always interpret dates/times in the user's timezone (see `USER.md`) unless explicitly stated otherwise.
