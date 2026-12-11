#!/usr/bin/env python3
"""Intake receive: detect language + collect media paths (NO scan, NO decision).

Step 1 (RECEIVE) of the intake pipeline. Runs on message_received. It:

  - detects the language of the message TEXT (if any) via detect_language.py,
    and records it in logs/language-state.json (shared state with the
    intake-orchestrator plugin and the guardrail).
  - collects the local paths of the message's media attachments.

This script NEVER scans (that is inbound_scan.py), NEVER extracts (that is
extract_media.py), NEVER decides danger (that is guardrail_inbound.py), and
NEVER archives (that is archive-wiki.py).

Usage:
    python3 receive-message.py --text <message text> [--media <path> ...] [--out <result.json>]

Output (JSON, printed to stdout and/or written to --out):
    {
      "language": "..." | null, "reliable": bool,
      "media_paths": ["..."], "detected": bool
    }
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
LANGUAGE_STATE_FILE = WORKSPACE / "logs" / "language-state.json"
DETECTOR = HERE / "detect_language.py"
DETECTION_TIMEOUT_MS = 8000


def run_script(script, *args, timeout=30):
    if not script.exists():
        return None
    cmd = [sys.executable, str(script)] + list(args)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.stdout
    except Exception:
        return None


def detectable_text(text):
    text = (text or "").strip()
    if len(text) < 4:
        return ""
    if text.startswith("http://") or text.startswith("https://"):
        return ""
    if text.startswith("/") and " " not in text:
        return ""
    if any(text.lower().endswith(ext) for ext in
           (".ogg", ".opus", ".oga", ".mp3", ".m4a", ".wav", ".jpg",
            ".jpeg", ".png", ".pdf", ".webp")):
        return ""
    return text


def detect_language(text):
    """Detect the language of a text via detect_language.py."""
    out = run_script(DETECTOR, text, timeout=DETECTION_TIMEOUT_MS / 1000)
    if not out:
        return None, False
    try:
        r = json.loads(out)
        if r.get("language") and r.get("reliable"):
            return r["language"], True
    except Exception:
        pass
    return None, False


def record_detected_language(lang, source):
    """Store the detected language of the last inbound message."""
    try:
        state = {}
        try:
            state = json.loads(LANGUAGE_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
        state["detected"] = {
            "language": lang,
            "probability": None,
            "reliable": True,
            "source": source,
            "at": int(time.time() * 1000),
        }
        LANGUAGE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LANGUAGE_STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="Intake receive: detect language + collect media paths")
    parser.add_argument("--text", default="", help="Message text")
    parser.add_argument("--media", action="append", default=[], help="Media path (repeatable)")
    parser.add_argument("--out", default="", help="Write the result JSON to this file (in addition to stdout)")
    args = parser.parse_args()

    text = detectable_text(args.text)
    language, reliable = None, False
    if text:
        language, reliable = detect_language(text)
        if language:
            record_detected_language(language, "inbound_text")

    media_paths = []
    seen = set()
    for p in args.media:
        if p and p not in seen:
            seen.add(p)
            media_paths.append(p)

    result = {
        "language": language,
        "reliable": reliable,
        "media_paths": media_paths,
        "detected": bool(language),
    }
    if args.out:
        try:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            result["out_error"] = str(e)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
