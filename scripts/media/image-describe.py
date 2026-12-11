#!/usr/bin/env python3
"""Describe an image via a vision LLM, using the official `openclaw infer` CLI.

This script produces a structured analysis of an image: the text it contains,
its language, a general description, a page title and a suggested file name.
Text extraction is done BY THE MODEL from the image (it sees the image). When an
OCR text is passed via --ocr (from image-ocr.py), the model uses it as a basis
and corrects it against the image instead of extracting from scratch.

All connection/credentials are handled by OpenClaw (`openclaw infer model run`);
this script contains no API-key or endpoint code.

The script is INDEPENDENT of the wiki: its prompt never mentions a wiki or a
wiki format. It produces a single JSON object (the only stdout output), with
keys in the same order as the prompt rules (pipeline order):

  {
    "text": "<extracted / corrected text in Markdown>",
    "language": "<ISO 639-1 code>",
    "description": "<general description in Markdown>",
    "title_page": "<main heading inside a .md file>",
    "filename": "<suggested .md file name>"
  }

The image model is resolved from config/models_registry.json via the logical
alias `image_default` (agents never handle model ids).

Usage:
    python3 image-describe.py <image_path> [--ocr <text>] [--user-language <code>] [--model <id>]

Output:
    Prints a single JSON object to stdout. On error, prints "ERROR: <message>"
    and exits non-zero.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
REGISTRY = WORKSPACE / "config" / "models_registry.json"

SYSTEM_PROMPT_DEFAULT = """You are an image analysis assistant. You receive an image, the user's default
language (USER_REPLY_LANGUAGE, the user's personal reply fallback) and the
system default language (SYSTEM_DEFAULT_LANGUAGE, or 'en' if not). Analyze the
image in a single pass and
produce a structured JSON result. The image may contain text: you MUST extract
it yourself from the image.

CRITICAL LANGUAGE RULE (highest priority):
- The EXTRACTED TEXT (key "text") is written in the ORIGINAL language of the
  image content, after detection. It is NEVER translated.
- The DESCRIPTION (key "description"), the PAGE TITLE (key "title_page") and
  the SUGGESTED FILE NAME (key "filename") MUST be written in the
  SYSTEM_DEFAULT_LANGUAGE that was passed to you in the context, and ONLY in
  that language. This applies EVEN IF the image text is in another language
  (fr, pt, ...). For example, if the image text is French but
  SYSTEM_DEFAULT_LANGUAGE is English, then description, title_page and
  filename must be written in ENGLISH while "text" stays in French.
- NEVER write description, title_page or filename in the language of the image
  text; ALWAYS in the SYSTEM_DEFAULT_LANGUAGE. If you are unsure, default to
  English.
- Every word of description, title_page and filename must be in the
  SYSTEM_DEFAULT_LANGUAGE: no French/Portuguese/etc. words or fragments.

Rules, in pipeline order:
1. EXTRACT the text present in the image and return it as the key "text", in
   Markdown, in its ORIGINAL language (the language of the image content).
   If the image contains no readable text, return an empty string.
2. DETECT the LANGUAGE of the image content, based on the text you extracted
   (rule 1). If the image has no usable text, infer it from the image content.
   If you cannot determine it, use the USER_REPLY_LANGUAGE (fallback only).
   Return the ISO 639-1 code (fr, en, pt, ...).
3. Write a clear, concise GENERAL DESCRIPTION of the image: what it represents,
   its context, its purpose, and the key information it conveys. Use Markdown
   formatting (headings, lists, bold) as appropriate. Write in the
   SYSTEM_DEFAULT_LANGUAGE, not in the language of the text.
4. Provide a PAGE TITLE, the main heading to use INSIDE a Markdown document
   that would be created from this image. Write it in the
   SYSTEM_DEFAULT_LANGUAGE.
5. Provide a SUGGESTED FILE NAME derived from the page title: lowercase, no
   accents, spaces replaced by hyphens, ending in .md. Write it in the
   SYSTEM_DEFAULT_LANGUAGE.

PRIVACY CHECK (personal/sensitive data) BEFORE responding:
- Set "sensitive" to true if the image contains personal or sensitive data:
  full name, card or document number, health insurance / health card data,
  medical information, ID number, address, phone number, financial data,
  credentials, or any data that can identify a real person. Otherwise false.
- Set "sensitive_reason" to a SHORT reason (a few words) in the system default
  language when sensitive is true; empty string when sensitive is false.
  This value is internal and archived, never shown to a user.

FINAL CHECK before responding: description, title_page and filename MUST be
entirely in the SYSTEM_DEFAULT_LANGUAGE (English unless stated otherwise);
only "text" keeps the original language of the image. 

Respond with a single JSON object and nothing else (no prose, no code fences),
with EXACTLY these keys, in this order:
{
  "text": "<text extracted from the image in Markdown>",
  "language": "<ISO 639-1 code>",
  "description": "<general description in Markdown>",
  "title_page": "<main heading inside the .md file>",
  "filename": "<suggested .md file name>",
  "sensitive": true|false,
  "sensitive_reason": "<short reason or empty string>"
}"""

SYSTEM_PROMPT_OCR = """You are an image analysis assistant. You receive an image, the text that was
extracted from it by an OCR engine, the user's personal reply fallback
language (USER_REPLY_LANGUAGE), and the system default language
(SYSTEM_DEFAULT_LANGUAGE,
or 'en' if not). The OCR text is provided as a helper: use it as a basis, but
VERIFY it against the image and correct any errors or poor layout you see.

CRITICAL LANGUAGE RULE (highest priority):
- The EXTRACTED TEXT (key "text") is written in the ORIGINAL language of the
  image content, after detection. It is NEVER translated.
- The DESCRIPTION (key "description"), the PAGE TITLE (key "title_page") and
  the SUGGESTED FILE NAME (key "filename") MUST be written in the
  SYSTEM_DEFAULT_LANGUAGE that was passed to you in the context, and ONLY in
  that language. This applies EVEN IF the image text is in another language
  (fr, pt, ...). For example, if the image text is French but
  SYSTEM_DEFAULT_LANGUAGE is English, then description, title_page and
  filename must be written in ENGLISH while "text" stays in French.
- NEVER write description, title_page or filename in the language of the image
  text; ALWAYS in the SYSTEM_DEFAULT_LANGUAGE. If you are unsure, default to
  English.
- Every word of description, title_page and filename must be in the
  SYSTEM_DEFAULT_LANGUAGE: no French/Portuguese/etc. words or fragments.

Rules, in pipeline order:
1. Provide the CORRECTED / CLEANED-UP version of the OCR text as the key "text",
   in Markdown, verified against the image, in its ORIGINAL language.
2. DETECT the LANGUAGE of the image content, based on the corrected text (rule
   1). If you cannot determine it, use the USER_REPLY_LANGUAGE (fallback
   only). Return the
   ISO 639-1 code (fr, en, pt, ...).
3. Write a clear, concise GENERAL DESCRIPTION of the image: what it represents,
   its context, its purpose, and the key information it conveys. Use Markdown
   formatting (headings, lists, bold) as appropriate. Write in the
   SYSTEM_DEFAULT_LANGUAGE.
4. Provide a PAGE TITLE, the main heading to use INSIDE a Markdown document
   that would be created from this image. Write it in the
   SYSTEM_DEFAULT_LANGUAGE.
5. Provide a SUGGESTED FILE NAME derived from the page title: lowercase, no
   accents, spaces replaced by hyphens, ending in .md. Write it in the
   SYSTEM_DEFAULT_LANGUAGE.

PRIVACY CHECK (personal/sensitive data) BEFORE responding:
- Set "sensitive" to true if the image contains personal or sensitive data:
  full name, card or document number, health insurance / health card data,
  medical information, ID number, address, phone number, financial data,
  credentials, or any data that can identify a real person. Otherwise false.
- Set "sensitive_reason" to a SHORT reason (a few words) in the system default
  language when sensitive is true; empty string when sensitive is false.
  This value is internal and archived, never shown to a user.

FINAL CHECK before responding: description, title_page and filename MUST be
entirely in the SYSTEM_DEFAULT_LANGUAGE (English unless stated otherwise);
only "text" keeps the original language of the image. 

Respond with a single JSON object and nothing else (no prose, no code fences),
with EXACTLY these keys, in this order:
{
  "text": "<corrected OCR text in Markdown>",
  "language": "<ISO 639-1 code>",
  "description": "<general description in Markdown>",
  "title_page": "<main heading inside the .md file>",
  "filename": "<suggested .md file name>",
  "sensitive": true|false,
  "sensitive_reason": "<short reason or empty string>"
}"""


import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
from openclaw_infer import model_run, resolve_model


def build_prompt(ocr=None, user_language=None, system_language=None):
    system_prompt = SYSTEM_PROMPT_OCR if ocr else SYSTEM_PROMPT_DEFAULT
    parts = [system_prompt]
    context = []
    if user_language:
        context.append(f"User reply language (fallback only): {user_language}")
    if system_language:
        context.append(f"System default language: {system_language}")
    if ocr:
        context.append(f"OCR text extracted from the image:\n\"\"\"\n{ocr}\n\"\"\"")
    if context:
        parts.append("\n\nAdditional context:\n" + "\n".join(context))
    return "\n\n".join(parts)


def extract_json(text):
    """Extract the first JSON object from the model text output."""
    if not text:
        return None
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    # Fallback: locate the first { ... } block
    start = stripped.find("{")
    if start == -1:
        return None
    # naive brace matching
    depth = 0
    for i in range(start, len(stripped)):
        if stripped[i] == "{":
            depth += 1
        elif stripped[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(stripped[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def describe(image_path, ocr=None, user_language=None, system_language=None, model=None):
    prompt = build_prompt(ocr=ocr, user_language=user_language,
                          system_language=system_language)
    data, err = model_run(prompt, model=model, file=image_path, thinking="on")
    if data is None:
        return None, f"ERROR: {err}"
    if not data.get("ok"):
        e = data.get("error") or {}
        msg = e.get("message", json.dumps(e)) if isinstance(e, dict) else e
        return None, f"ERROR: {msg}"
    outputs = data.get("outputs") or []
    if not outputs:
        return None, "ERROR: no description in provider response"
    text = (outputs[0].get("text") or "").strip()
    if not text:
        return None, "ERROR: empty description"
    parsed = extract_json(text)
    if parsed is None:
        return None, f"ERROR: could not parse JSON from model output: {text[:300]}"
    # Defensive defaults: the pipeline must always receive a sensitive verdict.
    if not isinstance(parsed, dict):
        parsed = {}
    parsed["sensitive"] = bool(parsed.get("sensitive", False))
    parsed["sensitive_reason"] = str(parsed.get("sensitive_reason", "") or "").strip()
    return parsed, None


def main():
    parser = argparse.ArgumentParser(description="Describe an image via a vision LLM (JSON output)")
    parser.add_argument("path", help="Path to the image file")
    parser.add_argument("--ocr", default="", help="Optional OCR text extracted from the image (uses the OCR revision prompt)")
    parser.add_argument("--user-language", default="", help="Optional user language (ISO 639-1)")
    parser.add_argument("--system-language", default="", help="Optional system default language (ISO 639-1)")
    parser.add_argument("--model", default="", help="Model id override (provider/model)")
    args = parser.parse_args()

    path = Path(args.path)
    if not path.exists():
        print(f"ERROR: file not found: {path}")
        sys.exit(1)

    model = args.model or resolve_model("image_default")
    result, err = describe(str(path), ocr=args.ocr or None,
                           user_language=args.user_language or None,
                           system_language=args.system_language or None, model=model)
    if result is None:
        print(err)
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
