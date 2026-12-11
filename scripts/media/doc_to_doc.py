#!/usr/bin/env python3
"""Convert a document from one format to another.

Usage:
    python3 doc_to_doc.py <source_file> --to <target_format> [--out <output>]

Target formats: docx, pdf, xlsx, pptx, md, txt, html, epub, odt, latex

Strategy:
    - Text formats (md, docx, html, epub, odt, latex, txt, pdf) -> pandoc.
    - Office formats (xlsx, pptx, docx, pdf) -> LibreOffice headless.
"""

import sys
import argparse
import subprocess
from pathlib import Path

PANDOC_FORMATS = {"md", "docx", "html", "epub", "odt", "latex", "txt", "pdf"}
LO_FORMATS = {"docx", "pdf", "xlsx", "pptx", "odt", "ods", "odp", "txt", "html"}


def _convert_pandoc(src, to, out):
    fmt_map = {"md": "markdown", "latex": "latex", "txt": "plain"}
    to_fmt = fmt_map.get(to, to)
    cmd = ["pandoc", str(src), "-o", str(out)]
    if to == "pdf":
        cmd += ["--pdf-engine=weasyprint"]
    subprocess.run(cmd, check=True, capture_output=True)


def _convert_lo(src, to, out):
    out_dir = out.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["libreoffice", "--headless", "--convert-to", to, "--outdir", str(out_dir), str(src)],
        check=True, capture_output=True,
    )
    # LibreOffice writes <stem>.<to> into out_dir
    generated = out_dir / f"{src.stem}.{to}"
    if generated != out and generated.exists():
        generated.rename(out)


def convert(src, to, out):
    src = Path(src)
    if not src.exists():
        print(f"File not found: {src}", file=sys.stderr)
        sys.exit(1)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if to in PANDOC_FORMATS:
        _convert_pandoc(src, to, out)
    elif to in LO_FORMATS:
        _convert_lo(src, to, out)
    else:
        print(f"Unsupported target format: {to}", file=sys.stderr)
        sys.exit(1)
    return str(out)


def main():
    parser = argparse.ArgumentParser(description="Convert a document to another format")
    parser.add_argument("path", help="Source file")
    parser.add_argument("--to", required=True, help="Target format")
    parser.add_argument("--out", help="Output path (default: <source>.<to>)")
    args = parser.parse_args()

    src = Path(args.path)
    out = args.out or f"{src.stem}.{args.to}"
    result = convert(args.path, args.to, out)
    print(f"Document converted: {result}")


if __name__ == "__main__":
    main()
