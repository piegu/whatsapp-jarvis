#!/usr/bin/env python3
"""Reconcile wiki media file names with their source pages (rule 1:1).

Every source page created by the memory-wiki plugin (wiki ingest --title)
gets a plugin-native slug name. Files stored in wiki/media/{inbound,outbound}/<kind>/
must carry the SAME basename (same stem, same extension) as their source
page, so a 1:1 mapping is guaranteed.

This script:
  1. Lists every media file under wiki/media/.
  2. For each media, finds the source page in wiki/sources/ whose stem
     matches (with or without accent/punctuation normalization).
  3. If the media basename differs from the source page basename, renames
     the media file to the source page name and updates every reference to
     the old name across the wiki (sources, concepts, syntheses, entities,
     index pages).

Zero LLM cost, pure filesystem + regex. Runs on a daily cron (05:00
in the user timezone) and is also safe to run at any time; idempotent.

Usage:
    python3 sync_media_names.py [--dry-run] [--log <path>]
"""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
WIKI = WORKSPACE / "wiki"
MEDIAS = WIKI / "media"
SOURCES = WIKI / "sources"
DEFAULT_LOG_FILE = WORKSPACE / "logs" / "sync-media-names.log"
LOG_FILE = DEFAULT_LOG_FILE


def log(msg, path=None):
    line = f"[{datetime.now(timezone.utc).isoformat()}] {msg}"
    print(line, flush=True)
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def normalize(stem):
    """Lowercase + strip accents + non-alphanumeric -> hyphen (match plugin slug)."""
    import unicodedata
    nfkd = unicodedata.normalize("NFKD", stem)
    ascii_s = "".join(c for c in nfkd if not unicodedata.combining(c))
    ascii_s = ascii_s.lower()
    ascii_s = re.sub(r"[^a-z0-9]+", "-", ascii_s)
    return re.sub(r"-{2,}", "-", ascii_s).strip("-")


def source_pages_by_stem():
    pages = {}
    for p in SOURCES.glob("*.md"):
        if p.name == "index.md":
            continue
        pages[p.stem] = p
    return pages


def media_files():
    out = []
    if not MEDIAS.is_dir():
        return out
    for sub in ("inbound", "outbound"):
        base = MEDIAS / sub
        if not base.is_dir():
            continue
        for kind in ("images", "docs", "audios", "videos"):
            d = base / kind
            if d.is_dir():
                for f in sorted(d.iterdir()):
                    if f.is_file():
                        out.append(f)
    return out


def old_name_refs(old_stem, ext):
    """All textual spellings of the old media file that may appear in wiki pages."""
    refs = {
        f"{old_stem}{ext}",
        f"../media/{old_stem}{ext}",
        f"../media/inbound/images/{old_stem}{ext}",
        f"../media/inbound/docs/{old_stem}{ext}",
        f"../media/outbound/images/{old_stem}{ext}",
        f"../media/outbound/docs/{old_stem}{ext}",
        f"_attachments/{old_stem}{ext}",
        f"../_attachments/{old_stem}{ext}",
    }
    return refs


def update_refs(old_stem, ext, new_stem, dry_run):
    """Replace old media file references by new ones in every wiki page."""
    new_file = f"{new_stem}{ext}"
    refs = old_name_refs(old_stem, ext)
    count = 0
    for p in sorted(WIKI.rglob("*.md")):
        if "reports" in p.parts or ".openclaw-wiki" in p.parts or "backups" in p.parts:
            continue
        try:
            c = p.read_text(encoding="utf-8")
        except Exception:
            continue
        o = c
        for ref in sorted(refs, key=len, reverse=True):
            if ref in c:
                # compute the same-level relative replacement when the old ref
                # carried a directory; simpler: replace basename variants that
                # appear after a slash or backtick with the new file name.
                c = re.sub(re.escape(ref), new_file, c)
        if c != o:
            if not dry_run:
                p.write_text(c, encoding="utf-8")
            count += 1
    return count


def reconcile(dry_run=False):
    pages = source_pages_by_stem()
    norm_map = {normalize(stem): stem for stem in pages}
    changes = []
    for media in media_files():
        stem = media.stem
        ext = media.suffix
        norm = normalize(stem)
        target = norm_map.get(norm)
        if not target:
            # no source page matches; leave untouched (report only)
            continue
        if target == stem:
            continue
        new_name = f"{target}{ext}"
        new_path = media.with_name(new_name)
        if new_path.exists():
            continue
        changes.append((media, new_path, target))
        if not dry_run:
            n = update_refs(stem, ext, target, dry_run)
            media.rename(new_path)
            log(f"renamed {media.name} -> {new_name} (refs updated: {n})", LOG_FILE)
        else:
            n = update_refs(stem, ext, target, dry_run)
            log(f"[dry-run] would rename {media.name} -> {new_name} (refs: {n})", LOG_FILE)
    summary = {"checked": len(media_files()), "renamed": len(changes)}
    log(f"summary: {json.dumps(summary)}", LOG_FILE)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Do not rename or edit; report only.")
    parser.add_argument("--log", default=str(DEFAULT_LOG_FILE), help="Log file path")
    args = parser.parse_args()
    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    LOG_FILE = log_path
    summary = reconcile(dry_run=args.dry_run)
    print(json.dumps(summary))
    sys.exit(0)


if __name__ == "__main__":
    main()
