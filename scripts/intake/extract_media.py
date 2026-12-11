#!/usr/bin/env python3
"""Extract media text: transcription / OCR / document extraction (NO scan, NO decision, NO storage).

Step 3 (EXTRACT) of the intake pipeline. Runs ONLY after inbound_scan.py (step
2) passed. Consumes the scan result via --scan-result and extracts the text of
LIGHT files only:

  - audio (light): transcribe.py -> transcription text + detected language.
  - scanned PDF (light): pdf-ocr.py (Docling + RapidOCR) -> OCR text.
  - document (light): extract_doc.py -> text.
  - image (light): image-ocr.py (RapidOCR local) -> OCR text, then
    detect_language.py + pii_detector.py (0 tokens).

Heavy/video files are NOT extracted here (intention clarification required).

This script NEVER scans (no antivirus, no type detection), NEVER decides danger
(that is guardrail_inbound.py), and NEVER archives (that is archive-wiki.py).

Usage:
    python3 extract_media.py <file_path> --scan-result <inbound_scan.json> [--out <result.json>]

Output (JSON, printed to stdout and/or written to --out):
    {
      "path": "...", "category": "...", "weight": "light|heavy",
      "processed": true|false, "text": "...", "metadata": {...},
      "language": "..." | null
    }
"""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB_DIR = HERE.parent / "lib"
sys.path.insert(0, str(LIB_DIR))
from resolve_user_language import read_user_default, read_default_language
from pii_detector import detect as detect_pii

MEDIA_DIR = HERE.parent / "media"
WORKSPACE = HERE.parent.parent
LANGUAGE_STATE_FILE = WORKSPACE / "logs" / "language-state.json"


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


def _system_languages():
    """Return (user_default, system_default) from language-state / instance.json."""
    state = {}
    try:
        state = json.loads(LANGUAGE_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    user_default = (
        (state.get("user_default_language") or "").strip()
        or read_user_default()
    )
    system_default = (
        (state.get("system_default_language") or "").strip()
        or read_default_language()
    )
    return user_default, system_default


def _document_describe_enabled():
    """Option B flag: use the LLM (document-describe.py) for document
    title/description/filename in the system default language. Default off:
    the mechanical Option A (0 tokens) is used unless explicitly enabled."""
    try:
        data = json.loads((WORKSPACE / "instance.json").read_text(encoding="utf-8"))
        return bool(data.get("document_describe_enabled", False))
    except Exception:
        return False


def _clean_title(raw_title):
    """Clean a mechanical Option A title: strip UUID-like suffixes and
    collapse whitespace. Keeps the title human-readable when the source
    filename carries a hash suffix (e.g. '...-800bda08-5561-...')."""
    title = re.sub(r"\s+", " ", raw_title).strip()
    # Remove a trailing UUID (8-4-4-4-12 hex) and any trailing hash-like
    # fragments left after splitting on hyphens.
    title = re.sub(r"[-_ ]?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                   r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", "", title)
    # Remove trailing hex fragments (UUID groups like '800bda08 5561 43fb
    # 93c7 01a8835e5d01' after whitespace splitting, or hash6 like '9aeac1').
    parts = title.split()
    while parts and re.fullmatch(r"[0-9a-fA-F]{6,}", parts[-1].replace("-", "")):
        parts.pop()
    # Drop a trailing run of space-separated UUID-sized hex groups (4-12 hex
    # chars each, at least 3 in a row) left after whitespace splitting.
    while len(parts) >= 3 and all(
        re.fullmatch(r"[0-9a-fA-F]{4,12}", tok) for tok in parts[-3:]
    ):
        parts = parts[:-3]
    # Also drop a trailing date-time stamp fragment (e.g. 'T152804Z').
    while parts and re.fullmatch(r"T\d{6}Z", parts[-1]):
        parts.pop()
    return " ".join(parts).strip()


def _compose_canonical(desc_text, language, raw_text):
    """Compose the canonical wiki schema: Description / Text Language /
    Extracted Text (fenced)."""
    parts = []
    parts.append("## Description")
    parts.append(desc_text if desc_text else "_No description._")
    parts.append("## Text Language")
    parts.append(language or "_Unknown._")
    parts.append("## Extracted Text")
    parts.append("```\n" + (raw_text if raw_text else "_No text._") + "\n```")
    return "\n\n".join(parts).strip()


def record_detected_language(lang, source):
    """Store the detected language of the last inbound message (voice notes).

    Shared state with the intake-orchestrator plugin (text detection) and the
    guardrail (explicit > detected > USER.md fallback).
    """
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
        pass  # language state must never break the media flow


def detect_default(path):
    """Detect category/weight without a scan result (scan stage disabled).

    Uses detect_media.py for the category and applies the same light/heavy
    thresholds as inbound_scan.py, so extraction still works when the security
    scan stage is turned off.
    """
    out = run_script(MEDIA_DIR / "detect_media.py", str(path))
    category = "unknown"
    scanned = False
    if out:
        try:
            det = json.loads(out)
            category = det.get("category", "unknown")
            scanned = det.get("scanned", False)
        except json.JSONDecodeError:
            pass
    size_mb = 0.0
    try:
        size_mb = path.stat().st_size / (1024 * 1024)
    except Exception:
        pass
    metadata = {"size_mb": round(size_mb, 2)}
    weight = "heavy"
    reason = ""
    if category == "audio":
        # Same threshold as inbound_scan.py: light if duration < 60 s.
        duration_s = None
        try:
            import subprocess as _sp
            out = _sp.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "csv=p=0", str(path)],
                capture_output=True, text=True, timeout=15,
            )
            if out.returncode == 0 and out.stdout.strip():
                duration_s = float(out.stdout.strip())
        except Exception:
            pass
        metadata["duration_seconds"] = round(duration_s, 1) if duration_s else None
        if duration_s is not None and duration_s < 60:
            weight = "light"
            reason = f"audio < 60s"
        else:
            reason = f"audio >= 60s (or duration unknown)"
    elif category == "document" and scanned:
        weight = "light"
        reason = "scanned PDF (light)"
    elif category == "document":
        weight = "light" if size_mb <= 5 else "heavy"
        reason = f"document <= 5 MB" if weight == "light" else f"document > 5 MB"
    elif category == "image":
        weight = "light" if size_mb <= 1 else "heavy"
        reason = f"image <= 1 MB" if weight == "light" else f"image > 1 MB"
    else:
        reason = "unknown media type"
    return {"category": category, "weight": weight, "scanned": scanned,
            "reason": reason, "metadata": metadata}


def extract(path, scan=None, outbound=False, explicit=False):
    """Extract the text of a light file according to its category.

    outbound=True (generated/edited files, trusted): identical extraction, but
    the detected language is NOT recorded in logs/language-state.json — that
    state tracks inbound user messages only.
    explicit=True (user explicitly asked to keep/archive the file): bypasses
    the heavy guard so a heavy file can be extracted for wiki storage.
    """
    path = Path(path)
    category = (scan or {}).get("category", "unknown")
    weight = (scan or {}).get("weight", "heavy")
    scanned = bool((scan or {}).get("scanned", False))
    metadata = dict((scan or {}).get("metadata", {}) or {})
    text = ""
    language = None
    processed = False
    sensitive = False
    sensitive_reason = ""

    # Heavy files (large docs/images, long audio, any video): NOT extracted
    # here for INBOUND files. The scan already classified them; the user must
    # confirm the intention first (Jarvis sees the file placeholder and asks).
    # Outbound (--outbound, trusted generated files) and explicit keep requests
    # (--explicit) bypass this guard and are extracted normally.
    if weight == "heavy" and not outbound and not explicit:
        return {
            "path": str(path.resolve()),
            "category": category,
            "weight": weight,
            "processed": False,
            "heavy": True,
            "reason": (scan or {}).get("reason", "") or "heavy file (intention clarification required)",
            "text": "",
            "title": "",
            "metadata": metadata,
            "language": None,
            "sensitive": False,
            "sensitive_reason": "",
        }

    if category == "audio":
        transcribe_out = run_script(MEDIA_DIR / "transcribe.py", str(path), "--allow")
        if transcribe_out:
            marker = "=== TRANSCRIPTION COMPLETE ==="
            if marker in transcribe_out:
                raw_text = transcribe_out.split(marker, 1)[1].strip()
            else:
                raw_text = transcribe_out.strip()
            m = re.search(r"Detected language:\s*(\S+)", transcribe_out)
            if m:
                language = m.group(1)
                if not outbound:
                    record_detected_language(language, "inbound_audio")
            processed = True
            if explicit:
                # Explicit keep request: compose the canonical wiki schema
                # (same as images/documents) so the page is conformant.
                title = _clean_title(path.stem.replace("_", " ").replace("-", " "))
                desc_text = re.sub(r"\s+", " ", raw_text).strip()[:300]
                text = _compose_canonical(desc_text, language, raw_text)
                metadata["title"] = title
                metadata["description"] = desc_text
                metadata["text"] = raw_text
                metadata["sensitive"] = False
                metadata["sensitive_reason"] = ""
            else:
                # Inbound light audio: plain transcription injected into the
                # Jarvis context (never a wiki page by default).
                text = raw_text
                metadata["text"] = raw_text
                metadata["sensitive"] = False
                metadata["sensitive_reason"] = ""

    elif category == "document" and scanned:
        # Scanned PDF: OCR locally with pdf-ocr.py (Docling + EasyOCR,
        # PDF-specific configuration, zero cost).
        ocr_out = run_script(MEDIA_DIR / "pdf-ocr.py", str(path))
        if ocr_out and not ocr_out.startswith("ERROR:"):
            raw_text = ocr_out.strip()
            text = raw_text
            processed = True
            # Same canonical schema as text documents: language detected
            # locally (0 tokens), title/description in the system default
            # language, extracted text fenced in its original language.
            det = {}
            det_out = run_script(HERE / "detect_language.py", raw_text)
            if det_out:
                try:
                    det = json.loads(det_out)
                except json.JSONDecodeError:
                    det = {}
            language = (det.get("language") or "").strip() or None
            if language:
                if not outbound:
                    record_detected_language(language, "inbound_document")

            # Title/description/filename: Option B (LLM, system default
            # language) when enabled, else mechanical Option A (0 tokens).
            if _document_describe_enabled():
                user_default, system_default = _system_languages()
                describe_out = run_script(
                    MEDIA_DIR / "document-describe.py", str(path),
                    "--user-language", user_default,
                    "--system-language", system_default,
                )
                describe = {}
                if describe_out and not describe_out.startswith("ERROR:"):
                    try:
                        describe = json.loads(describe_out)
                    except json.JSONDecodeError:
                        describe = {}
                title = (describe.get("title_page") or "").strip()
                desc_text = (describe.get("description") or "").strip()
                filename = (describe.get("filename") or "").strip()
                if not language:
                    language = (describe.get("language") or "").strip() or None
            else:
                title = ""
                m = re.search(r"^#\s+(.+)$", raw_text, flags=re.MULTILINE)
                if m:
                    title = m.group(1).strip()
                if not title:
                    title = path.stem.replace("_", " ").replace("-", " ").strip()
                title = _clean_title(title)
                # Never inject raw table/text fragments as the Description:
                # use a short mechanical label instead (the raw text stays in
                # ## Extracted Text).
                desc_text = f"Document: {title}" if title else "Document"
                filename = ""

            text = _compose_canonical(desc_text, language, raw_text)

            metadata["title"] = title
            metadata["filename"] = filename
            metadata["description"] = desc_text
            metadata["text"] = raw_text
            metadata["sensitive"] = False
            metadata["sensitive_reason"] = ""


    elif category == "document":
        extract_out = run_script(MEDIA_DIR / "extract_doc.py", str(path))
        if extract_out:
            raw_text = extract_out.strip()
            text = raw_text
            processed = True
            # Documents follow the same canonical schema as images: the wiki
            # page title/description/filename use the SYSTEM default language
            # (system_default_language), while the extracted text keeps the
            # document's own language (detected locally, 0 LLM tokens).
            det = {}
            det_out = run_script(HERE / "detect_language.py", raw_text)
            if det_out:
                try:
                    det = json.loads(det_out)
                except json.JSONDecodeError:
                    det = {}
            language = (det.get("language") or "").strip() or None
            if language:
                if not outbound:
                    record_detected_language(language, "inbound_document")

            # Title/description/filename: Option B (LLM, system default
            # language) when enabled, else mechanical Option A (0 tokens).
            if _document_describe_enabled():
                user_default, system_default = _system_languages()
                describe_out = run_script(
                    MEDIA_DIR / "document-describe.py", str(path),
                    "--user-language", user_default,
                    "--system-language", system_default,
                )
                describe = {}
                if describe_out and not describe_out.startswith("ERROR:"):
                    try:
                        describe = json.loads(describe_out)
                    except json.JSONDecodeError:
                        describe = {}
                title = (describe.get("title_page") or "").strip()
                desc_text = (describe.get("description") or "").strip()
                filename = (describe.get("filename") or "").strip()
                if not language:
                    language = (describe.get("language") or "").strip() or None
            else:
                title = ""
                m = re.search(r"^#\s+(.+)$", raw_text, flags=re.MULTILINE)
                if m:
                    title = m.group(1).strip()
                if not title:
                    title = path.stem.replace("_", " ").replace("-", " ").strip()
                title = _clean_title(title)
                # Never inject raw table/text fragments as the Description:
                # use a short mechanical label instead (the raw text stays in
                # ## Extracted Text).
                desc_text = f"Document: {title}" if title else "Document"
                filename = ""

            text = _compose_canonical(desc_text, language, raw_text)

            metadata["title"] = title
            metadata["filename"] = filename
            metadata["description"] = desc_text
            metadata["text"] = raw_text
            metadata["sensitive"] = False
            metadata["sensitive_reason"] = ""


    elif category == "image":
        # Local OCR (Docling + RapidOCR, 0 tokens, no LLM vision). The wiki
        # page follows the SYSTEM default language for description/title/
        # filename; the extracted text keeps the image's own language.
        ocr_out = run_script(MEDIA_DIR / "image-ocr.py", str(path))
        if ocr_out and not ocr_out.startswith("ERROR:"):
            raw_text = ocr_out.strip()
            text = raw_text
            processed = True

            # Language detected locally on the extracted text (0 tokens).
            det = {}
            det_out = run_script(HERE / "detect_language.py", raw_text)
            if det_out:
                try:
                    det = json.loads(det_out)
                except json.JSONDecodeError:
                    det = {}
            language = (det.get("language") or "").strip() or None
            if language:
                if not outbound:
                    record_detected_language(language, "inbound_image")

            # Personal/sensitive data detected locally (0 tokens, no LLM).
            pii = detect_pii(raw_text)
            sensitive = bool(pii.get("sensitive", False))
            sensitive_reason = str(pii.get("reason") or "").strip()

            # Title/description/filename: mechanical Option A (0 tokens).
            title = ""
            m = re.search(r"^#\s+(.+)$", raw_text, flags=re.MULTILINE)
            if m:
                title = m.group(1).strip()
            if not title:
                title = path.stem.replace("_", " ").replace("-", " ").strip()
            title = _clean_title(title)
            desc_text = re.sub(r"\s+", " ", raw_text).strip()[:300]

            text = _compose_canonical(desc_text, language, raw_text)

            metadata["title"] = title
            metadata["filename"] = ""
            metadata["description"] = desc_text
            metadata["text"] = raw_text
            metadata["sensitive"] = sensitive
            metadata["sensitive_reason"] = sensitive_reason

    return {
        "path": str(path.resolve()),
        "category": category,
        "weight": weight,
        "processed": processed,
        "text": text,
        "title": metadata.get("title", ""),
        "metadata": metadata,
        "language": language,
        "sensitive": sensitive,
        "sensitive_reason": sensitive_reason,
    }


def main():
    parser = argparse.ArgumentParser(description="Extract media text (transcription / OCR / document extraction)")
    parser.add_argument("path", help="Path to the media file")
    parser.add_argument("--scan-result", default="", help="Path to the inbound_scan.py result JSON")
    parser.add_argument("--outbound", action="store_true",
                        help="Outbound (generated/edited) file: trusted, same extraction, no language-state side effect")
    parser.add_argument("--explicit", action="store_true",
                        help="Explicit keep request: bypass the heavy guard so a heavy file is extracted for wiki storage")
    parser.add_argument("--out", default="", help="Write the result JSON to this file (in addition to stdout)")
    args = parser.parse_args()

    scan = None
    if args.scan_result:
        try:
            scan = json.loads(Path(args.scan_result).read_text(encoding="utf-8"))
        except Exception as e:
            print(json.dumps({"error": f"Invalid --scan-result: {e}"}, ensure_ascii=False))
            sys.exit(1)
        if scan.get("rejected"):
            print(json.dumps({"error": "scan result is rejected; nothing to extract"}, ensure_ascii=False))
            sys.exit(1)
    else:
        # No scan result (scan stage disabled): detect category/weight locally.
        scan = detect_default(Path(args.path))

    result = extract(args.path, scan, outbound=args.outbound, explicit=args.explicit)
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
