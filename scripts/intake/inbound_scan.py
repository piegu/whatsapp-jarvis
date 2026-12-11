#!/usr/bin/env python3
"""Inbound scan: antivirus + real type + size (NO extraction, NO decision, NO storage).

Step 2 (SCAN) of the intake pipeline. Runs on the ORIGINAL file BEFORE any
parser touches it:

  - scan_file.py: ClamAV antivirus + real MIME (magic bytes) + size cap +
    encrypted-archive rejection. Deterministic, fail-CLOSED: a rejected file is
    DELETED and never extracted/stored.
  - detect_media.py: category (image/audio/video/document), mime, scanned-PDF
    flag, and the light/heavy weight (WhatsApp-realistic thresholds).

This script NEVER extracts text (that is extract_media.py, step 3, run only
after this scan passes), NEVER decides danger (that is guardrail_inbound.py,
step 2b), and NEVER archives (that is archive-wiki.py, step 4).

Usage:
    python3 inbound_scan.py <file_path> [--out <result.json>]

Output (JSON, printed to stdout and/or written to --out):
    {
      "path": "...", "category": "...", "mime": "...", "scanned": false,
      "weight": "light|heavy", "reason": "...",
      "metadata": {...},
      "av": {"ok": true, "stage": null, "detail": null},
      "rejected": false
    }
    On rejection: {"rejected": true, "rejection_stage": "...",
                   "rejection_detail": "...", "user_note": "..."}
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MEDIA_DIR = HERE.parent / "media"

# Thresholds (WhatsApp-realistic)
AUDIO_MAX_SECONDS = 60          # light if duration < 1 minute
DOC_MAX_PAGES = 5               # light if pages <= 5
DOC_MAX_MB = 2                  # and size <= 2 MB
IMAGE_MAX_MB = 1                # light if size <= 1 MB


def run_script(script, *args, timeout=300):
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


def get_audio_duration_seconds(path):
    """Get audio duration in seconds using mutagen if available."""
    try:
        from mutagen import File
        audio = File(str(path))
        if audio and audio.info and hasattr(audio.info, "length"):
            return audio.info.length
    except Exception:
        pass
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except Exception:
        pass
    return None


def get_doc_pages(path):
    """Get document page count by format."""
    ext = Path(path).suffix.lower()
    try:
        if ext == ".pdf":
            import fitz  # PyMuPDF
            doc = fitz.open(str(path))
            pages = doc.page_count
            doc.close()
            return pages
        if ext == ".pptx":
            from pptx import Presentation
            return len(Presentation(str(path)).slides)
        if ext == ".docx":
            from docx import Document
            doc = Document(str(path))
            words = sum(len(p.text.split()) for p in doc.paragraphs)
            return max(1, round(words / 500))
        if ext == ".xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(str(path), read_only=True)
            return max(1, len(wb.sheetnames))
    except Exception:
        pass
    return None


def get_size_mb(path):
    return os.path.getsize(str(path)) / (1024 * 1024)


def security_gate(path):
    """Layer -1 (antivirus + real type + size): run scan_file.py on the
    ORIGINAL file BEFORE any parser touches it. Deterministic -> fail-CLOSED.
    Returns the scan_file.py JSON verdict.
    """
    out = run_script(HERE / "scan_file.py", str(path))
    if not out:
        return {"ok": False, "stage": "av", "detail": "scanner unavailable"}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "stage": "av", "detail": "scanner output invalid"}


def reject_result(path, stage, detail, category="", weight="heavy"):
    """Build the rejection JSON. The original temp file is DELETED (the file
    was rejected — it must not linger on the server)."""
    try:
        Path(path).unlink(missing_ok=True)
    except Exception:
        pass
    user_note = ("This file was rejected by security: it seems to contain "
                 "something dangerous. Can you check its origin?"
                 if stage in ("av", "type") else
                 "This file is password-protected and I can't verify its "
                 "content. Could you send it in a standard format?"
                 if stage == "encrypted" else
                 "I can't process this file.")
    return {
        "path": str(path),
        "category": category,
        "weight": weight,
        "rejected": True,
        "rejection_stage": stage,
        "rejection_detail": detail,
        "user_note": user_note,
    }


def scan(path):
    """Run the scan: AV gate + type detection + light/heavy weight.

    Returns the result dict (never raises). No extraction, no semantic
    decision, no storage.
    """
    path = Path(path)
    if not path.exists():
        return {"error": f"File not found: {path}"}

    # 0. SECURITY GATE (Layer -1): antivirus + real type + size cap, on the
    # ORIGINAL file, BEFORE any parser touches it. Fail-CLOSED.
    gate = security_gate(path)
    if not gate.get("ok"):
        return reject_result(path, gate.get("stage", "av"), gate.get("detail"))

    # 1. Detect type via detect_media.py
    detect_out = run_script(MEDIA_DIR / "detect_media.py", str(path))
    category = "unknown"
    mime = ""
    scanned = False
    if detect_out:
        try:
            detect = json.loads(detect_out)
            category = detect.get("category", "unknown")
            mime = detect.get("mime", "")
            scanned = detect.get("scanned", False)
        except json.JSONDecodeError:
            pass

    size_mb = get_size_mb(path)
    weight = "heavy"
    reason = ""
    metadata = {"size_mb": round(size_mb, 2)}

    if category == "audio":
        duration_s = get_audio_duration_seconds(path)
        metadata["duration_seconds"] = round(duration_s, 1) if duration_s else None
        if duration_s is not None and duration_s < AUDIO_MAX_SECONDS:
            weight = "light"
            reason = f"audio < {AUDIO_MAX_SECONDS}s"
        else:
            reason = f"audio >= {AUDIO_MAX_SECONDS}s (or duration unknown)"

    elif category == "document" and scanned:
        pages = get_doc_pages(path)
        metadata["pages"] = pages
        if pages is not None and pages <= DOC_MAX_PAGES:
            weight = "light"
            reason = f"scanned PDF <= {DOC_MAX_PAGES} pages"
        else:
            reason = f"scanned PDF > {DOC_MAX_PAGES} pages (or page count unknown)"

    elif category == "document":
        pages = get_doc_pages(path)
        metadata["pages"] = pages
        if pages is None:
            light = size_mb <= DOC_MAX_MB
            reason = f"document <= {DOC_MAX_MB} MB (page count not applicable)" if light else f"document > {DOC_MAX_MB} MB"
        else:
            light = pages <= DOC_MAX_PAGES and size_mb <= DOC_MAX_MB
            reason = f"document <= {DOC_MAX_PAGES} pages and <= {DOC_MAX_MB} MB" if light else f"document > {DOC_MAX_PAGES} pages or > {DOC_MAX_MB} MB"
        if light:
            weight = "light"

    elif category == "image":
        if size_mb <= IMAGE_MAX_MB:
            weight = "light"
            reason = f"image <= {IMAGE_MAX_MB} MB"
        else:
            reason = f"image > {IMAGE_MAX_MB} MB"

    elif category == "video":
        weight = "heavy"
        reason = "video always heavy (intention clarification required)"

    else:
        weight = "heavy"
        reason = "unknown media type"

    return {
        "path": str(path.resolve()),
        "category": category,
        "mime": mime,
        "scanned": scanned,
        "weight": weight,
        "reason": reason,
        "metadata": metadata,
        "av": {"ok": True, "stage": None, "detail": None},
        "rejected": False,
    }


def main():
    parser = argparse.ArgumentParser(description="Inbound scan (AV + type + size, no extraction, no decision, no storage)")
    parser.add_argument("path", help="Path to the media file")
    parser.add_argument("--out", default="", help="Write the result JSON to this file (in addition to stdout)")
    args = parser.parse_args()

    result = scan(args.path)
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
