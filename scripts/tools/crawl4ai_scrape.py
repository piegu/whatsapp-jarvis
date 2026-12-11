#!/usr/bin/env python3
"""Extract content from a URL using Crawl4AI (local, Playwright/Chromium).

Replaces trafilatura_scrape.py. Supports LLM-ready markdown, plain text, or
structured JSON extraction. Uses the persistent Playwright browser cache at
~/.cache/ms-playwright so it survives VM reboots.

Usage:
    python3 crawl4ai_scrape.py <url> [--max-length N] [--timeout S]
                               [--format markdown|text|json-schema] [--schema '{...}']
    python3 crawl4ai_scrape.py <url> --wiki   # scrape + create a canonical wiki source page

Exit code 0 on success, 1 on error (JSON with {"error": ...}).
"""
import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.path.expanduser("~/.cache/ms-playwright"))

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
WIKI_DIR = WORKSPACE / "wiki"
SOURCES_DIR = WIKI_DIR / "sources"


def fail(message):
    print(json.dumps({"error": message}, ensure_ascii=False))
    sys.exit(1)


async def scrape(url, max_length, timeout, out_format, schema):
    try:
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig
        from crawl4ai.extraction_strategy import JsonCssExtractionStrategy
    except ImportError:
        fail("crawl4ai not installed. Run: python3 -m pip install crawl4ai && python3 -m playwright install chromium")

    browser_config = BrowserConfig(headless=True, verbose=False)
    run_kwargs = {}

    if out_format == "json-schema":
        if not schema:
            fail("--schema is required when --format json-schema")
        try:
            schema_obj = json.loads(schema)
        except json.JSONDecodeError as exc:
            fail(f"invalid --schema JSON: {exc}")
        if not isinstance(schema_obj, dict):
            fail("--schema must be a JSON object (JsonCssExtractionStrategy schema)")
        run_kwargs["extraction_strategy"] = JsonCssExtractionStrategy(schema_obj)

    run_config = CrawlerRunConfig(**run_kwargs)

    try:
        async with AsyncWebCrawler(config=browser_config) as crawler:
            result = await crawler.arun(url=url, config=run_config)
    except Exception as exc:  # noqa: BLE001
        fail(f"crawl failed: {exc}")

    if not result or not getattr(result, "success", False):
        fail(getattr(result, "error_message", None) or "crawl failed (no result)")

    title = (result.metadata or {}).get("title", "") if hasattr(result, "metadata") else ""
    status = getattr(result, "status_code", None)

    if out_format == "json-schema":
        extracted = result.extracted_content or "[]"
        try:
            print(json.dumps({
                "ok": True,
                "url": url,
                "status": status,
                "title": title,
                "extracted": json.loads(extracted),
            }, ensure_ascii=False))
        except json.JSONDecodeError:
            print(extracted)
        return None, None, None

    content = result.markdown or ""
    if max_length and len(content) > max_length:
        content = content[:max_length] + "\n…[truncated]"

    return title, content, status


def _system_default_language():
    """Read the system default language from instance.json (fallback 'en')."""
    try:
        data = json.loads((WORKSPACE / "instance.json").read_text(encoding="utf-8"))
        val = str(data.get("system_default_language", "")).strip().lower()
        if re.fullmatch(r"[a-z]{2,3}", val):
            return val
    except Exception:
        pass
    return "en"


def _normalize_slug(name):
    """ASCII slug (system default language): lowercase, no accents, hyphens."""
    import unicodedata
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(c for c in nfkd if not unicodedata.combining(c))
    ascii_name = ascii_name.lower()
    ascii_name = re.sub(r"[^a-z0-9.]+", "-", ascii_name)
    ascii_name = re.sub(r"-{2,}", "-", ascii_name).strip("-")
    return ascii_name


def _detect_language(text):
    """Detect the content language (0 tokens) via detect_language.py."""
    script = HERE.parent / "intake" / "detect_language.py"
    try:
        result = subprocess.run([sys.executable, str(script)], input=text,
                                capture_output=True, text=True, timeout=60)
        data = json.loads(result.stdout)
        return (data.get("language") or "").strip()
    except Exception:
        return ""


def _find_existing_source(content_text):
    """Dedup: return (page_id, page_path) if a source page already carries this content."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "ingest_wiki", HERE.parent / "wiki" / "ingest-wiki.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.find_existing_source(content_text)
    except Exception:
        return (None, None)


def create_wiki_page(url, title, content):
    """Scrape result -> canonical wiki source page (mechanical, 0 LLM tokens).

    Writes the page DIRECTLY to wiki/sources/<slug>.md (the same write path the
    image/document pipeline uses — the plugin's `openclaw wiki ingest` rewrites
    pages to its own plugin format, so canonical pages are written by script),
    then runs `openclaw wiki compile` to regenerate the indexes. Jarvis only
    launches this tool; it never composes wiki content itself.
    """
    if not content or not content.strip():
        return {"ok": False, "error": "no content scraped"}

    language = _detect_language(content)
    sys_default = _system_default_language()

    # Title: scraped <title> (fallback: hostname). Slug: ASCII (system default language).
    title = (title or "").strip()
    if not title:
        host = re.sub(r"^https?://", "", url).split("/")[0]
        title = host or url
    slug = _normalize_slug(title) or _normalize_slug(url)

    # Dedup by content: if the same extracted text already exists, return it.
    existing_id, existing_path = _find_existing_source(content)
    if existing_id:
        return {
            "ok": True, "created": False, "duplicate": True,
            "pageId": existing_id, "pagePath": existing_path,
            "url": url, "title": title, "language": language,
        }

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    desc = re.sub(r"\s+", " ", content).strip()[:300]
    title_esc = title.replace('"', '\\"')

    page = (
        "---\n"
        "pageType: source\n"
        f"id: source.{slug}\n"
        f'title: "{title_esc}"\n'
        "sourceType: web\n"
        f"sourcePath: {url}\n"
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

    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    page_path = SOURCES_DIR / f"{slug}.md"
    created = not page_path.exists()
    page_path.write_text(page, encoding="utf-8")

    # Generate compact zero-token claims so this page can never be claim-less.
    try:
        sys.path.insert(0, str(HERE.parent / "wiki"))
        from generate_claims import process_page
        process_page(page_path)
    except Exception:
        pass

    # Regenerate the wiki indexes (compile is the plugin's own indexer).
    compiled = False
    try:
        out = subprocess.run(
            ["openclaw", "wiki", "compile", "--agent", "whatsapp_wiki", "--json"],
            capture_output=True, text=True, timeout=120)
        compiled = out.returncode == 0
    except Exception:
        compiled = False

    return {
        "ok": True, "created": created, "duplicate": False,
        "pageId": f"source.{slug}", "pagePath": f"sources/{slug}.md",
        "url": url, "title": title, "language": language,
        "compiled": compiled,
    }


def main():
    parser = argparse.ArgumentParser(description="Scrape a URL to markdown/text/structured JSON with Crawl4AI")
    parser.add_argument("url", help="URL to scrape")
    parser.add_argument("--max-length", type=int, default=0, help="Optional max content length")
    parser.add_argument("--timeout", type=int, default=60, help="Crawl timeout in seconds")
    parser.add_argument("--format", choices=["markdown", "text", "json-schema"], default="markdown",
                        help="Output format (default markdown)")
    parser.add_argument("--schema", default=None,
                        help="JsonCssExtractionStrategy schema (JSON object) required with --format json-schema")
    parser.add_argument("--wiki", action="store_true",
                        help="Scrape and create a canonical wiki source page (sourceType: web, sourcePath: URL)")
    args = parser.parse_args()

    try:
        title, content, status = asyncio.run(
            scrape(args.url, args.max_length, args.timeout, args.format, args.schema))
    except KeyboardInterrupt:
        sys.exit(130)

    if args.wiki:
        if args.format != "markdown":
            fail("--wiki requires --format markdown (default)")
        result = create_wiki_page(args.url, title, content)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(0 if result.get("ok") else 1)

    if args.format == "text":
        print(content)
        return

    print(json.dumps({
        "ok": True,
        "url": args.url,
        "status": status,
        "title": title,
        "content": content,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
