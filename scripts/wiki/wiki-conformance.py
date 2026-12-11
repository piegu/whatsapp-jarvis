#!/usr/bin/env python3
"""Wiki conformance: mechanical, deterministic rule enforcement + one report.

Design contract (single daily maintenance cycle, step 0):
  - This script is MECHANICAL (0 LLM tokens). It verifies and AUTO-CORRECTS
    only what is deterministic (filesystem + regex + accent normalization).
  - Everything that needs SEMANTIC JUDGEMENT (translating a French slug to the
    DEFAULT_LANGUAGE=en, fixing a bad description, re-extracting a polluted
    text block) is NOT auto-corrected here: it is flagged in the report for the
    whatsapp_wiki LLM to handle in the same maintenance cycle.
  - It produces ONE report: wiki/reports/conformance.md, plus a dated copy in
    logs/. This is the single conformance+maintenance report of the cycle.

Enforced rules (mechanical):
  1. Media live only under wiki/media/{inbound,outbound}/{images,docs,audios,videos}/
     or wiki/personal/secure/media/{inbound,outbound}/{images,docs,audios,videos}/.
     Any file placed directly under media/ or a wrong kind/ dir is flagged.
  2. No image files inside */docs/ (a .jpg/.png under docs/ is misclassified):
     auto-moved to the sibling */images/ dir when the move is unambiguous.
  3. 1:1 media<->source page: a media whose normalized stem matches a source
     page stem is renamed to that page name (like sync_media_names.py), and
     references across the wiki are updated. Media without a stem match are
     matched by their sourcePath reference (images and documents alike).
  4. Every source page's sourcePath (local-file) must point to an existing
     media file; every media file must be referenced by exactly one source page.
  5. Source page internal schema: must contain the canonical
     ## Description / ## Text Language / ## Extracted Text sections, with the
     extracted text wrapped in a ``` fence. No legacy `## Source` block.
  6. No prompt artifacts inside ## Extracted Text (e.g. "Based on the
     image provided", "### Visible Text (Verbatim)", "Relevant Context for the
     Calling Agent", "Overall Visual Context").
  7. DEFAULT_LANGUAGE slug check: a source page whose stem contains non-ASCII
     characters (accents, etc.) is not written in the DEFAULT_LANGUAGE and is
     flagged for the LLM (translation is semantic, not mechanical).
  8. Claims are REQUIRED on every concrete page (sources, entities, concepts,
     syntheses, personal recursively): compact 1-3 item `claims` frontmatter
     with text/status/confidence keys. Missing claims are auto-regenerated via
     generate_claims.process_page and reported; >3 or invalid claims are
     flagged for the LLM.

Idempotent and safe: never deletes files; uses rename/move only.
Usage:
    python3 scripts/wiki/wiki-conformance.py [--dry-run]
"""

import argparse
import re
import shutil
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_claims import process_page  # noqa: E402

WORKSPACE = Path(__file__).resolve().parent.parent.parent
WIKI = WORKSPACE / "wiki"
MEDIA = WIKI / "media"
SOURCES = WIKI / "sources"
SECURE_DIR = WIKI / "personal" / "secure"
SECURE_MEDIA = SECURE_DIR / "media"
REPORT = WIKI / "reports" / "conformance.md"
KINDS = ("images", "docs", "audios", "videos")
SIDES = ("inbound", "outbound")

# Concrete page roots that MUST carry compact auto claims (no zero-claim pages).
CONCRETE_ROOTS = ("sources", "entities", "concepts", "syntheses", "personal")

# Prompt artifacts that indicate a polluted extracted-text block (needs LLM re-extraction).
ARTIFACT_PATTERNS = [
    r"Based on the image provided",
    r"### Visible Text \(Verbatim\)",
    r"### Overall Visual Context",
    r"### Relevant Context for the Calling Agent",
    r"Here is a detailed description",
]

REQUIRED_SECTIONS = ["## Description", "## Text Language", "## Extracted Text"]

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff"}


def norm(stem):
    nfkd = unicodedata.normalize("NFKD", stem)
    ascii_s = "".join(c for c in nfkd if not unicodedata.combining(c))
    ascii_s = ascii_s.lower()
    ascii_s = re.sub(r"[^a-z0-9]+", "-", ascii_s)
    return re.sub(r"-{2,}", "-", ascii_s).strip("-")


def has_non_ascii(stem):
    return any(ord(c) > 127 for c in stem)


def media_files():
    out = []
    for root in (MEDIA, SECURE_MEDIA):
        if not root.is_dir():
            continue
        for side in SIDES:
            base = root / side
            if not base.is_dir():
                continue
            for kind in KINDS:
                d = base / kind
                if d.is_dir():
                    for f in sorted(d.iterdir()):
                        if f.is_file():
                            out.append(f)
    return out


def all_wiki_md():
    for p in sorted(WIKI.rglob("*.md")):
        if "reports" in p.parts or ".openclaw-wiki" in p.parts:
            continue
        yield p


def source_pages():
    pages = []
    for root in (SOURCES, SECURE_DIR):
        if not root.is_dir():
            continue
        for p in sorted(root.glob("*.md")):
            if p.name == "index.md":
                continue
            pages.append(p)
    return pages


def source_path_of(page):
    text = page.read_text(encoding="utf-8")
    m = re.search(r"^sourcePath:\s*(.+)$", text, re.MULTILINE)
    return m.group(1).strip().strip('"') if m else None


def source_type_of(page):
    text = page.read_text(encoding="utf-8")
    m = re.search(r"^sourceType:\s*(.+)$", text, re.MULTILINE)
    return m.group(1).strip().strip('"') if m else None


def page_has_artifact(text):
    return any(re.search(p, text, re.IGNORECASE) for p in ARTIFACT_PATTERNS)


def section_present(text, header):
    return f"\n{header}\n" in text or text.startswith(header + "\n")


def content_block(text):
    m = re.search(
        r"^## Extracted Text\s*\n```\s*\n(.*?)\n```",
        text, re.DOTALL | re.MULTILINE)
    return m.group(1).strip() if m and m.group(1).strip() else None


def update_media_refs(old_stem, ext, new_stem, dry_run):
    """Rewrite references to a renamed media file, preserving path prefixes.

    Replaces both the bare filename and any `media/<side>/<kind>/<old><ext>`
    (with or without a leading `../`) by the same path with the new stem, so a
    `sourcePath: media/outbound/docs/<old>.pdf` stays
    `media/outbound/docs/<new>.pdf` instead of losing its directory prefix.
    """
    old_file = f"{old_stem}{ext}"
    new_file = f"{new_stem}{ext}"
    count = 0
    for p in all_wiki_md():
        try:
            c = p.read_text(encoding="utf-8")
        except Exception:
            continue
        o = c
        # 1) prefixed references: media/<side>/<kind>/<old><ext> and ../media/...
        for side in SIDES:
            for kind in KINDS:
                for prefix in (f"media/{side}/{kind}/", f"../media/{side}/{kind}/",
                              f"personal/secure/media/{side}/{kind}/",
                              f"../personal/secure/media/{side}/{kind}/"):
                    c = c.replace(prefix + old_file, prefix + new_file)
        # 2) bare references: <old><ext> (fallback, e.g. `- Original file:` line)
        c = c.replace(old_file, new_file)
        if c != o:
            if not dry_run:
                p.write_text(c, encoding="utf-8")
            count += 1
    return count


def concrete_pages():
    """All concrete pages (not index/report media) that require claims frontmatter."""
    for root in CONCRETE_ROOTS:
        base = WIKI / root
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.md")):
            if p.name == "index.md":
                continue
            if ".openclaw-wiki" in p.parts:
                continue
            yield p

def _claims_of(md_text):
    """Return claims list from frontmatter, or None if invalid."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", md_text, re.DOTALL)
    if not m:
        return None
    try:
        import yaml
        data = yaml.safe_load(m.group(1)) or {}
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return data.get("claims")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Report only; no changes.")
    args = parser.parse_args()
    dry = args.dry_run
    issues = []          # list of (severity, category, file, message)
    auto_actions = []    # list of human-readable auto-correct actions performed

    def flag(sev, cat, path, msg):
        issues.append((sev, cat, str(path), msg))

    # ---------- Rule 1 & 2: media location & images-in-docs ----------
    for root in (MEDIA, SECURE_MEDIA):
        if not root.is_dir():
            continue
        for side in SIDES:
            base = root / side
            if not base.is_dir():
                flag("error", "structure", base, "missing side dir")
                continue
            for kind in KINDS:
                d = base / kind
                if not d.is_dir():
                    flag("warn", "structure", d, "missing kind dir")
                    continue
            for f in sorted(base.iterdir()):
                if f.is_file():
                    flag("error", "structure", f, "media file placed directly under side dir (not in images/docs/audios/videos/)")
        # images inside docs/
        for side in SIDES:
            docs = root / side / "docs"
            if not docs.is_dir():
                continue
            for f in sorted(docs.iterdir()):
                if f.is_file() and f.suffix.lower() in IMAGE_EXTS:
                    target = root / side / "images" / f.name
                    if target.exists():
                        flag("error", "image-in-docs", f, "image in docs/ but target already exists in images/")
                    else:
                        auto_actions.append(f"moved image out of docs/: {f} -> {target}")
                        if not dry:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(f), str(target))

    # ---------- Rule 3: 1:1 media<->page rename ----------
    # A media file must be named after the source page that references it.
    # Match by sourcePath (the authoritative link), with a fallback to the
    # normalized-stem match (legacy naming). The sourcePath match covers media
    # whose raw name is a timestamp slug (image-2026-...jpg) that can never
    # equal the page stem after normalization.
    pages = source_pages()
    page_stem = {norm(p.stem): p.stem for p in pages}
    media = media_files()
    for m in media:
        stem = m.stem
        n = norm(stem)
        target = page_stem.get(n)
        if not target or target == stem:
            # No normalized-stem match: try the sourcePath reference.
            for p in pages:
                sp = source_path_of(p)
                if sp and Path(sp).name == m.name:
                    target = p.stem
                    break
        if not target or target == stem:
            continue
        new_path = m.with_name(f"{target}{m.suffix}")
        if new_path.exists():
            continue
        auto_actions.append(f"renamed media to match source page: {m.name} -> {new_path.name}")
        if not dry:
            nref = update_media_refs(stem, m.suffix, target, dry)
            auto_actions.append(f"  (updated {nref} wiki reference file(s))")
            m.rename(new_path)

    # ---------- Rules 4-7: page-level checks ----------
    media_map = {}  # resolved media file path -> set of referencing pages
    for p in pages:
        text = p.read_text(encoding="utf-8")
        sp = source_path_of(p)
        # Rule 5: schema
        for sec in REQUIRED_SECTIONS:
            if not section_present(text, sec):
                flag("error", "schema", p, f"missing section {sec}")
        # Rule 5c: no legacy '## Source' block
        if "## Source" in text:
            flag("error", "schema", p, "legacy '## Source' block present (should be removed)")
        # Rule 5d: '## Extracted Text' content must be fenced
        if not content_block(text):
            flag("error", "schema", p, "'## Extracted Text' content must be wrapped in a ``` fence")
        # Rule 6: artifacts
        if page_has_artifact(text):
            flag("error", "artifact", p, "prompt artifact found in extracted text (needs LLM re-extraction)")
        # Rule 7: DEFAULT_LANGUAGE slug
        if has_non_ascii(p.stem):
            flag("warn", "slug", p, "non-ASCII stem (not DEFAULT_LANGUAGE=en) — needs LLM translation")

        # Rule 4w: sourceType web requires an absolute http(s) sourcePath
        if source_type_of(p) == "web":
            if not (sp or "").startswith(("http://", "https://")):
                flag("error", "sourcepath", p, "sourceType web requires an absolute http(s) sourcePath")
        # Rule 4a: sourcePath resolves to an existing media file
        if sp:
            if sp.startswith(("http://", "https://", "/tmp/", "/home/")):
                # external/local-non-media source paths are out of scope (docs 2nd pass)
                continue
            cand = (WIKI / sp).resolve()
            if not cand.is_file():
                flag("error", "sourcepath", p, f"sourcePath missing: {sp}")
            else:
                media_map.setdefault(str(cand), set()).add(p.name)

    # Rule 4b: every media file referenced by exactly one source page
    for m in media:
        refs = media_map.get(str(m.resolve()), set())
        if not refs:
            flag("warn", "orphan-media", m, "media file not referenced by any source page")
        elif len(refs) > 1:
            flag("error", "dup-media", m, f"media referenced by multiple pages: {sorted(refs)}")

    # ---------- Rule 8: claims on every concrete page ----------
    for p in concrete_pages():
        t2 = p.read_text(encoding="utf-8")
        claims = _claims_of(t2)
        if not (isinstance(claims, list) and claims):
            if dry:
                flag("error", "claims", p, "missing or empty claims frontmatter (would be regenerated)")
                continue
            res = process_page(p)
            if res.get("ok"):
                auto_actions.append(f"regenerated claims (missing/invalid): {p}")
            else:
                flag("error", "claims", p, f"missing claims and regeneration failed: {res.get('error')}")
            continue
        if len(claims) > 3:
            flag("error", "claims", p, f"too many claims ({len(claims)} > 3) — needs LLM judgement")
            continue
        for c in claims:
            if not (isinstance(c, dict) and set(("text", "status", "confidence")) <= set(c.keys())):
                flag("error", "claims", p, f"claim missing text/status/confidence keys: {sorted(c.keys()) if isinstance(c, dict) else c}")
                break

    # ---------- Write the single report ----------
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = []
    lines.append("---")
    lines.append("pageType: report")
    lines.append("id: report.conformance")
    lines.append("title: Wiki Conformance Report")
    lines.append("status: active")
    lines.append("---")
    lines.append("")
    lines.append("# Wiki Conformance Report")
    lines.append("")
    lines.append(f"- Generated: `{ts}`")
    lines.append(f"- Mode: `{'dry-run' if dry else 'auto-correct'}`")
    lines.append(f"- Sources scanned: `{len(pages)}`")
    lines.append(f"- Media scanned: `{len(media)}`")
    lines.append(f"- Auto-correct actions: `{len(auto_actions)}`")
    lines.append(f"- Issues: `{len(issues)}` (errors: `{sum(1 for i in issues if i[0]=='error')}`, warnings: `{sum(1 for i in issues if i[0]=='warn')}`)")
    lines.append("")
    if auto_actions:
        lines.append("## Auto-corrected (mechanical)")
        lines.append("")
        for a in auto_actions:
            lines.append(f"- {a}")
        lines.append("")
    if issues:
        lines.append("## Issues requiring LLM judgement")
        lines.append("")
        for sev, cat, f, msg in issues:
            lines.append(f"- **[{sev}]** `{cat}` — `{f}`: {msg}")
        lines.append("")
        lines.append("> Items above need the `whatsapp_wiki` agent's semantic judgement "
                     "(translation to DEFAULT_LANGUAGE, description rewrite, or re-extraction). "
                     "Mechanical-only items are already handled by this script.")
    else:
        lines.append("## Result")
        lines.append("")
        lines.append("No issues found. The wiki conforms to the mechanical rules.")
    body = "\n".join(lines) + "\n"
    if not dry:
        REPORT.write_text(body, encoding="utf-8")
        logdir = WORKSPACE / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        dated = logdir / f"wiki-conformance-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.md"
        dated.write_text(body, encoding="utf-8")
        print(f"report: {REPORT}")
        print(f"dated copy: {dated}")
    else:
        print("dry-run — report NOT written")

    print(f"summary: pages={len(pages)} media={len(media)} "
          f"auto_actions={len(auto_actions)} issues={len(issues)}")
    for a in auto_actions:
        print(f"  AUTO: {a}")
    for sev, cat, f, msg in issues:
        print(f"  [{sev}] {cat}: {f} — {msg}")
    sys.exit(0 if not any(i[0] == "error" for i in issues) else 2)


if __name__ == "__main__":
    main()
