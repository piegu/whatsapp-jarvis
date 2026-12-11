#!/usr/bin/env python3
"""OCR text from a scanned PDF, fully local (Docling + RapidOCR), zero cost.

Dedicated to scanned PDFs. Kept separate from image-ocr.py so that PDF-specific
Docling configuration (multi-page, tables, resolution) can evolve independently.
RapidOCR PP-OCRv6 is a unified multilingual model: one config covers
fr/pt/es/en without knowing the language in advance.

Usage:
    python3 pdf-ocr.py <scanned_pdf_path>

Output:
    Prints the extracted text to stdout. On error, prints "ERROR: <message>"
    and exits non-zero.
"""

import argparse
import sys
from pathlib import Path


def _rapidocr_options():
    """Build Docling RapidOcrOptions for PDFs (DEFAULT mode, scale 3.0)."""
    from docling.datamodel.pipeline_options import (
        OcrMode,
        RapidOcrOptions,
    )
    return RapidOcrOptions(
        lang=["pt"],
        mode=OcrMode.DEFAULT,
        scale=3.0,
        backend="onnxruntime",
    )


def ocr_pdf(path: str) -> str:
    try:
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            TableFormerMode,
            TableStructureOptions,
        )
    except Exception as e:
        return f"ERROR: Docling is not available: {e}"

    pipeline_options = PdfPipelineOptions()
    pipeline_options.do_ocr = True
    pipeline_options.ocr_options = _rapidocr_options()
    pipeline_options.do_table_structure = True
    pipeline_options.table_structure_options = TableStructureOptions(
        mode=TableFormerMode.ACCURATE,
        do_cell_matching=False,
    )
    pipeline_options.images_scale = 2.0

    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)}
    )
    try:
        result = converter.convert(path)
    except Exception as e:
        return f"ERROR: OCR failed for {path}: {e}"
    return result.document.export_to_markdown().strip()


def main():
    parser = argparse.ArgumentParser(description="OCR text from a scanned PDF (Docling + RapidOCR, local)")
    parser.add_argument("path", help="Path to the scanned PDF file")
    args = parser.parse_args()

    path = Path(args.path)
    if not path.exists():
        print(f"ERROR: file not found: {path}")
        sys.exit(1)

    text = ocr_pdf(str(path))
    print(text)
    if text.startswith("ERROR:"):
        sys.exit(1)


if __name__ == "__main__":
    main()
