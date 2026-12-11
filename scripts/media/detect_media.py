#!/usr/bin/env python3
"""Detect the media type of a local file.

Usage:
    python3 detect_media.py <path>

Output (JSON):
    {
      "path": "...",
      "mime": "image/jpeg",
      "category": "image",   // image | audio | video | document | unknown
      "ext": ".jpg",
      "description": "JPEG image",
      "scanned": false       // true if PDF without a text layer (scanned)
    }
"""

import argparse
import json
import mimetypes
import os
from pathlib import Path


CATEGORY_MAP = {
    "image": ("image",),
    "audio": ("audio",),
    "video": ("video",),
    "document": (
        "text", "application/pdf", "application/msword",
        "application/vnd.ms-excel", "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument",
        "application/vnd.oasis.opendocument", "application/epub+zip",
        "application/rtf", "application/x-latex", "application/x-tex",
        "application/xhtml+xml", "application/vnd.apple.pages",
        "application/vnd.box-notes", "application/xbrl",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
}

# Known extensions as fallback when mimetypes returns nothing.
EXT_MAP = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".tiff": "image/tiff", ".tif": "image/tiff",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".flac": "audio/flac", ".m4a": "audio/mp4", ".aac": "audio/aac",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska", ".webm": "video/webm",
    ".txt": "text/plain", ".md": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pdf": "application/pdf",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".html": "text/html", ".htm": "text/html", ".epub": "application/epub+zip",
    ".tex": "application/x-tex", ".pages": "application/vnd.apple.pages",
    ".xbrl": "application/xbrl",
}


def category_for_mime(mime):
    if not mime:
        return "unknown"
    mime_lower = mime.lower()
    for cat, prefixes in CATEGORY_MAP.items():
        if any(mime_lower.startswith(p) for p in prefixes):
            return cat
    return "unknown"


def describe_category(cat):
    return {
        "image": "Image",
        "audio": "Audio",
        "video": "Video",
        "document": "Text document",
        "unknown": "Unknown type",
    }.get(cat, cat)


def is_scanned_pdf(path):
    """True if the PDF has no usable text layer (i.e. it is scanned)."""
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(str(path))
        try:
            total_chars = 0
            for page in doc:
                total_chars += len(page.get_text().strip())
            return total_chars < 20  # almost no text -> scanned
        finally:
            doc.close()
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser(description="Detect the media type of a file")
    parser.add_argument("path", help="Path to the file")
    args = parser.parse_args()

    p = Path(args.path)
    ext = p.suffix.lower()
    mime, _ = mimetypes.guess_type(str(p))
    if not mime and os.path.getsize(str(p)) > 0:
        mime = EXT_MAP.get(ext)

    cat = category_for_mime(mime) if mime else "unknown"
    scanned = False
    if cat == "document" and ext == ".pdf":
        scanned = is_scanned_pdf(str(p))

    result = {
        "path": str(p.resolve()),
        "mime": mime or "application/octet-stream",
        "category": cat,
        "ext": ext,
        "description": describe_category(cat),
        "scanned": scanned,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
