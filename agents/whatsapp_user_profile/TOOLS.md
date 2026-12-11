# TOOLS.md — User Profile sub-agent

## Transcript (read-only)
`~/.openclaw/agents/whatsapp/agent/openclaw-agent.sqlite`, table
`transcript_events`. Read `event_json` rows; `role=user` = the user,
`role=assistant` = the root agent. Query small windows (last 3 days, or a
specific seq range) — never a huge range in one call.

## Files
- READ:
  - `<workspace>/wiki/` — `index.md` first, then only user-relevant pages
    (`concepts/`, `entities/`, `syntheses/`, `sources/`, `personal/secure/`).
    You are READ-ONLY on the wiki; never write a wiki page.
  - `memory/` (daily `YYYY-MM-DD.md`, `events/`, `.dreams`), `MEMORY.md`,
    `logs/`.
- WRITE (your files only):
  - `system/user_profile/user-update-draft.md` — daily draft (replace today's).
  - `USER.md` — consolidated main profile (≤ 4,000 chars; enforce).
  - `system/user_profile/user-knowledge.md` — detailed base (no sensitive values).
  - `system/user_profile/runs.log` — append one line per run.
  - `system/user_profile/secure-draft/<slug>.md` — draft of a NEW sensitive
    page for the wiki (value here, never in USER.md/user-knowledge.md).
  - `system/user_profile/backups/` — timestamped backups before edits.
- NEVER: `behavior-notes.md`, `positive-notes.md`, watcher files, root agent
  sqlite, wiki pages (only read the wiki — `whatsapp_wiki` is the only writer).

## Budget
Keep tool calls low. Read once, consolidate once, log once, stop.
