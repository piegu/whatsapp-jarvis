#!/usr/bin/env python3
"""Local extraction of text documents via Docling.

Converts a text document (txt, md, Word, Excel, PowerPoint, digital PDF,
ODF, HTML, EPUB, LaTeX, Apple Pages, Box Notes, XBRL...) into structured
Markdown (tables, headings, reading order preserved).

Usage:
    python3 extract_doc.py <document_path> [--out <output_path.md>]

Output:
    - Markdown printed to stdout (or written to --out if provided).
    - The Markdown is meant to feed Jarvis's wiki (OpenClaw plugin `memory-wiki`).

Note:
    - For text documents only. Images, audio and video are NOT handled by
      Docling (see TOOLS.md for the other tools).
    - Scanned PDFs (images) are not handled here — treat them separately.
"""

import sys
import os
import argparse

from docling.document_converter import DocumentConverter


def extract(path: str) -> str:
    if not os.path.exists(path):
        print(f"File not found: {path}", file=sys.stderr)
        sys.exit(1)

    converter = DocumentConverter()
    result = converter.convert(path)
    return result.document.export_to_markdown()


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract text documents via Docling")
    parser.add_argument("path", help="Path to the document to extract")
    parser.add_argument("--out", help="Output Markdown file path (optional)")
    args = parser.parse_args()

    markdown = extract(args.path)

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(markdown)
        print(f"Markdown written to: {args.out}")
    else:
        print(markdown)


if __name__ == "__main__":
    main()
