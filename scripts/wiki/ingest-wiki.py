#!/usr/bin/env python3
"""Single ingestion entry point into the wiki (OpenClaw plugin memory-wiki).

Consumes the OUTPUT of the normal orchestration flow (text already extracted/transcribed)
and ingests it into the wiki. Does NOT redo ANY processing on the document.

Usage:
    python3 ingest-wiki.py <file.md> [--title "Title"] [--agent whatsapp_wiki]

Output (JSON):
    {
      "ok": true,
      "pageId": "...",
      "pagePath": "...",
      "error": null
    }

Calling rules (defined in AGENTS.md):
  - Documents / images / scanned PDFs: ingested automatically (flow result).
  - Audio / video: NEVER ingested by default (unless explicitly requested by the user).
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_claims import process_page as _generate_claims_for_page

DEFAULT_AGENT = "whatsapp_wiki"

HERE = Path(__file__).resolve().parent
WORKSPACE = Path(__file__).resolve().parent.parent.parent
WIKI_DIR = WORKSPACE / "wiki"
SOURCES_DIR = WIKI_DIR / "sources"

# Language context: the wiki LLM must know the SYSTEM default language
# (system_default_language from instance.json, via logs/language-state.json) for
# description/title/filename. It is injected by script — Jarvis never forwards
# it (SYSTEM.md §9.10/§512). The user default is NOT needed here: wiki content
# follows the system default, and the internal report has no language.
LANG_CONTEXT_MARKER = "[Wiki language context]"


def _content_hash(text):
    """Return a stable sha256 of the normalized content text.

    Normalization collapses runs of whitespace (including newlines) to a single
    space and strips leading/trailing whitespace, so that the same text with
    different line wrapping hashes identically.
    """
    normalized = re.sub(r"\s+", " ", text.strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _extract_content_from_source_page(page_path):
    """Extract the raw content block from a memory-wiki source page.

    Three accepted structures:
      - current: a ``` ... ``` fenced block under the '## Extracted Text'
        heading (emitted by extract_media.py);
      - legacy-validated: the plain '## Extracted Text Content' block;
      - legacy: a ```text ... ``` fenced block under the '## Content' heading.
    Returns None if none is found.
    """
    try:
        text = page_path.read_text(encoding="utf-8")
    except Exception:
        return None
    # Current structure first: a fenced block under '## Extracted Text'.
    m = re.search(
        r"^## Extracted Text\s*\n```\s*\n(.*?)\n```",
        text, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    # Legacy-validated structure: a plain (unfenced) block under
    # '## Extracted Text Content', up to the next top-level heading.
    m = re.search(
        r"^## Extracted Text Content\s*\n(.*?)(?=^## (?:Notes|Related)\b|\Z)",
        text, re.DOTALL | re.MULTILINE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    # Legacy structure: fenced ```text ... ``` under '## Content'.
    m = re.search(r"## Content\s*\n```text\s*\n(.*?)\n```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    return None


def find_existing_source(content_text):
    """Return the pageId of an existing source page whose content matches.

    Compares by content hash to avoid duplicates (the golden rule). Returns
    (page_id, page_path) if a match is found, else (None, None).
    """
    target_hash = _content_hash(content_text)
    if not SOURCES_DIR.is_dir():
        return (None, None)
    for page in SOURCES_DIR.glob("*.md"):
        if page.name == "index.md":
            continue
        existing = _extract_content_from_source_page(page)
        if existing is None:
            continue
        if _content_hash(existing) == target_hash:
            return (f"source.{page.stem}", str(page))
    return (None, None)


def _system_default_language():
    """Read the system default language (0 tokens) from logs/language-state.json.

    Uses resolve_user_language.py (the 0-token READER) so the value always
    matches the rest of the system. Returns 'en' on any failure (never blocks
    ingestion).
    """
    try:
        import subprocess as _sp
        here = Path(__file__).resolve().parent
        out = _sp.run(
            [sys.executable, str(here / ".." / "lib" / "resolve_user_language.py")],
            capture_output=True, text=True, timeout=15,
        )
        data = json.loads(out.stdout)
        val = str(data.get("system_default_language", "")).strip().lower()
        if re.fullmatch(r"[a-z]{2,3}", val):
            return val
    except Exception:
        pass
    return "en"


def _inject_language_context(md_text):
    """Prepend the [Wiki language context] block to the ingested markdown.

    The block is DATA for the wiki LLM (maintenance): it states the SYSTEM
    default language that drives wiki description/title/filename. It is added
    by script from logs/language-state.json — Jarvis does not forward it.
    """
    sys_default = _system_default_language()
    block = (
        f"{LANG_CONTEXT_MARKER} The system default language of this OpenClaw "
        f"instance is '{sys_default}'. Wiki page descriptions, page titles and "
        f"file names MUST be written in this language. The extracted text of a "
        f"source page keeps its original content language. "
        f"[/{LANG_CONTEXT_MARKER}]\n\n"
    )
    return block + md_text


def ingest(md_path, title=None, agent=DEFAULT_AGENT):
    p = Path(md_path)
    if not p.exists():
        return {"ok": False, "error": f"File not found: {p}"}
    if p.suffix.lower() not in (".md", ".markdown", ".txt"):
        return {"ok": False, "error": f"Not a markdown/text file: {p}"}

    # Dedup by content: if a source page already carries this exact content,
    # do not create a duplicate. Return the existing page.
    try:
        content_text = p.read_text(encoding="utf-8")
    except Exception as e:
        return {"ok": False, "error": f"Cannot read file: {e}"}
    # Inject the system default language into the wiki LLM's context (script,
    # 0 tokens). Dedup still runs on the ORIGINAL content, so the injected
    # block never creates false duplicates.
    content_text = _inject_language_context(content_text)
    existing_id, existing_path = find_existing_source(content_text)
    if existing_id:
        return {
            "ok": True,
            "created": False,
            "duplicate": True,
            "pageId": existing_id,
            "pagePath": existing_path,
            "error": None,
        }

    cmd = ["openclaw", "wiki", "ingest", str(p), "--agent", agent, "--json"]
    if title:
        cmd += ["--title", title]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except Exception as e:
        return {"ok": False, "error": f"openclaw wiki ingest failed: {e}"}

    if result.returncode != 0:
        return {"ok": False, "error": result.stderr.strip() or result.stdout.strip()}

    try:
        data = json.loads(result.stdout)
        page_path = data.get("pagePath")
        # The plugin rewrites every ingested page to its own format
        # (## Source / ## Content fenced). Convert it back to the canonical
        # schema (## Description / ## Text Language / ## Extracted Text) at
        # this single ingestion point, so inbound AND outbound pages are
        # canonical. 0 tokens, idempotent.
        if page_path:
            abs_page = WIKI_DIR / page_path
            conv = subprocess.run(
                [sys.executable, str(HERE / "convert-plugin-to-canonical.py"), str(abs_page)],
                capture_output=True, text=True, timeout=30)
            if conv.returncode != 0:
                return {"ok": True, "created": bool(data.get("created", False)),
                        "duplicate": False, "pageId": data.get("pageId"),
                        "pagePath": page_path,
                        "error": f"canonical conversion failed: {conv.stderr.strip()[:200]}"}
            # Generate zero-token claims (category + NER + regex) and write them
            # into the page frontmatter so the native wiki digest can surface
            # them. Idempotent: never overwrites human claims.
            try:
                _generate_claims_for_page(abs_page)
            except Exception as e:
                return {"ok": True, "created": bool(data.get("created", False)),
                        "duplicate": False, "pageId": data.get("pageId"),
                        "pagePath": page_path,
                        "error": f"claim generation failed: {str(e)[:200]}"}
        return {
            "ok": True,
            "created": bool(data.get("created", False)),
            "duplicate": False,
            "pageId": data.get("pageId"),
            "pagePath": page_path,
            "error": None,
        }
    except json.JSONDecodeError:
        return {"ok": True, "created": False, "duplicate": False, "pageId": None, "pagePath": None, "error": None}


def main():
    parser = argparse.ArgumentParser(description="Ingest a markdown file into the wiki")
    parser.add_argument("path", help="Markdown/text file to ingest")
    parser.add_argument("--title", default=None, help="Source page title")
    parser.add_argument("--agent", default=DEFAULT_AGENT, help="Agent (default: whatsapp_wiki)")
    args = parser.parse_args()

    result = ingest(args.path, args.title, args.agent)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    main()
