#!/usr/bin/env python3
"""Local CAPTCHA solver for the whatsapp_web sub-agent.

Reads a CAPTCHA image (file path or base64 on stdin) and prints the decoded
text as JSON: {"success": true, "text": "..."} or
{"success": false, "error": "..."}.

Usage:
  scripts/credentials/captcha_solve.py <image-file>
  cat captcha.png | scripts/credentials/captcha_solve.py -

Uses ddddocr (local ONNX model, no external service). Works on classic
image CAPTCHAs (distorted digits/letters). Does NOT work on behavioral
CAPTCHAs (Cloudflare Turnstile, hCaptcha, reCAPTCHA v3) — those must be
reported to the orchestrator with the CAPTCHA type named explicitly.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path


def main() -> None:
    try:
        import ddddocr
    except ImportError as exc:
        print(json.dumps({"success": False, "error": f"ddddocr not installed: {exc}"}))
        return

    if len(sys.argv) < 2:
        print(json.dumps({"success": False, "error": "usage: captcha_solve.py <image-file|->"}))
        return

    arg = sys.argv[1]
    try:
        if arg == "-":
            data = base64.b64decode(sys.stdin.read())
        else:
            data = Path(arg).read_bytes()
    except Exception as exc:
        print(json.dumps({"success": False, "error": f"cannot read image: {exc}"}))
        return

    try:
        ocr = ddddocr.DdddOcr(show_ad=False)
        text = ocr.classification(data)
        print(json.dumps({"success": True, "text": text.strip()}))
    except Exception as exc:
        print(json.dumps({"success": False, "error": f"solver failed: {exc}"}))


if __name__ == "__main__":
    main()
