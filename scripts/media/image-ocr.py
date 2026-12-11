#!/usr/bin/env python3
"""OCR text from an image, fully local, zero cost.

Preferred engine is Docling + RapidOCR (PP-OCRv6, ONNX Runtime CPU). When
RapidOCR is not usable or yields almost no useful text on an image, this
script falls back to the system Tesseract OCR binary. No model API, no
network call.

For scanned PDFs, use pdf-ocr.py (PDF-specific Docling configuration).

Usage:
    python3 image-ocr.py <image_path>

Output:
    Prints the extracted text to stdout. On error, prints "ERROR: <message>"
    and exits non-zero.
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path


def _needs_rotation(img_path: str) -> str:
    """Return a normalized snapshot path if the image needs explicit rotation.

    Reads EXIF orientation and, if present, transposes/rotates the image so
    the OCR pipeline sees the upright file. When no EXIF orientation is set,
    probes the physical orientation with Tesseract (`--psm 0`) and rotates
    the image when the detected angle is not 0/180. Falls back to ImageMagick's
    -auto-orient when Pillow is not available. Returns the original path when
    no rotation is needed.
    """
    try:
        from PIL import Image, ImageOps
        src = Image.open(img_path)
        exif = src.getexif()
        orient = exif.get(0x0112) if exif else None
        if orient is not None and orient > 1:
            img = ImageOps.exif_transpose(src)
            fd, tmp = tempfile.mkstemp(suffix=Path(img_path).suffix or ".jpg")
            os.close(fd)
            img.save(tmp)
            return tmp
    except Exception:
        pass

    # Physical orientation probe (no EXIF): Tesseract --psm 0 returns the
    # detected page angle. Rotate when the angle is not 0/180.
    try:
        import shutil
        import subprocess
        exe = shutil.which("tesseract")
        if exe:
            out = subprocess.run(
                [exe, img_path, "stdout", "--psm", "0"],
                capture_output=True, text=True, timeout=60,
            )
            m = None
            for line in (out.stdout or "").splitlines():
                if "Orientation in degrees:" in line:
                    m = line.split(":", 1)[1].strip()
                    break
            if m and m not in ("0", "180"):
                from PIL import Image
                img = Image.open(img_path)
                angle = float(m)
                img = img.rotate(-angle, expand=True)
                fd, tmp = tempfile.mkstemp(suffix=Path(img_path).suffix or ".jpg")
                os.close(fd)
                img.save(tmp)
                return tmp
    except Exception:
        pass

    try:
        import shutil
        exe = shutil.which("convert") or shutil.which("magick")
        if not exe:
            return img_path
        fd, tmp = tempfile.mkstemp(suffix=Path(img_path).suffix or ".jpg")
        os.close(fd)
        cmd = [exe, img_path, "-auto-orient", tmp]
        if exe.endswith("magick"):
            cmd = [exe, "convert", img_path, "-auto-orient", tmp]
        import subprocess
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        return tmp
    except Exception:
        return img_path


def _tesseract_ocr(image_path: str) -> str:
    """Best-effort Tesseract OCR on an already-upright image.

    Returns the extracted text on success, or an empty string when Tesseract
    is not usable (binary missing or command failed).
    """
    import shutil
    import subprocess

    exe = shutil.which("tesseract")
    if not exe:
        return ""
    for lang in (os.environ.get("OCR_TESSERACT_LANG", "eng"), "por", "spa", "fra"):
        try:
            out = subprocess.run(
                [exe, image_path, "stdout", "-l", lang],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
        except Exception:
            continue
        text = (out.stdout or "").strip()
        if text:
            return text
    return ""


def _rapidocr_options():
    """Build Docling RapidOcrOptions for images (FULL_PAGE, scale 3.0)."""
    from docling.datamodel.pipeline_options import (
        OcrMode,
        RapidOcrOptions,
    )
    return RapidOcrOptions(
        lang=["pt"],
        mode=OcrMode.FULL_PAGE,
        scale=3.0,
        backend="onnxruntime",
    )


def ocr(path: str) -> str:
    try:
        from docling.document_converter import DocumentConverter, ImageFormatOption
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
        format_options={InputFormat.IMAGE: ImageFormatOption(pipeline_options=pipeline_options)}
    )
    work = _needs_rotation(path)
    clean = work != path
    try:
        try:
            result = converter.convert(work)
            text = result.document.export_to_markdown().strip()
        except Exception as e:
            text = f"ERROR: OCR failed for {path}: {e}"
        if not text.startswith("ERROR:"):
            # RapidOCR on some card photos returns only layout noise while
            # Tesseract reads the real text; keep the best result we have.
            alnum = sum(1 for c in text if c.isalnum())
            words = [w for w in text.split() if any(c.isalnum() for c in w)]
            longish = [w for w in words if len(w) >= 3]
            if alnum >= 40 and len(longish) >= 4:
                return text
        return _tesseract_ocr(work) or text
    finally:
        if clean:
            try:
                os.unlink(work)
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description="OCR text from an image (Docling + RapidOCR, local)")
    parser.add_argument("path", help="Path to the image file")
    args = parser.parse_args()

    path = Path(args.path)
    if not path.exists():
        print(f"ERROR: file not found: {path}")
        sys.exit(1)

    text = ocr(str(path))
    print(text)
    if text.startswith("ERROR:"):
        sys.exit(1)


if __name__ == "__main__":
    main()
