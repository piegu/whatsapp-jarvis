#!/usr/bin/env python3
"""Generate a document (Word, PDF, Excel, PowerPoint, Markdown, text) from text.

Usage:
    python3 text_to_doc.py <text_or_file> --format <docx|pdf|xlsx|pptx|md|txt> [--out <output>]

Input:
    - Text passed as an argument, OR a text/markdown file (--file <path>).

Output:
    - A document in the requested format in the output directory (default: ./).
"""

import sys
import argparse
from pathlib import Path


def _read_input(text, file):
    if file:
        p = Path(file)
        if not p.exists():
            print(f"File not found: {p}", file=sys.stderr)
            sys.exit(1)
        return p.read_text(encoding="utf-8")
    return text


def _to_docx(content, out):
    from docx import Document
    doc = Document()
    for para in content.splitlines():
        line = para.strip()
        if not line:
            continue
        if line.startswith("# "):
            doc.add_heading(line[2:], level=1)
        elif line.startswith("## "):
            doc.add_heading(line[3:], level=2)
        elif line.startswith("### "):
            doc.add_heading(line[4:], level=3)
        else:
            doc.add_paragraph(line)
    doc.save(out)


def _to_pdf(content, out):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from reportlab.lib.utils import simpleSplit
    c = canvas.Canvas(str(out), pagesize=A4)
    width, height = A4
    y = height - 50
    for line in content.splitlines():
        for chunk in simpleSplit(line, c.getAvailableFonts()[0] and "Helvetica", 12, width - 100):
            if y < 50:
                c.showPage()
                y = height - 50
            c.drawString(50, y, chunk)
            y -= 18
    c.save()


def _to_xlsx(content, out):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Content"
    for i, line in enumerate(content.splitlines(), start=1):
        ws.cell(row=i, column=1, value=line)
    wb.save(out)


def _to_pptx(content, out):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Document"
    body = slide.placeholders[1]
    tf = body.text_frame
    first = True
    for line in content.splitlines():
        if not line.strip():
            continue
        if first:
            tf.text = line
            first = False
        else:
            p = tf.add_paragraph()
            p.text = line
    prs.save(out)


def _to_md(content, out):
    Path(out).write_text(content, encoding="utf-8")


def _to_txt(content, out):
    Path(out).write_text(content, encoding="utf-8")


GENERATORS = {
    "docx": _to_docx,
    "pdf": _to_pdf,
    "xlsx": _to_xlsx,
    "pptx": _to_pptx,
    "md": _to_md,
    "txt": _to_txt,
}


def main():
    parser = argparse.ArgumentParser(description="Generate a document from text")
    parser.add_argument("text", nargs="?", help="Text to convert (or use --file)")
    parser.add_argument("--file", help="Source text/markdown file")
    parser.add_argument("--format", required=True, choices=list(GENERATORS.keys()))
    parser.add_argument("--out", help="Output path (default: <format>_output.<ext>)")
    args = parser.parse_args()

    if not args.text and not args.file:
        print("Provide text or --file", file=sys.stderr)
        sys.exit(1)

    content = _read_input(args.text, args.file)
    ext = args.format
    out = args.out or f"document.{ext}"
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    GENERATORS[ext](content, out)
    print(f"Document generated: {out}")


if __name__ == "__main__":
    main()
