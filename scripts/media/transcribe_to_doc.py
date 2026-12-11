#!/usr/bin/env python3
"""Audio -> transcription -> document pipeline (docx/pdf/txt/md).

Usage:
    python3 transcribe_to_doc.py <audio_path> [--format docx|pdf|txt|md] [--out <output>]
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def run(cmd):
    subprocess.run(cmd, check=True)


def main():
    parser = argparse.ArgumentParser(description="Audio -> transcription -> document")
    parser.add_argument("audio", help="Audio file")
    parser.add_argument("--format", default="docx", help="Output format (docx/pdf/txt/md)")
    parser.add_argument("--out", help="Output path")
    args = parser.parse_args()

    audio_path = Path(args.audio)
    if not audio_path.exists():
        print(f"Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as tmp:
        tmp_md = Path(tmp.name)

    try:
        # 1. Transcription
        run([sys.executable, "transcribe.py", str(audio_path), "--out", str(tmp_md), "--allow"])
        # 2. Document generation
        fmt = args.format or "docx"
        out_path = args.out or f"{audio_path.stem}.{fmt}"
        run([sys.executable, "text_to_doc.py", "--file", str(tmp_md), "--format", fmt, "--out", out_path])
        print(out_path)
    finally:
        tmp_md.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
