#!/usr/bin/env python3
"""LLM refinement of wiki source pages: add a `## Reworked Content` section.

The nightly wiki-maintenance job runs this script with `--since <yesterday>`
so every page created the previous day gets a readable, structured rewrite
of its raw extracted text. `--all` performs the one-time backfill over every
existing source page.

Design rules (user-approved, 2026-10-28):
  - `## Extracted Text` is NEVER modified: it stays the original source of
    truth. The rewrite is added as a separate `## Reworked Content` section.
  - `personal/secure/` pages are excluded (sensitive content, no refinement).
  - The rewrite is idempotent: pages already carrying a `## Reworked Content`
    block are skipped unless `--force`.
  - Claims are regenerated after each rewrite so frontmatter stays in sync
    with the refined content (generate_claims prefers the reworked block).

Usage:
    python3 scripts/wiki/refine-wiki-pages.py --all [--dry-run] [--limit N]
    python3 scripts/wiki/refine-wiki-pages.py --since 2026-10-27 [--dry-run]
"""

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lib"))

from openclaw_infer import model_run_text, resolve_model  # noqa: E402

WIKI = HERE.parent.parent / "wiki"
SOURCES = WIKI / "sources"
REPORTS = WIKI / "reports"
LOGS = HERE.parent.parent / "logs"

START_MARK = "<!-- openclaw:reworked:start -->"
END_MARK = "<!-- openclaw:reworked:end -->"

PROMPT_TEMPLATE = """You are a wiki content refiner for a personal assistant.
Rewrite the RAW EXTRACTED TEXT below into clean, structured Markdown that a
personal assistant can easily read and search semantically.

Rules:
- Keep ALL facts from the raw text. Never invent, never omit facts.
- Convert tables into readable per-day / per-slot lists when the raw text is a
  timetable or a grid. Keep names, rooms, times and days exactly as given.
- Output language: {language}. Do not translate names or proper nouns.
- No commentary, no preamble, no explanation: output ONLY the rewritten
  Markdown content (no top-level title).
- If the raw text is already clean prose, lightly structure it (headings,
  bullet lists) without changing the wording.

RAW EXTRACTED TEXT:
---
{raw_text}
---
"""


def _read_frontmatter(md_text):
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", md_text, re.DOTALL)
    if not m:
        return {}, ""
    try:
        import yaml
        data = yaml.safe_load(m.group(1)) or {}
    except Exception:
        data = {}
    return data if isinstance(data, dict) else m.group(1), m.group(0)


def _extracted_text(md_text):
    """Return the raw fenced `## Extracted Text` content, or ''."""
    m = re.search(
        r"^## Extracted Text\s*\n```\s*\n(.*?)\n```",
        md_text, re.DOTALL | re.MULTILINE,
    )
    return m.group(1).strip() if m else ""


def _text_language(md_text):
    m = re.search(r"^## Text Language\s*\n\s*([a-z]{2,3})\s*$", md_text, re.MULTILINE)
    return m.group(1) if m else "en"


def _has_reworked(md_text):
    return START_MARK in md_text


def _insert_reworked(md_text, reworked):
    """Insert the `## Reworked Content` section right after `## Extracted Text`
    (before `## Notes`), wrapped in idempotency markers."""
    section = (
        "\n## Reworked Content\n" + START_MARK + "\n"
        + reworked.strip() + "\n" + END_MARK + "\n"
    )
    # Insert before `## Notes` when present.
    m = re.search(r"^## Notes\s*$", md_text, re.MULTILINE)
    if m:
        return md_text[:m.start()] + section.lstrip("\n") + "\n" + md_text[m.start():]
    # Otherwise append before `## Related` or at end.
    m = re.search(r"^## Related\s*$", md_text, re.MULTILINE)
    if m:
        return md_text[:m.start()] + section.lstrip("\n") + "\n" + md_text[m.start():]
    return md_text.rstrip("\n") + "\n" + section


def _is_source_page(path):
    try:
        rel = path.resolve().relative_to(SOURCES.resolve())
    except ValueError:
        return False
    if path.name == "index.md":
        return False
    # Exclude secure pages.
    if "personal" in rel.parts and "secure" in rel.parts:
        return False
    return True


def _page_date(path, md_text):
    """Best-effort page creation date (ingestedAt or file mtime)."""
    m = re.search(r"^ingestedAt:\s*(.+)$", md_text, re.MULTILINE)
    if m:
        raw = m.group(1).strip().strip("'\"")
        for fmt in ("%Y-%m-%d %H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw, fmt).date()
            except ValueError:
                continue
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).date()


def refine_page(path, dry_run=False, force=False):
    """Refine one page. Returns dict summary."""
    md_text = path.read_text(encoding="utf-8")
    if _has_reworked(md_text) and not force:
        return {"ok": True, "path": str(path), "skipped": "already-reworked"}
    raw = _extracted_text(md_text)
    if not raw or raw == "_No text._":
        return {"ok": True, "path": str(path), "skipped": "no-extracted-text"}
    lang = _text_language(md_text)
    prompt = PROMPT_TEMPLATE.format(language=lang, raw_text=raw[:12000])
    reworked, err = model_run_text(prompt, model=resolve_model("text_default"))
    if err or not reworked:
        return {"ok": False, "path": str(path), "error": err or "empty output"}
    # Strip a possible leading title the model may add despite instructions.
    reworked = re.sub(r"^#\s+.+\n+", "", reworked).strip()
    if dry_run:
        return {"ok": True, "path": str(path), "dry_run": True, "chars": len(reworked)}
    new_text = _insert_reworked(md_text, reworked)
    path.write_text(new_text, encoding="utf-8")
    # Regenerate claims so frontmatter reflects the refined content.
    try:
        from generate_claims import process_page
        process_page(path)
    except Exception as e:
        return {"ok": True, "path": str(path), "refined": True, "claims_error": str(e)}
    return {"ok": True, "path": str(path), "refined": True}


def main():
    ap = argparse.ArgumentParser(description="Refine wiki pages with LLM rewrites")
    ap.add_argument("--all", action="store_true", help="Backfill every source page")
    ap.add_argument("--since", help="Only pages ingested on/after this date (YYYY-MM-DD)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true", help="Re-refine already-reworked pages")
    args = ap.parse_args()

    if not args.all and not args.since:
        ap.error("either --all or --since is required")

    pages = sorted(p for p in SOURCES.rglob("*.md") if _is_source_page(p))
    if args.since:
        cutoff = datetime.strptime(args.since, "%Y-%m-%d").date()
        pages = [p for p in pages if _page_date(p, p.read_text(encoding="utf-8")) >= cutoff]

    results = []
    for p in pages:
        r = refine_page(p, dry_run=args.dry_run, force=args.force)
        results.append(r)
        status = "refined" if r.get("refined") else r.get("skipped", r.get("error", "?"))
        print(f"[{status}] {p.name}", flush=True)
        if args.limit and len([x for x in results if x.get("refined")]) >= args.limit:
            break

    refined = [r for r in results if r.get("refined")]
    errors = [r for r in results if not r.get("ok")]
    summary = {
        "run": datetime.now(timezone.utc).isoformat(),
        "mode": "all" if args.all else f"since {args.since}",
        "dry_run": args.dry_run,
        "total_scanned": len(pages),
        "refined": len(refined),
        "errors": len(errors),
        "details": results,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "refinement.md").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    LOGS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (LOGS / f"wiki-refinement-{stamp}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"refined": len(refined), "errors": len(errors)}, indent=2))
    sys.exit(0 if not errors else 1)


if __name__ == "__main__":
    main()
