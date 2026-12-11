# TOOLS.md - Anticipation Executor

## File tools (direct)
- `read` / `write` — only your own back-office files under `system/anticipation/`
  (checklists/, feedback.jsonl, context-report.md, inbox.md, history/, runs.log).

## Delegation (via sessions_spawn)
- `whatsapp_web` — read-only web verification (flight times, hours, availability).
- `whatsapp_wiki` — save a durable fact to the wiki. You never write the wiki.

## Explicitly out of scope (never execute)
- Send email, create/prepare an email draft (requires explicit user approval
  first — Jarvis proposes on WhatsApp), create calendar event/invitation, payment,
  purchase, reservation, any irreversible or money-moving action. Mark
  `needs_user_approval` instead.
