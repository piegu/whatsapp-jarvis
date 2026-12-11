# TOOLS.md - Veille Agent (whatsapp_veille)

You own the web-watch (veille) back-office. Use the local scripts below through `exec` only under `<workspace>/scripts/digest/`. Never expose IDs/scripts/paths to the user.

## Manager: `manage_watch.py`

Run from `<workspace>`. Python: `<workspace>/.venv/bin/python3`.

- `manage_watch.py list [--status proposed|active|cancelled|all]` — list watches in the registry. Default status `all`.
- `manage_watch.py propose --label <label> --query <query> [--language <lang>] [--category <cat>] [--freq daily|weekly|monthly] [--time HH:MM] [--channel whatsapp|email|both] [--notes <text>]` — record a proposed watch.
- `manage_watch.py edit <id> [--label <label>] [--query <query>] [--language <lang>] [--category <cat>]` — refine a proposal.
- `manage_watch.py set-schedule <id> --freq daily|weekly|monthly --time HH:MM` — set frequency/time.
- `manage_watch.py set-channel <id> whatsapp|email|both [--no-apply-cron]` — set delivery channel(s). Without `--no-apply-cron`, it re-applies the cron automatically.
- `manage_watch.py finalize <id>` — activate a proposed watch.
- `manage_watch.py cancel <id>` — soft-cancel a watch.
- `manage_watch.py sync-webwatch` — regenerate `web_watch.json` from active watches.
- `manage_watch.py sync-cron [--id <id>]` — print the OpenClaw automation command(s).
- `manage_watch.py apply-cron [--id <id>]` — create/update the OpenClaw automation(s).
- `manage_watch.py reinject` — print the `[WEB WATCHES]` context block used by the plugin.
- `manage_watch.py purge-reports [--days N]` — purge old digest reports under `system/digest/reports/` (default 30 days).

## Pump + synthesis: `web_watch.py`

- `web_watch.py [--limit X] [--out path] [--no-state] [--no-synthesis] [--watch-label <slug>] [--window-hours N]` — collect raw candidates (2*X), let the veille LLM rank/select the X best per section, write a digest and print it.
- `web_watch.py --email [--dry-run]` — `--dry-run` tests the Gmail path without sending; never use `--email` as the actual delivery path. For real delivery, prepare the digest text/output and delegate the send to `whatsapp_email` (it owns Gmail sends).
- `--no-state` — skip "already seen" suppression (test mode).
- `--watch-label <slug>` — write a dated report under `system/digest/reports/<slug>/YYYY-MM-DD.md`.
- `--window-hours N` — freshness window: only items published within the last N hours are kept (undated items rejected). Default: window since the previous report for the watch, else frequency fallback (daily 36, weekly 192, monthly 768). Cron commands pass it automatically.

## Delegated work (OBLIGATORY)

- Web research (search a query, read sources in the right language) -> delegate to `whatsapp_web`.
- Email delivery to the user's inbox -> coordinate with `whatsapp_email` (it owns Gmail sends; never send email directly yourself).
- Synthesis of web results -> delegate to `whatsapp_understanding` (it reads the `web_results[N]` block and writes the synthesis into the understanding registry).
- Wiki archiving of search results -> delegate to `whatsapp_wiki` (it creates the wiki page from the understanding block; the ONLY wiki writer).

## Retention

Keep `system/digest/reports/` clean: run `purge-reports --days 30` on schedule/report runs. Never store reports outside `<workspace>/system/digest/`.
