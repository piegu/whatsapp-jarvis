# TOOLS.md - Wiki Agent

## Wiki vault

- **Path:** `<workspace>/wiki` (sources, concepts, reports, _attachments)
- **Plugin:** OpenClaw `memory-wiki` (bundled, enabled) — mode `isolated`
- **Writer:** ONLY `whatsapp_wiki` may write. All other agents read-only.

## Wiki tools

- **`wiki_apply`:** create/update a wiki page.
- **`wiki_get`:** read a wiki page.
- **`wiki_search`:** search the wiki (local semantic search, 0 tokens).
- **`wiki_lint`:** check wiki health.
- **`wiki_status`:** show wiki status.

## Ingestion

- **Entry point:** `python3 <workspace>/scripts/wiki/ingest-wiki.py <file.md> [--title "Titre"] [--agent whatsapp_wiki]`
- The script extracts the raw content block and ingests it via `openclaw wiki ingest`.
- Content-based dedup: if a source page already carries the same content hash, ingestion is skipped.

## Conventions

- **Content language:** the user's DEFAULT language provided by the orchestrator in the delegated task (the orchestrator forwards it — you do NOT read USER.md). Applies to content, page titles and file names. The extracted text of a source page keeps its original content language.
- **Naming rule (IMPORTANT):** every source page `.md` carries the **SAME name as its source file** (image or document), extension changed to `.md`. Source file name: `<nature>-YYYY-MM-DD-HHMMSS-<hash6>.<ext>` (e.g. `image-2026-09-03-165825-435e7f.jpg` → page `image-2026-09-03-165825-435e7f.md`). Natures: `image`, `document`, `scanned-pdf`. Never invent a descriptive slug — derive the page name from the archived file name.
- **Keep pages concise** — go to the essentials, never over-write.
- **Anti-duplication:** always check for existing content before creating a page.

## Timezone

- The user's timezone is defined in `USER.md` (shared workspace) — the single source of truth. Never hardcode it here.
- The daily maintenance run is scheduled by the automation (cron). The agent does not need to know the wall-clock time.
