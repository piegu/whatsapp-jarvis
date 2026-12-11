#!/usr/bin/env python3
"""Backfill zero-token claims on all existing wiki pages.

Applies generate_claims.process_page to every concrete wiki page (entities,
concepts, syntheses, sources, personal recursively) that has a frontmatter.
Skips index/report pages and pages without frontmatter. Idempotent: never
overwrites human claims.

Usage:
    python3 backfill-claims.py [--dry-run] [--json]
"""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WIKI_DIR = HERE.parent.parent / "wiki"
sys.path.insert(0, str(HERE))
from generate_claims import process_page

# Subdirectories that hold concrete pages (not indexes/reports).
CONCRETE_DIRS = ["entities", "concepts", "syntheses", "sources", "personal"]


def iter_pages():
    for sub in CONCRETE_DIRS:
        d = WIKI_DIR / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.md")):
            if p.name == "index.md":
                continue
            yield p


def main():
    ap = argparse.ArgumentParser(description="Backfill wiki claims")
    ap.add_argument("--dry-run", action="store_true", help="Do not write")
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    args = ap.parse_args()

    results = []
    for page in iter_pages():
        text = page.read_text(encoding="utf-8")
        if not text.startswith("---"):
            continue
        if args.dry_run:
            results.append({"pagePath": str(page), "dryRun": True})
            continue
        res = process_page(page)
        results.append(res)

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        added = sum(r.get("added", 0) for r in results)
        ok = sum(1 for r in results if r.get("ok"))
        print(f"processed={len(results)} ok={ok} claims_added={added}")


if __name__ == "__main__":
    main()
