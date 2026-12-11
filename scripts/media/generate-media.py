#!/usr/bin/env python3
"""Media generation/editing executor (Depth 2 worker).

Executes the media creation actions of the catalog: image generation and image
editing. The model is resolved from config/models_registry.json (agents never
handle model ids).

All connection, credentials, provider routing and failover are handled by
OpenClaw (`openclaw infer image generate/edit`). This script contains NO
API-key, endpoint, user-agent or hardcoded model reference — only the
generation intent. No fallback model aliases: a provider problem is handled by
OpenClaw's configured routing, never by a script-side alias switch.

Modes:
  image       text -> image                  (registry: image_gen_default)
  image-edit  image + text -> edited image   (registry: image_edit_default)

HARD RULES (enforced here, cannot be bypassed by the caller):
  - video generation is disabled via `video_enabled` in models_registry.json
    and fails cleanly when false.
  - The caller is responsible for refusing forbidden operations BEFORE calling
    this script (video-to-video, video editing, frame extraction, on-screen
    text extraction). This script only implements the two modes above.

Usage:
    python3 generate-media.py --mode image --prompt "..." [--size 1024x1024]
    python3 generate-media.py --mode image-edit --prompt "..." --input <image>

Output (stdout, JSON):
    {"ok": true, "mode": "...", "model": "...", "path": "...", "bytes": N,
     "error": null}
On failure: {"ok": false, ..., "error": "..."} and exit code 1.
"""

import argparse
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
REGISTRY = WORKSPACE / "config" / "models_registry.json"
DEFAULT_OUTPUT_DIR = WORKSPACE / "outputs"

MODES = ("image", "image-edit", "video")


def fail(msg):
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    sys.exit(1)


def resolve_model(alias):
    try:
        registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
        return (registry.get(alias) or "").strip()
    except Exception:
        return ""


def run_cli(cmd, timeout=600):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return None, f"cannot run openclaw infer: {e}"
    try:
        return json.loads(result.stdout), None
    except json.JSONDecodeError:
        lines = [ln for ln in result.stdout.splitlines() if ln.strip().startswith("{")]
        if lines:
            try:
                return json.loads(lines[-1]), None
            except json.JSONDecodeError:
                pass
        return None, (result.stderr.strip() or result.stdout.strip() or "no JSON output")


def main():
    parser = argparse.ArgumentParser(description="Media generation/editing executor")
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--prompt", required=True, help="Optimal prompt for the generation")
    parser.add_argument("--input", default="", help="Source image (image-edit)")
    parser.add_argument("--size", default="", help="Optional image size hint")
    parser.add_argument("--seconds", type=int, default=None, help="Unused (video disabled)")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    args = parser.parse_args()

    if args.mode == "image-edit" and not args.input:
        fail("--input is required for mode image-edit")
    src = Path(args.input) if args.input else None
    if src is not None and not src.exists():
        fail(f"--input file not found: {src}")

    # Video generation stays disabled (registry flag). Clean failure.
    if args.mode == "video":
        try:
            registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
        except Exception:
            registry = {}
        if not registry.get("video_enabled", False):
            fail("video generation is not available. Report simply to the user and "
                 "suggest an image instead. No retries, no exploration.")

    alias = "image_edit_default" if args.mode == "image-edit" else "image_gen_default"
    model = resolve_model(alias)
    if not model:
        fail(f"no model alias configured for mode '{args.mode}' in {REGISTRY}")

    dest_dir = Path(args.output_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    ext = ".jpg" if args.mode == "image-edit" else ".png"
    dest = dest_dir / f"{time.strftime('%Y-%m-%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}{ext}"

    cmd = ["openclaw", "infer", "image",
           "edit" if args.mode == "image-edit" else "generate",
           "--prompt", args.prompt, "--json"]
    if model:
        cmd += ["--model", model]
    if args.size:
        cmd += ["--size", args.size]
    if args.mode == "image-edit":
        cmd += ["--file", str(src)]
    cmd += ["--output", str(dest)]

    data, err = run_cli(cmd)
    if data is None:
        fail(f"provider call failed: {err}")
    if not data.get("ok"):
        e = data.get("error") or {}
        msg = e.get("message", json.dumps(e)) if isinstance(e, dict) else e
        fail(f"provider call failed: {msg}")
    outputs = data.get("outputs") or []
    if not outputs:
        fail("provider returned no media")
    path = outputs[0].get("path")
    if not path or not Path(path).exists():
        fail("provider returned no usable file path")
    size = Path(path).stat().st_size
    print(json.dumps({
        "ok": True, "mode": args.mode,
        "model": data.get("model") or model,
        "path": str(path), "bytes": size, "error": None}, ensure_ascii=False))


if __name__ == "__main__":
    main()
