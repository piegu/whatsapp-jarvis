#!/usr/bin/env python3
"""Extract the audio from a video file.

Usage:
    python3 extract_audio.py <video_path> [--out <output.ogg>]

Output:
    - Audio file (OGG/opus by default) extracted from the video.
    - The extracted audio can then be transcribed via transcribe.py.
"""

import sys
import argparse
import subprocess
from pathlib import Path


def extract(video_path, out_path):
    video_path = Path(video_path)
    if not video_path.exists():
        print(f"File not found: {video_path}", file=sys.stderr)
        sys.exit(1)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(video_path), "-vn", "-acodec", "libopus", str(out_path)],
        check=True,
        capture_output=True,
    )
    return str(out_path)


def main():
    parser = argparse.ArgumentParser(description="Extract the audio from a video")
    parser.add_argument("path", help="Path to the video")
    parser.add_argument("--out", help="Output audio file (default: <video>.ogg)")
    args = parser.parse_args()

    video_path = Path(args.path)
    out_path = args.out or f"{video_path.stem}.ogg"
    result = extract(args.path, out_path)
    print(f"Audio extracted: {result}")


if __name__ == "__main__":
    main()
