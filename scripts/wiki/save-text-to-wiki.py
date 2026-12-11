#!/usr/bin/env python3
"""Persist in-message text content as a canonical wiki page (PERMANENT save).

Mirrors scripts/tools/crawl4ai_scrape.py's canonical source-page writer so that
"save / keep / memorize" of message content follows the SAME language rules as
every other wiki page:

  - File name + page title : in the SYSTEM default language (ASCII slug).
  - '## Text Language'     : the DETECTED language of the source content (0
                             tokens, via intake/detect_language.py).
  - '## Extracted Text'    : the ORIGINAL content, verbatim — never translated.
                             (Same rule as text extracted from an image, an
                             audio transcription, or a document.)

The wiki LLM only ever sees the content's ORIGINAL language; the description is
kept in the system default language (short, index aid).

Usage:
    python3 scripts/wiki/save-text-to-wiki.py <content.md> --title "English title"
        [--source <sourceType>]          # local-file (default) or web
        [--desc "..."]                   # optional English description

Synthesis mode (web-search archiving, 2026-11-17) — SAME script, the single
wiki writer:
    python3 scripts/wiki/save-text-to-wiki.py --synthesis         --web-id N --understanding-id M [--title "..."]

Composes a wiki/syntheses/ page VERBATIM from the registries (Requête =
objective, Sources = web block items, Synthèse = key_points + answer_draft),
canonical frontmatter (pageType: synthesis, mechanical id, sourceIds),
content-hash dedup, local claims, index refresh. Mechanical title =
"<query> - <site>" of the search block; --title overrides it.

Output (JSON): { ok, pageId, pagePath, language, created, duplicate, error }
Jarvis only launches this tool; it never composes wiki content itself.
"""

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
WIKI_DIR = WORKSPACE / "wiki"
SOURCES_DIR = WIKI_DIR / "sources"


def _system_default_language():
    """Read the system default language (0 tokens) from logs/language-state.json."""
    try:
        reader = HERE / ".." / "lib" / "resolve_user_language.py"
        out = subprocess.run([sys.executable, str(reader)],
                             capture_output=True, text=True, timeout=15)
        val = str(json.loads(out.stdout).get("system_default_language", "")).strip().lower()
        if re.fullmatch(r"[a-z]{2,3}", val):
            return val
    except Exception:
        pass
    return "en"


def _normalize_slug(name):
    """ASCII slug (system default language): lowercase, no accents, hyphens."""
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(c for c in nfkd if not unicodedata.combining(c))
    ascii_name = ascii_name.lower()
    ascii_name = re.sub(r"[^a-z0-9.]+", "-", ascii_name or "page")
    ascii_name = re.sub(r"-{2,}", "-", ascii_name).strip("-")
    return ascii_name or "page"


def _detect_language(text):
    """Detect the content language (0 tokens) via intake/detect_language.py."""
    try:
        script = HERE.parent / "intake" / "detect_language.py"
        result = subprocess.run([sys.executable, str(script)], input=text,
                                capture_output=True, text=True, timeout=20)
        return (json.loads(result.stdout).get("language") or "").strip()
    except Exception:
        return None


def _extract_content(md_path):
    """Extract the body text from the source .md/txt (strip a leading H1 only)."""
    text = md_path.read_text(encoding="utf-8").strip()
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
        while lines and not lines[0].strip():
            lines.pop(0)
    return "\n".join(lines).strip()


def _build_page(content, title, source_type, source_path, desc, language, sys_default):
    slug = _normalize_slug(title)
    if not slug or title.strip() != _normalize_slug(title) and False:
        pass  # slug already ASCII from title
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    # Description lives in the system default language (English). Never dump the
    # raw content here: that would leak the source language into the description.
    desc = (desc.strip() if desc else "") or "_No description._"
    title_esc = title.replace('"', '\\"')
    dest = SOURCES_DIR / f"{slug}.md"
    created = not dest.exists()
    page = (
        "---\n"
        "pageType: source\n"
        f"id: source.{slug}\n"
        f'title: "{title_esc}"\n'
        f"sourceType: {source_type}\n"
        f"sourcePath: {source_path}\n"
        f"ingestedAt: {now}\n"
        f"updatedAt: {now}\n"
        "status: active\n"
        "---\n\n"
        f"# {title}\n\n"
        f"## Description\n{desc}\n\n"
        f"## Text Language\n{language or '_Unknown_'}\n\n"
        "## Extracted Text\n"
        f"```\n{content}\n```\n\n"
        "## Notes\n"
        "<!-- openclaw:human:start -->\n"
        "<!-- openclaw:human:end -->\n\n"
        "## Related\n"
        "<!-- openclaw:wiki:related:start -->\n"
        "- No related pages yet.\n"
        "<!-- openclaw:wiki:related:end -->\n"
    )
    return dest, page, created, slug


# ---------------------------------------------------------------------------
# Synthesis mode (web-search archiving) — same single writer, different page
# type. Composes wiki/syntheses/ pages verbatim from the registries.
# ---------------------------------------------------------------------------
SYNTHESES_DIR = WIKI_DIR / "syntheses"


def _normalize_slug(name):
    """ASCII slug: lowercase, no accents, hyphens."""
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(c for c in nfkd if not unicodedata.combining(c))
    ascii_name = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower() or "page")
    ascii_name = re.sub(r"-{2,}", "-", ascii_name).strip("-")
    return ascii_name or "page"


def _content_hash(text):
    """Stable sha256 of whitespace-normalized text (same rule as ingest-wiki)."""
    normalized = re.sub(r"\s+", " ", text.strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _synthesis_fingerprint(understanding):
    """Hash the Requête + Synthèse sections EXACTLY as the script composes them."""
    req = understanding.get("objective", "").strip()
    key_points = "\n".join(
        f"{n}. {p}" for n, p in enumerate(understanding.get("key_points", []), 1))
    synth = "**Points clés :**\n\n" + key_points
    answer = (understanding.get("answer_draft") or "").strip()
    if answer:
        synth += "\n\n**Réponse rédigée :**\n\n" + answer
    return _content_hash(req + "\n" + synth)


def _extract_sections(page_path):
    """Extract the Requête + Synthèse text of an existing synthesis page."""
    try:
        text = page_path.read_text(encoding="utf-8")
    except Exception:
        return ""
    req = re.search(r"## Requête\s*\n(.*?)(?=\n## |\Z)", text, re.S)
    syn = re.search(r"## Synthèse\s*\n(.*?)(?=\n## |\Z|<!-- openclaw:wiki:generated:end -->)", text, re.S)
    return "\n".join(m.group(1).strip() for m in (req, syn) if m)


def find_existing_synthesis(fingerprint):
    if not SYNTHESES_DIR.is_dir():
        return None
    for page in sorted(SYNTHESES_DIR.glob("*.md")):
        if _content_hash(_extract_sections(page)) == fingerprint:
            return page
    return None


def _date_from_url(url):
    """Mechanical date derivation from an article URL (…/YYYY/MM/DD/…)."""
    m = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", url)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _fmt_item(item):
    """One result = one numbered entry with its own sub-list (pure copy).

    First line is the title (official `title`, else verbatim `label`);
    URL and date follow as sub-bullets. No interpretation, no rewriting.
    """
    title = (item.get("title") or item.get("label") or "").strip()
    url = (item.get("url") or "").strip()
    date = item.get("date") or _date_from_url(url)
    lines = [title or "(sans titre)"]
    if url:
        lines.append(f"   - URL : {url}")
    if date:
        lines.append(f"   - Date : {date}")
    excerpt = (item.get("excerpt") or "").strip()
    if excerpt and not url and not title:
        lines.append(f"   - Extrait : {excerpt[:400]}")
    return "\n".join(lines)


def _derive_title(web_block):
    """Mechanical title: "<query> - <site>" of the search block (never drafted)."""
    query = (web_block.get("query") or "").strip()
    site = (web_block.get("site") or "").strip()
    if query and site:
        return f"{query} - {site}"
    return query or None


def save_synthesis(web_id, understanding_id, title_override=None):
    """Compose + write a synthesis page from the registries (mechanical, 0 tokens)."""
    sys.path.insert(0, str(WORKSPACE / "scripts" / "web"))
    from registry import RegistryError, get_block
    try:
        web_block = get_block(WORKSPACE, "web", web_id)
        understanding = get_block(WORKSPACE, "understanding", understanding_id)
    except RegistryError as exc:
        return {"ok": False, "error": f"{exc.code}: {exc}"}
    source_ref = understanding.get("source_ref")
    if not isinstance(source_ref, int):
        return {"ok": False, "error": "understanding block has no integer source_ref"}
    try:
        source_block = get_block(WORKSPACE, "web", source_ref)
    except RegistryError as exc:
        return {"ok": False, "error": f"{exc.code}: {exc}"}

    fingerprint = _synthesis_fingerprint(understanding)
    existing = find_existing_synthesis(fingerprint)
    if existing:
        return {
            "ok": True, "created": False, "duplicate": True,
            "pageId": f"synthesis.{existing.stem}",
            "pagePath": f"syntheses/{existing.name}",
            "error": None,
        }

    title = title_override or _derive_title(web_block)
    if not title:
        return {"ok": False, "error": "no query in web block; pass --title"}
    slug = _normalize_slug(title)
    source_ids = [f"web_results[{web_block['id']}]"]
    if source_block["id"] != web_block["id"]:
        source_ids.append(f"web_results[{source_block['id']}]")
    source_ids.append(f"understanding_results[{understanding['id']}]")

    # Sources = the SEARCH results list (the search block's items), exactly as
    # persisted in the registry — titles, URLs, dates. The full-text block
    # (source_ref) is cited in the provenance line, not substituted here.
    items = web_block.get("items", [])
    source_items = "\n".join(
        f"{n}. {_fmt_item(i)}" for n, i in enumerate(items, 1))
    provenance = ", ".join(source_ids)
    key_points = "\n".join(
        f"{n}. {p}" for n, p in enumerate(understanding.get("key_points", []), 1))
    synth = "**Points clés :**\n\n" + key_points
    answer = (understanding.get("answer_draft") or "").strip()
    if answer:
        synth += "\n\n**Réponse rédigée :**\n\n" + answer

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    title_esc = title.replace('"', '\\"')
    page = (
        "---\n"
        "pageType: synthesis\n"
        f"id: synthesis.{slug}\n"
        f'title: "{title_esc}"\n'
        "sourceIds:\n" + "".join(f"- {s}\n" for s in source_ids) +
        "sourcePath:\n"
        "- system/web/web_results.jsonl\n"
        "- system/understanding/understanding_results.jsonl\n"
        "status: active\n"
        f"updatedAt: '{now}'\n"
        "---\n\n"
        f"# {title}\n\n"
        "## Notes\n"
        "<!-- openclaw:human:start -->\n"
        "<!-- openclaw:human:end -->\n\n"
        "## Summary\n"
        "<!-- openclaw:wiki:generated:start -->\n"
        f"## Requête\n\n{understanding.get('objective', '').strip()}\n\n"
        f"## Sources\n\n{source_items}\n"
        f"- Provenance registres : {provenance}\n\n"
        f"## Synthèse\n\n{synth}\n"
        "<!-- openclaw:wiki:generated:end -->\n\n"
        "## Related\n"
        "<!-- openclaw:wiki:related:start -->\n"
        "- No related pages yet.\n"
        "<!-- openclaw:wiki:related:end -->\n"
    )
    SYNTHESES_DIR.mkdir(parents=True, exist_ok=True)
    dest = SYNTHESES_DIR / f"{slug}.md"
    created = not dest.exists()
    dest.write_text(page, encoding="utf-8")
    try:
        from generate_claims import process_page
        process_page(dest)
    except Exception:
        pass
    subprocess.run(["openclaw", "wiki", "compile", "--agent", "whatsapp_wiki"],
                   capture_output=True, text=True, timeout=120)
    return {
        "ok": True, "created": created, "duplicate": False,
        "pageId": f"synthesis.{slug}",
        "pagePath": f"syntheses/{slug}.md",
        "error": None,
    }


def save(content_path, title, source_type="local-file", desc=None):
    p = Path(content_path)
    if not p.exists():
        return {"ok": False, "error": f"File not found: {p}"}
    content = _extract_content(p)
    if not content.strip():
        return {"ok": False, "error": "empty content"}
    language = _detect_language(content)
    sys_default = _system_default_language()
    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    dest, page, created, slug = _build_page(content, title, source_type, str(p.resolve()),
                                            desc, language, sys_default)
    dest.write_text(page, encoding="utf-8")
    # Generate compact zero-token claims so this page can never be claim-less.
    try:
        sys.path.insert(0, str(HERE))
        from generate_claims import process_page
        process_page(dest)
    except Exception:
        pass
    # Regenerate the wiki indexes (same as crawl4ai).
    subprocess.run(["openclaw", "wiki", "compile", "--agent", "whatsapp_wiki"],
                   capture_output=True, text=True, timeout=120)
    return {
        "ok": True,
        "created": created,
        "pageId": f"source.{slug}",
        "pagePath": f"sources/{slug}.md",
        "language": language,
        "error": None,
    }


def main():
    parser = argparse.ArgumentParser(description="Save message content as a canonical wiki page")
    parser.add_argument("path", nargs="?", default=None, help="Markdown/text file with the content to save (required outside --synthesis)")
    parser.add_argument("--title", default=None, help="Page title (system default language, ASCII slug); optional in --synthesis mode (mechanical default)")
    parser.add_argument("--source", default="local-file", help="sourceType (local-file|web)")
    parser.add_argument("--desc", default=None, help="English description (system default language); fallback: _No description._")
    parser.add_argument("--synthesis", action="store_true",
                        help="Synthesis mode: compose a wiki/syntheses page from the registries")
    parser.add_argument("--web-id", type=int, default=None, help="web_results search block id (synthesis mode)")
    parser.add_argument("--understanding-id", type=int, default=None, help="understanding_results block id (synthesis mode)")
    args = parser.parse_args()
    if args.synthesis:
        if args.web_id is None or args.understanding_id is None:
            print(json.dumps({"ok": False, "error": "--synthesis requires --web-id and --understanding-id"}, indent=2))
            sys.exit(1)
        result = save_synthesis(args.web_id, args.understanding_id, args.title)
    elif args.path is None or args.title is None:
        print(json.dumps({"ok": False, "error": "path and --title are required outside --synthesis mode"}, indent=2))
        sys.exit(1)
    else:
        result = save(args.path, args.title, args.source, args.desc)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    main()
