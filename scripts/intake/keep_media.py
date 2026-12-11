#!/usr/bin/env python3
"""Keep/archive a media file into the wiki on explicit user request.

Single entry point for the "save/archive/keep/memorize this media" flow.
Jarvis launches this tool when the user explicitly asks to keep a received
file — audio (light or heavy), video, or a heavy doc/image/PDF. It mirrors the
existing image/PDF/document flow as closely as possible:

  STAGE SCAN     inbound_scan.py (AV + type + light/heavy) — or --scan-result
  STAGE EXTRACT  extract_media.py --explicit (bypasses the heavy guard)
  STAGE ARCHIVE  archive-wiki.py --explicit-keep (archive + wiki ingestion)

Jarvis only launches this tool; it never composes or writes wiki content
itself. The script decides nothing semantically: the user already expressed
the keep intention (Jarvis confirms when in doubt).

Usage:
    python3 keep_media.py <file_path> [--scan-result <inbound_scan.json>]
    python3 keep_media.py --ref <inbound_file_id>   # resolve an inbound file from the ingest record

The file_path form is used by the wiki outbound/trusted flows. The --ref form
is the ONLY way the root Jarvis agent references an inbound media file: the
inbound media filesystem path is never shown to Jarvis. --ref resolves a file
id (basename of logs/inbound-extracts/<id>.json, or of logs/inbound-scans/<id>.json)
to the original media path recorded there.

Output (JSON):
    {
      "ok": true, "path": "...", "category": "...", "weight": "...",
      "archived": true|false, "duplicate": true|false,
      "wiki": {"ingested": true|false, "pageId": "...", "pagePath": "...", "error": null},
      "archived_path": "...", "metadata": {...}
    }
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCAN_SCRIPT = HERE / "inbound_scan.py"
EXTRACT_SCRIPT = HERE / "extract_media.py"
ARCHIVE_SCRIPT = HERE / "archive-wiki.py"


def run_script(script, *args, timeout=600):
    """Run a local python script and return its stdout."""
    if not script.exists():
        return None
    cmd = [sys.executable, str(script)] + list(args)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=timeout)
        return result.stdout
    except Exception as e:
        return f"ERROR: {e}"


def load_json(text, label):
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"error": f"{label}: invalid JSON output"}


def resolve_ref(ref_id):
    """Resolve an inbound file id to its media source path.

    Order:
      1. logs/inbound-extracts/<id>.json (extract record, has .path)
      2. logs/inbound-scans/<id>.json (scan record, has .path)
      3. surviving staged copy under media/inbound/openclaw-staged-*/input-<uuid>.*

    A record whose original path was deleted after intake still resolves if a
    staged copy survived. Returns the media path string or None.
    """
    workspace = Path(__file__).resolve().parents[2]  # <workspace>
    records = [
        workspace / "logs" / "inbound-extracts" / f"{ref_id}.json",
        workspace / "logs" / "inbound-scans" / f"{ref_id}.json",
    ]
    for cand in records:
        if not cand.exists():
            continue
        try:
            rec = json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            continue
        path = rec.get("path") or ""
        if path:
            p = Path(path)
            if p.exists():
                return str(p)
            # Original gone — try a staged copy carrying the same source uuid.
            # Staged files are named input-<uuid>.<ext>.
            src_name = p.name
            if src_name.lower().startswith("input-"):
                uuid_part = src_name[len("input-"):]
            else:
                uuid_part = src_name
            for staged in (workspace / "media" / "inbound").glob(
                    "openclaw-staged-*/input-" + uuid_part):
                if staged.exists():
                    return str(staged)
    # No record at all: fall back to a staged copy keyed by the filename uuid.
    for staged in (workspace / "media" / "inbound").glob("openclaw-staged-*/input-" + ref_id + ".*"):
        if staged.exists():
            return str(staged)
    return None


def main():
    parser = argparse.ArgumentParser(
        description="Keep/archive a media file into the wiki on explicit user request")
    parser.add_argument("path", nargs="?", default="",
                        help="Path to the media file (trusted/outbound flows)")
    parser.add_argument("--ref", default="",
                        help="Inbound file id to resolve to its media path (root agent keep flow)")
    parser.add_argument("--scan-result", default="",
                        help="Path to an existing inbound_scan.py result JSON (optional)")
    args = parser.parse_args()

    resolved = ""
    if args.ref:
        resolved = resolve_ref(args.ref)
        if not resolved:
            print(json.dumps({"ok": False, "error": f"No inbound file found for ref '{args.ref}'"},
                             ensure_ascii=False))
            sys.exit(1)
    path = Path(args.path or resolved)
    if not path.exists():
        print(json.dumps({"ok": False, "error": f"File not found: {path}"},
                         ensure_ascii=False))
        sys.exit(1)

    tmp_files = []

    def _tmp(suffix):
        fd, name = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        tmp_files.append(name)
        return name

    try:
        # STAGE SCAN: reuse an existing scan result when available, else run
        # the full inbound scan (AV + type + light/heavy) on the original file.
        scan = None
        if args.scan_result:
            try:
                scan = json.loads(Path(args.scan_result).read_text(encoding="utf-8"))
            except Exception as e:
                print(json.dumps({"ok": False, "error": f"Invalid --scan-result: {e}"},
                                 ensure_ascii=False))
                sys.exit(1)
        else:
            scan_out = run_script(SCAN_SCRIPT, str(path))
            scan = load_json(scan_out, "inbound_scan.py")
        if not scan:
            print(json.dumps({"ok": False, "error": "scan failed (no result)"},
                             ensure_ascii=False))
            sys.exit(1)
        if scan.get("rejected"):
            print(json.dumps({"ok": False, "error": scan.get("user_note") or
                              "file rejected by security scan"},
                             ensure_ascii=False))
            sys.exit(1)

        scan_tmp = _tmp(".scan.json")
        Path(scan_tmp).write_text(json.dumps(scan, ensure_ascii=False), encoding="utf-8")

        # STAGE EXTRACT: --explicit bypasses the heavy guard so a heavy file
        # (long audio, large doc/image, video) is extracted for wiki storage.
        extract_out = run_script(EXTRACT_SCRIPT, str(path),
                                 "--scan-result", scan_tmp, "--explicit")
        extract = load_json(extract_out, "extract_media.py")
        if not extract or extract.get("error"):
            print(json.dumps({"ok": False, "error": (extract or {}).get("error") or
                              "extraction failed (no result)"}, ensure_ascii=False))
            sys.exit(1)

        extract_tmp = _tmp(".extract.json")
        Path(extract_tmp).write_text(json.dumps(extract, ensure_ascii=False),
                                     encoding="utf-8")

        # STAGE ARCHIVE: --explicit-keep lifts the audio/video exclusion and
        # allows heavy-file extraction+ingestion.
        archive_out = run_script(ARCHIVE_SCRIPT, str(path),
                                 "--extract-result", extract_tmp, "--explicit-keep")
        archive = load_json(archive_out, "archive-wiki.py")
        if not archive or archive.get("error"):
            print(json.dumps({"ok": False, "error": (archive or {}).get("error") or
                              "archive failed (no result)"}, ensure_ascii=False))
            sys.exit(1)

        wiki = archive.get("wiki", {}) or {}
        print(json.dumps({
            "ok": bool(wiki.get("ingested")),
            "path": str(path.resolve()),
            "category": archive.get("category"),
            "weight": archive.get("weight"),
            "archived": archive.get("archived", False),
            "duplicate": archive.get("duplicate", False),
            "archived_path": archive.get("archived_path"),
            "wiki": wiki,
            "metadata": archive.get("metadata", {}),
            "sensitive": archive.get("sensitive", False),
            "sensitive_reason": archive.get("sensitive_reason", ""),
        }, ensure_ascii=False, indent=2))
    finally:
        for name in tmp_files:
            try:
                os.unlink(name)
            except OSError:
                pass


if __name__ == "__main__":
    main()
