#!/usr/bin/env python3
"""One-time migration: convert wiki source pages to the canonical schema.

What it does for each wiki/sources/*.md (except index.md):
  - reads the content block from either the legacy '## Content' fenced block
    or an already-canonical '## Extracted Text' fenced block;
  - re-emits the page with the validated structure:
        ## Description
        <frontmatter description, or the first paragraph of the content>
        ## Text Language
        <detected language or _Unknown_>
        ## Extracted Text
        ```<content text>```
  - preserves the frontmatter and the ## Notes / ## Related tail;
  - emits a per-file report into logs/wiki-migration-report.jsonl.

This is a one-time script, NOT part of any cron. Run:
    python3 scripts/wiki/migrate_pages_to_extracted_tags.py [--dry-run]

Content-block language heuristics (best-effort; never fails the migration):
  - a JSON 'language' field in the frontmatter is used if present;
  - otherwise, if the content contains a majority of Latin-1 accented
    characters typical of French/Portuguese, 'fr'/'pt' is chosen via a light
    keyword heuristic; otherwise the system default is used.
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
SOURCES = WORKSPACE / "wiki" / "sources"
REPORT = WORKSPACE / "logs" / "wiki-migration-report.jsonl"

# Light language heuristic keyword sets (low-cost, no model call).
_FR_HINTS = {"lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi",
             "dimanche", "vacances", "férié", "le ", "la ", "les ", "été",
             "école", "poésie", "cahier", "recette", "rendez-vous", "quiche",
             "manuscrit", "heure", "semaine", "année"}
_PT_HINTS = {"segunda", "terça", "quarta", "quinta", "sexta", "sábado",
             "domingo", "pizza", "cardápio", "entrega", "unidade", "cidade",
             "menu", "frango", "calabresa", "quatro", "queijos", "rodízio"}


def parse_frontmatter(text):
    """Return (frontmatter_dict, body). Frontmatter is optional."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not m:
        return {}, text
    raw = m.group(1)
    data = {}
    for line in raw.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data, text[m.end():]


def extract_content(text):
    """Return the content text from validated or legacy structure, else None."""
    m = re.search(
        r"^## Extracted Text\s*\n```\s*\n(.*?)\n```",
        text, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    m = re.search(
        r"^## Extracted Text Content\s*\n(.*?)(?=^## (?:Notes|Related)\b|\Z)",
        text, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    m = re.search(r"## Content\s*\n```text\s*\n(.*?)\n```", text, re.DOTALL)
    return m.group(1).strip() if m else None


def detect_language(content, fm):
    lang = (fm.get("language") or "").strip().lower()
    if lang:
        return lang[:2]
    low = content.lower()
    fr_hits = sum(1 for h in _FR_HINTS if h in low)
    pt_hits = sum(1 for h in _PT_HINTS if h in low)
    if pt_hits > fr_hits:
        return "pt"
    if fr_hits:
        return "fr"
    return None


def derive_description(content):
    """Best-effort short description from the content's first heading/paragraph."""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if not lines:
        return "_No description._"
    # Prefer the first heading; else the first non-short paragraph.
    for ln in lines:
        if ln.startswith("#"):
            return ln.lstrip("#").strip() or "_No description._"
    for ln in lines:
        if len(ln) > 25:
            return ln
    return lines[0]


def _build_tags_block(title, description, language, content):
    """Return the canonical Description / Text Language / Extracted Text block."""
    return (
        f"## Description\n{description}\n\n"
        f"## Text Language\n{language or '_Unknown_'}\n\n"
        f"## Extracted Text\n```\n{content}\n```"
    )


def migrate(page_path, dry_run):
    text = page_path.read_text(encoding="utf-8")
    fm, _ = parse_frontmatter(text)

    title = (fm.get("title") or "").strip()
    if not title:
        m = re.search(r"^# (.+)$", text, re.MULTILINE)
        title = m.group(1).strip() if m else page_path.stem
    title = title or page_path.stem

    content = extract_content(text)
    if content is None:
        return {"file": page_path.name, "status": "no_content", "changed": False}

    description = derive_description(content)
    language = detect_language(content, fm)
    new_block = _build_tags_block(title, description, language, content)

    # Replace the legacy '## Content' fenced block (or an existing validated
    # tags block) IN PLACE, so the page order stays
    #   # title -> ## Source -> ## Extracted Text... -> ## Notes -> ## Related
    # matching what extract_media.py emits for new pages.
    legacy = re.search(
        r"## Content\s*\n```text\s*\n.*?\n```", text, flags=re.DOTALL)
    if legacy:
        cleaned = text[:legacy.start()].rstrip() + "\n\n" + new_block + text[legacy.end():]
    else:
        existing = re.search(
            r"## Extracted Text (?:Description|Language|Title|Content)\s*\n.*?(?=^## |\Z)",
            text, flags=re.DOTALL | re.MULTILINE)
        if existing:
            cleaned = text[:existing.start()].rstrip() + "\n\n" + new_block + text[existing.end():]
        else:
            # No recognizable block: append at the end.
            cleaned = text.rstrip() + "\n\n" + new_block + "\n"

    if dry_run:
        return {"file": page_path.name, "status": "ok", "changed": True,
                "dry_run": True, "language": language}

    page_path.write_text(cleaned, encoding="utf-8")
    return {"file": page_path.name, "status": "ok", "changed": True,
            "language": language}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would change without writing.")
    args = parser.parse_args()

    if not SOURCES.is_dir():
        print(json.dumps({"ok": False, "error": f"No sources dir: {SOURCES}"}))
        sys.exit(1)

    results = []
    for page in sorted(SOURCES.glob("*.md")):
        if page.name == "index.md":
            continue
        results.append(migrate(page, args.dry_run))

    ok = [r for r in results if r.get("status") == "ok"]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    report_entry = {
        "ran_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dry_run": args.dry_run,
        "total": len(results),
        "migrated": len(ok),
        "results": results,
    }
    with REPORT.open("a", encoding="utf-8") as f:
        f.write(json.dumps(report_entry, ensure_ascii=False) + "\n")

    print(json.dumps(report_entry, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
