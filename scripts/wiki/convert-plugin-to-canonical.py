#!/usr/bin/env python3
"""Convert a memory-wiki plugin-format source page to the canonical schema.

`openclaw wiki ingest` always rewrites ingested markdown into its own plugin
format: frontmatter + `# <title>` + `## Source` + `## Content` (the whole
original markdown wrapped in a ````text ... ```` fence) + `## Notes` +
`## Related`. The canonical schema (## Description / ## Text Language /
## Extracted Text) is therefore preserved verbatim INSIDE the `## Content`
fence — this script simply unwraps it (0 tokens, no LLM).

It preserves the plugin frontmatter (id, title, sourcePath, ingestedAt,
updatedAt, status) and the `## Notes` / `## Related` tail, so the page stays
fully indexed by the plugin while exposing the canonical body.

Idempotent: a page already in canonical form (no `## Content` block) is left
untouched.

Usage:
    python3 convert-plugin-to-canonical.py <wiki/sources/page.md> [--dry-run]

Output (JSON):
    { "ok": true, "path": "...", "converted": true|false, "error": null }
"""

import argparse
import json
import re
import sys
from pathlib import Path


def parse_frontmatter(text):
    """Return (frontmatter_raw, body). Frontmatter is optional."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if not m:
        return "", text
    return text[: m.end()], text[m.end():]


def extract_plugin_content(body):
    """Extract the inner markdown from the plugin's `## Content` fenced block.

    The plugin wraps the original markdown in a ````text ... ```` fence (4
    backticks). Returns the inner text, or None if no such block is present.
    """
    m = re.search(
        r"^## Content\s*\n(`{3,4})text\s*\n(.*?)\n\1",
        body, re.DOTALL | re.MULTILINE)
    return m.group(2).strip() if m else None


def split_tail(body):
    """Split body into (main, tail) where tail = `## Notes` + `## Related`.

    Returns the main part (everything before `## Notes`) and the tail (from
    `## Notes` to the end, inclusive). If no `## Notes` marker, tail is empty.
    """
    m = re.search(r"^## Notes\b", body, re.MULTILINE)
    if not m:
        return body, ""
    return body[: m.start()].rstrip(), body[m.start():].rstrip()


def convert(text):
    """Return (converted_text, converted_bool)."""
    frontmatter, body = parse_frontmatter(text)
    inner = extract_plugin_content(body)
    if inner is None:
        # Already canonical (or unknown format): leave untouched.
        return text, False

    main, tail = split_tail(body)
    # Rebuild the body: keep the `# <title>` heading from the plugin page,
    # then the canonical inner content, then the preserved tail.
    title_m = re.match(r"^(#\s+.+)$", main, re.MULTILINE)
    title_line = title_m.group(1) if title_m else ""
    rebuilt = title_line
    if rebuilt:
        rebuilt += "\n\n"
    rebuilt += inner
    if tail:
        rebuilt += "\n\n" + tail
    return frontmatter + rebuilt + "\n", True


def main():
    parser = argparse.ArgumentParser(description="Convert a plugin-format wiki page to the canonical schema")
    parser.add_argument("path", help="Path to the wiki source page")
    parser.add_argument("--dry-run", action="store_true", help="Do not write, only report")
    args = parser.parse_args()

    p = Path(args.path)
    if not p.exists():
        print(json.dumps({"ok": False, "path": str(p), "converted": False,
                          "error": f"File not found: {p}"}, ensure_ascii=False))
        sys.exit(1)

    try:
        text = p.read_text(encoding="utf-8")
    except Exception as e:
        print(json.dumps({"ok": False, "path": str(p), "converted": False,
                          "error": f"Cannot read: {e}"}, ensure_ascii=False))
        sys.exit(1)

    converted_text, converted = convert(text)
    if converted and not args.dry_run:
        p.write_text(converted_text, encoding="utf-8")

    print(json.dumps({"ok": True, "path": str(p), "converted": converted,
                      "error": None}, ensure_ascii=False))


if __name__ == "__main__":
    main()
