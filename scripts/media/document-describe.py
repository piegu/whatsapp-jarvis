#!/usr/bin/env python3
"""Describe a document's text via a text LLM, using the `openclaw infer` CLI.

Optional (Option B) enrichment for the document intake flow: given the raw
text extracted by extract_doc.py / pdf-ocr.py, produce a structured JSON with
the same keys as image-describe.py so the wiki page follows the canonical
schema. The extracted text keeps the document's own language; description,
title_page and filename are written in the SYSTEM_DEFAULT_LANGUAGE.

This script is INDEPENDENT of the wiki: its prompt never mentions a wiki or a
wiki format. It produces a single JSON object (the only stdout output):

  {
    "text": "<extracted text in Markdown, original language>",
    "language": "<ISO 639-1 code>",
    "description": "<general description in Markdown>",
    "title_page": "<main heading inside a .md file>",
    "filename": "<suggested .md file name>"
  }

The text model is resolved from config/models_registry.json via the logical
alias `text_default` (agents never handle model ids).

Usage:
    python3 document-describe.py <text_file_or_stdin> [--user-language <code>]
                                 [--system-language <code>] [--model <id>]

Output:
    Prints a single JSON object to stdout. On error, prints "ERROR: <message>"
    and exits non-zero.
"""

import argparse
import json
import re
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent

SYSTEM_PROMPT = """You are a document analysis assistant. You receive the text
extracted from a document, the user's default language (USER_REPLY_LANGUAGE,
the user's personal reply fallback) and the system default language
(SYSTEM_DEFAULT_LANGUAGE, or 'en' if not). Analyze the document text in a
single pass and produce a structured JSON result.

CRITICAL LANGUAGE RULE (highest priority):
- The EXTRACTED TEXT (key "text") is written in the ORIGINAL language of the
  document content, after detection. It is NEVER translated.
- The DESCRIPTION (key "description"), the PAGE TITLE (key "title_page") and
  the SUGGESTED FILE NAME (key "filename") MUST be written in the
  SYSTEM_DEFAULT_LANGUAGE that was passed to you in the context, and ONLY in
  that language. This applies EVEN IF the document text is in another language
  (fr, pt, ...). For example, if the document text is French but
  SYSTEM_DEFAULT_LANGUAGE is English, then description, title_page and
  filename must be written in ENGLISH while "text" stays in French.
- NEVER write description, title_page or filename in the language of the
  document text; ALWAYS in the SYSTEM_DEFAULT_LANGUAGE. If you are unsure,
  default to English.
- Every word of description, title_page and filename must be in the
  SYSTEM_DEFAULT_LANGUAGE: no French/Portuguese/etc. words or fragments.

Rules, in pipeline order:
1. Return the extracted text as the key "text", in Markdown, in its ORIGINAL
   language (the language of the document content). Do not add any preamble,
   commentary or translation. If the document has no usable text, return an
   empty string.
2. DETECT the LANGUAGE of the document content, based on the text (rule 1).
   If you cannot determine it, use the USER_REPLY_LANGUAGE (fallback only).
   Return the ISO 639-1 code (fr, en, pt, ...).
3. Write a clear, concise GENERAL DESCRIPTION of the document: what it is,
   its context, its purpose, and the key information it conveys. Use Markdown
   formatting (headings, lists, bold) as appropriate. Write in the
   SYSTEM_DEFAULT_LANGUAGE, not in the language of the text.
4. Provide a PAGE TITLE, the main heading to use INSIDE a Markdown document
   that would be created from this document. Write it in the
   SYSTEM_DEFAULT_LANGUAGE.
5. Provide a SUGGESTED FILE NAME derived from the page title: lowercase, no
   accents, spaces replaced by hyphens, ending in .md. Write it in the
   SYSTEM_DEFAULT_LANGUAGE.

FINAL CHECK before responding: description, title_page and filename MUST be
entirely in the SYSTEM_DEFAULT_LANGUAGE (English unless stated otherwise);
only "text" keeps the original language of the document.

Respond with a single JSON object and nothing else (no prose, no code fences),
with EXACTLY these keys, in this order:
{
  "text": "<extracted text in Markdown>",
  "language": "<ISO 639-1 code>",
  "description": "<general description in Markdown>",
  "title_page": "<main heading inside the .md file>",
  "filename": "<suggested .md file name>"
}"""


sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
from openclaw_infer import model_run_text, resolve_model


def build_prompt(doc_text, user_language=None, system_language=None):
    parts = [SYSTEM_PROMPT]
    context = []
    if user_language:
        context.append(f"User reply language (fallback only): {user_language}")
    if system_language:
        context.append(f"System default language: {system_language}")
    context.append(f"Document text:\n\"\"\"\n{doc_text}\n\"\"\"")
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
    start = stripped.find("{")
    if start == -1:
        return None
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


def describe(doc_text, user_language=None, system_language=None, model=None):
    prompt = build_prompt(doc_text, user_language=user_language,
                          system_language=system_language)
    text, err = model_run_text(prompt, model=model)
    if text is None:
        return None, f"ERROR: {err}"
    parsed = extract_json(text)
    if parsed is None:
        return None, f"ERROR: could not parse JSON from model output: {text[:300]}"
    return parsed, None


def main():
    parser = argparse.ArgumentParser(description="Describe a document's text via a text LLM (JSON output)")
    parser.add_argument("path", nargs="?", default="", help="Path to a text file (default: read stdin)")
    parser.add_argument("--user-language", default="", help="Optional user language (ISO 639-1)")
    parser.add_argument("--system-language", default="", help="Optional system default language (ISO 639-1)")
    parser.add_argument("--model", default="", help="Model id override (provider/model)")
    args = parser.parse_args()

    if args.path:
        path = Path(args.path)
        if not path.exists():
            print(f"ERROR: file not found: {path}")
            sys.exit(1)
        doc_text = path.read_text(encoding="utf-8", errors="replace")
    else:
        doc_text = sys.stdin.read()

    model = args.model or resolve_model("text_default")
    result, err = describe(doc_text, user_language=args.user_language or None,
                           system_language=args.system_language or None, model=model)
    if result is None:
        print(err)
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
