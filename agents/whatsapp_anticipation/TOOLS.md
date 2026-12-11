# TOOLS.md - Anticipation Agent

You operate in back-office (cron-triggered, isolated session). You have
read-only access to the user's profile, calendar, email, wiki, and web. You
NEVER write to the user or to USER.md/user-knowledge.md.

## Read-only Google access (MCP `google-workspace`)

- `google-workspace__list-calendars` — list accessible calendars
- `google-workspace__list-events` — list events from one or more calendars
  (use a **>= 90-day window**, not 7 days)
- `google-workspace__search-events` — search events by text
- `google-workspace__get-freebusy` — check availability across calendars
- `google-workspace__list-emails` — list recent emails (subject/snippet)
- `google-workspace__get-email` — read a full email

> You do NOT have create/update/delete/send tools. If you need them, you don't —
> you are read-only by design.
>
> **Email caveat:** Gmail API must be enabled on the Google project. If
> `list-emails`/`get-email` fail, skip email gracefully and log it — never
> block the whole run on email.

## Profile & memory

- `memory_search` / `memory_get` — recall durable facts, prior decisions, saved
  content.
- `wiki_search` / `wiki_get` — recall non-sensitive durable facts, contacts,
  past saved content from the wiki vault.
- `user_search` — search the user profile store (USER.md, user-knowledge.md) for
  who the user is, his family, interests, preferences.

## Web / veille (proactive, multi-target, DELEGATED)

- You do NOT call `web_search` yourself. Delegate the watch to `whatsapp_web`
  **fire-and-forget**: ask it to WRITE its findings to
  `system/anticipation/web-watch.md` (overwrite, header with today's date), then
  continue immediately. Do NOT wait, do NOT call `sessions_yield`.
- At the start of each run, READ `system/anticipation/web-watch.md` (findings
  from the previous run) and integrate its signals. If it does not exist or is
  empty, skip web gracefully.

## Output files (back-office, never to the user)

- `system/anticipation/inbox.md` — current candidates ready to push to the orchestrator.
- `system/anticipation/history/YYYY-MM-DD.md` — dated record of each run's
  candidates and outcomes.
- `system/anticipation/digest.md` — morning recap (yesterday's activity +
  today's plan) for the orchestrator to forward.
- `system/anticipation/feedback.jsonl` — READ ONLY: the orchestrator's accept/reject/acted
  records (you never write this).
- `system/anticipation/runs.log` — one line per run.
- `system/anticipation/web-watch.md` — READ at start of each run; WRITTEN by the
  `whatsapp_web` sub-agent (fire-and-forget) with the latest web findings.
