# TOOLS.md — Quality sub-agent

## Scripts (exec, read-only except improvement files)
Use `python3 scripts/watcher/...` from `<workspace>`.

- **promise_done.py** — promise utilities.
  - `list --open` — list open promises.
  - `done <message_id_or_key>` — mark a specific open promise done.
  - `done --all-open` — mark all open done (use after reconciliation).
  - `reinject` — print the context block the root agent sees (debug).
- **watcher_run.py** — run the incremental watcher (`--json`; read-only capture).
- **classify.py** — local bekko classifier (`--text "..." --json`), 0 token.
- **promise_done.py reinject** — verify what is currently surfaced to the root agent.

## Transcript (read-only)
Read via sqlite3 on `~/.openclaw/agents/whatsapp/agent/openclaw-agent.sqlite`:
```sql
SELECT seq, json_extract(event_json,'$.message.role') role,
       json_extract(event_json,'$.message.content[0].text') text,
       json_extract(event_json,'$.message.toolName') tool,
       json_extract(event_json,'$.message.details.status') status,
       json_extract(event_json,'$.message.details.exitCode') exit
FROM transcript_events
WHERE seq BETWEEN ? AND ? AND json_extract(event_json,'$.type')='message'
ORDER BY seq;
```
Cross "said" (role=assistant) with "done" (role=toolResult, in reply window).

## Improvement files you may WRITE (bounded)
- `system/watcher/behavior-notes.md` — append/compress dated entries.
- `system/watcher/positive-notes.md` — append positive notes. YOU are the single writer:
  consolidate from `system/watcher/positive-captures.jsonl` (raw captures written by the
  watcher, 0-token). Never let the watcher write this file.
- `system/watcher/positive-captures.jsonl` — read-only for you (raw watcher captures).
- `system/quality/metrics.jsonl` — append one trend-metric line per daily batch (English keys).
- `system/watcher/backups/` — timestamped copies before edits.
- `system/watcher/watcher-alerts.jsonl` — you may add a `resolved` field (append-only
  via a new line is NOT allowed for alerts — instead mark resolution in
  behavior-notes.md; do not rewrite alerts file destructively).

## Files you NEVER write
- `USER.md`, `whatsapp_user_profile/user-knowledge.md` (user-profile sub-agent owns them).
- `AGENTS.md`, `SOUL.md` — only EVER via a validated HITL patch
  request; default: no writes, just suggestions.
- Root agent runtime sqlite / logs.
