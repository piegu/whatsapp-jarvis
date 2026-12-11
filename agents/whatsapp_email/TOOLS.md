# TOOLS.md - Email Agent

## Mailbox (MCP)

- **Access:** `email` MCP server (`mcp-email-server` via `uvx`), using the IMAP/SMTP provider configured by the operator.
- **Tools (all prefixed `email__`):**
  - `list_available_accounts` — list configured accounts
  - `list_emails_metadata` — search/list emails (ALWAYS pass `since` or `subject`; unbounded queries fail with `query_too_broad`)
  - `get_emails_content` — read full email content
  - `send_email` — send new emails or replies
  - `forward_email` — forward an email
  - `save_draft` — create a draft
  - `save_to_mailbox` — save an email to a mailbox
  - `delete_emails` — delete emails
  - `set_email_flags` — mark read/unread, flag, answer
  - `set_email_tags` / `list_email_tags` — IMAP keywords/tags
  - `mark_emails_as_read` — mark as read
  - `move_emails` — move emails between mailboxes
  - `archive_emails` — archive emails
  - `list_mailboxes` — list the mailbox tree
  - `create_mailbox` — create a mailbox/folder
  - `get_attachment_content` / `download_attachment` — attachments (download disabled in config)
  - `email_command` — natural-language email command
- **Operations:** send, read, summarize, organize emails; drafts; folders; flags.
- **Credentials:** IMAP/SMTP credentials in `~/.config/mcp-email-server/config.toml` (never log, never commit).

## Watcher pipeline (proactive, 0-token)

- **Watcher script:** `scripts/email/email_watch.py` — polls the mailbox via IMAP (read-only, credentials from the MCP config), writes new emails to `system/email/intake/YYYY-MM-DD.jsonl`. Runs on a systemd timer every 30 min, wake hours 07:00-22:00. No LLM.
- **Prep helper:** `scripts/email/email_qualify_prep.py` — prints new (unqualified) intake records for the batch; prints `NO_NEW_EMAILS` when nothing new.
- **Batch automation:** `email-qualify-batch` (3x/day 07:30/12:30/17:30) — qualifies + writes reply proposals (NO drafts), writes `system/email/qualified.md`.

## Output files (back-office, never to the user)

- `system/email/intake/YYYY-MM-DD.jsonl` — raw new-email records (watcher).
- `system/email/qualified.md` — qualified items (category + urgency + reply proposal) for the anticipation sub-agent.
- `system/email/qualified.log` — one line per processed email.
- `system/email/state.json` — watcher cursor.
- `system/email/qualified_state.json` — which intake ids have been handed to the batch.

## Email conventions

- Always confirm recipient, subject, and body before sending.
- Keep emails concise and professional.
- Use the user's preferred language.
