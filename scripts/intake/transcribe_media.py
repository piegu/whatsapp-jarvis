#!/usr/bin/env python3
"""Transcribe an inbound audio file on explicit user confirmation.

Single entry point for the "transcribe this long audio" flow. The intake
pipeline classifies audio >= 60s as heavy and does NOT extract it automatically
(no text is injected). When the user confirms they want the long audio
transcribed, Jarvis delegates to whatsapp_multimedia, which runs this script
with --ref <inbound_file_id>.

This script is intentionally narrow:
  - resolves the inbound file id to its real media path (same logic as
    keep_media.py, never exposes the path to Jarvis),
  - re-runs the security scan (fail-closed) on the resolved file,
  - extracts the transcription with extract_media.py --explicit,
  - prints a JSON result with the text and detected language.

It NEVER archives, NEVER writes wiki pages, and NEVER deletes the source file.

Usage:
    python3 transcribe_media.py --ref <inbound_file_id>
    python3 transcribe_media.py --path <trusted_audio_path>   # trusted/outbound only

Output (JSON):
    {
      "ok": true, "path": "...", "category": "audio", "weight": "heavy",
      "processed": true, "text": "...", "language": "...", "metadata": {...}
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

    Same order as keep_media.py:
      1. logs/inbound-extracts/<id>.json (extract record, has .path)
      2. logs/inbound-scans/<id>.json (scan record, has .path)
      3. surviving staged copy under media/inbound/openclaw-staged-*/input-<uuid>.*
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
            src_name = p.name
            if src_name.lower().startswith("input-"):
                uuid_part = src_name[len("input-"):]
            else:
                uuid_part = src_name
            for staged in (workspace / "media" / "inbound").glob(
                    "openclaw-staged-*/input-" + uuid_part):
                if staged.exists():
                    return str(staged)
    for staged in (workspace / "media" / "inbound").glob("openclaw-staged-*/input-" + ref_id + ".*"):
        if staged.exists():
            return str(staged)
    return None


def main():
    parser = argparse.ArgumentParser(
        description="Transcribe an inbound audio file on explicit user confirmation")
    parser.add_argument("--ref", default="",
                        help="Inbound file id to resolve to its media path (root agent transcription flow)")
    parser.add_argument("--path", default="",
                        help="Trusted/outbound audio path (bypasses ref resolution)")
    args = parser.parse_args()

    if not args.ref and not args.path:
        print(json.dumps({"ok": False, "error": "Provide --ref <id> or --path <file>"},
                         ensure_ascii=False))
        sys.exit(1)

    resolved = args.path or ""
    if args.ref:
        resolved = resolve_ref(args.ref)
        if not resolved:
            print(json.dumps({"ok": False, "error": f"No inbound file found for ref '{args.ref}'"},
                             ensure_ascii=False))
            sys.exit(1)

    path = Path(resolved)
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
        # STAGE SCAN: fail-closed AV + type + light/heavy on the resolved file.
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
        if scan.get("category") != "audio":
            print(json.dumps({"ok": False, "error": "ref is not an audio file",
                              "category": scan.get("category")},
                             ensure_ascii=False))
            sys.exit(1)

        scan_tmp = _tmp(".scan.json")
        Path(scan_tmp).write_text(json.dumps(scan, ensure_ascii=False), encoding="utf-8")

        # STAGE EXTRACT: --explicit bypasses the heavy guard so the long audio
        # is transcribed. No archive, no wiki, no deletion.
        extract_out = run_script(EXTRACT_SCRIPT, str(path),
                                 "--scan-result", scan_tmp, "--explicit")
        extract = load_json(extract_out, "extract_media.py")
        if not extract or extract.get("error"):
            print(json.dumps({"ok": False, "error": (extract or {}).get("error") or
                              "extraction failed (no result)"}, ensure_ascii=False))
            sys.exit(1)
        if not extract.get("processed"):
            print(json.dumps({"ok": False, "error": "transcription did not produce text",
                              "extract": extract}, ensure_ascii=False))
            sys.exit(1)

        print(json.dumps({
            "ok": True,
            "path": str(path.resolve()),
            "category": extract.get("category"),
            "weight": extract.get("weight"),
            "processed": True,
            "text": extract.get("text", ""),
            "language": extract.get("language"),
            "metadata": extract.get("metadata", {}),
        }, ensure_ascii=False, indent=2))
    finally:
        for name in tmp_files:
            try:
                os.unlink(name)
            except OSError:
                pass


if __name__ == "__main__":
    main()
