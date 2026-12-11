#!/usr/bin/env python3
"""Read a document aloud (document -> audio).

Extracts the document text (Docling) then synthesizes it to audio (Piper).

Usage:
    python3 doc_to_audio.py <document_path> [--lang <fr|en|pt|es|zh|de|ru>] [--out <output.ogg>]

Dependencies: extract_doc.py (Docling) + tts.py (Piper).
"""

import sys
import argparse
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import extract_doc
import tts


def doc_to_audio(doc_path, lang, out_path):
    markdown = extract_doc.extract(doc_path)
    # Rough markdown cleanup for voice reading
    import re
    text = re.sub(r"[#*`>|\[\]()!-]", " ", markdown)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        print("No text extracted from the document", file=sys.stderr)
        sys.exit(1)
    tts.synthesize(text, lang, out_path)
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Read a document aloud")
    parser.add_argument("path", help="Path to the document")
    parser.add_argument("--lang", default="fr", help="Language (default: fr)")
    parser.add_argument("--out", help="Output audio file (default: <document>.ogg)")
    args = parser.parse_args()

    doc_path = Path(args.path)
    out = args.out or f"{doc_path.stem}.ogg"
    result = doc_to_audio(args.path, args.lang, out)
    print(f"Audio generated: {result}")


if __name__ == "__main__":
    main()
