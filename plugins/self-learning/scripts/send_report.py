#!/usr/bin/env python3
"""Send the nightly self-learning report by email as HTML with a plain-text
fallback. Attachments (the other nightly reports) are listed at the end of
the body because the platform transport has no attachment support here.

Sends through the shared platform transport (scripts/lib/platform_email.py)
to instance.json.report_email. The sender is the VM account's platform
e-mail, not a personal Gmail account. NEVER sends to WhatsApp.
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(WORKSPACE / ".venv" / "lib" / "python3.12" / "site-packages"))

REPORT_DIR = WORKSPACE / "system" / "self-learning" / "reports"


def load_instance():
    try:
        return json.loads((WORKSPACE / "instance.json").read_text())
    except Exception:
        return {}


def nightly_attachments(date: str) -> list[Path]:
    """Collect the other reports written during the night for `date`.

    Returns existing files only. The self-learning report itself is the email
    body and is NOT attached.
    """
    day = datetime.date.fromisoformat(date)
    candidates: list[Path] = []

    # Dated wiki-conformance copy produced by the 04:00 wiki-maintenance run.
    candidates.append(WORKSPACE / "logs" / f"wiki-conformance-{date}.md")

    # Current wiki reports rewritten each night by wiki-maintenance (04:00).
    for name in ("conformance.md", "lint.md", "provenance-coverage.md"):
        candidates.append(WORKSPACE / "wiki" / "reports" / name)

    # User-profile draft produced by the 06:00 user-profile run.
    candidates.append(WORKSPACE / "user_profile" / "user-update-draft.md")

    # Keep only files that exist AND were written on the report night (or the
    # following morning), so stale static reports are not attached.
    out: list[Path] = []
    for p in candidates:
        if not p.exists():
            continue
        mtime = datetime.date.fromtimestamp(p.stat().st_mtime)
        if mtime == day or mtime == day + datetime.timedelta(days=1):
            out.append(p)
    return out


# Minimal HTML escaping (keeps the report readable even inside code spans).
_HTML_ESCAPES = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})


# Lightweight Markdown -> HTML for the nightly report. We could pull in the
# `markdown` package (present in the venv), but the report is generated with a
# controlled subset (headings, bullet lists, **bold**, `code`); a small, local
# renderer keeps the output stable and avoids depending on the renderer's
# opinionated output.
def _markdown_to_html(md: str) -> str:
    import re as _re

    lines = md.splitlines()
    out: list[str] = []
    in_list = False
    for line in lines:
        if line.startswith("### "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h3>{_re.sub(r'\\*\\*|`', '', line[4:])}</h3>")
            continue
        if line.startswith("## "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h2>{_re.sub(r'\\*\\*|`', '', line[3:])}</h2>")
            continue
        if line.startswith("# "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h1>{_re.sub(r'\\*\\*|`', '', line[2:])}</h1>")
            continue
        stripped = line.strip()
        if stripped.startswith("> "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<blockquote>{_inline(stripped[2:])}</blockquote>")
            continue
        if stripped.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(stripped[2:])}</li>")
            continue
        if not stripped:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append("")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        out.append(f"<p>{_inline(stripped)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _inline(text: str) -> str:
    import re as _re

    # Escape raw HTML first so a literal tag in the report is not interpreted.
    text = _re.sub(r"`([^`]*)`", lambda m: f"<code>{m.group(1).translate(_HTML_ESCAPES)}</code>", text)
    text = _re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    return _re.sub(r"([*_])", r"\1", text)


def _render_html_body(body: str, attachments: list[Path]) -> str:
    html = _markdown_to_html(body)
    if attachments:
        items = "\n".join(
            f"<li><code>{p.relative_to(WORKSPACE)}</code></li>" for p in attachments
        )
        html = (
            f"{html}<h2>Attachments (workspace-relative paths)</h2><ul>\n{items}\n</ul>"
        )
    return (
        "<html><body style='font-family: sans-serif; max-width: 720px; margin: 0 auto; "
        "padding: 12px; line-height: 1.5; color: #1a1a1a;'>"
        + html
        + "</body></html>"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="report date YYYY-MM-DD (default yesterday)")
    ap.add_argument("--subject", default="Jarvis Self-learning — Nightly Report")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="send even if already sent (marker exists)")
    args = ap.parse_args()

    inst = load_instance()
    to_email = inst.get("report_email")
    if not to_email:
        print("ERR report_email not set in instance.json", file=sys.stderr)
        sys.exit(2)

    date = args.date or (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    report = REPORT_DIR / f"{date}.md"
    if not report.exists():
        print(f"ERR report not found: {report}", file=sys.stderr)
        sys.exit(1)

    # Sent-marker: prevent duplicate sends for the same report date.
    sent_marker = REPORT_DIR / f".sent-{date}"
    if sent_marker.exists() and not args.force:
        print(f"SKIP: report {date} already sent (marker {sent_marker.name})")
        return 0

    body = report.read_text()

    attachments = nightly_attachments(date)
    subject = f"{args.subject} ({date})"

    if args.dry_run:
        print(f"DRY-RUN: would send report {report.name} to {to_email} via platform sendEmail (HTML + text)")
        print(f"  attachments ({len(attachments)}):")
        for p in attachments:
            print(f"    - {p.relative_to(WORKSPACE)}")
        return 0

    sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
    from platform_email import html_to_text, send_platform_email

    html_body = _render_html_body(body, attachments)
    text_body = html_to_text(html_body)
    rc = send_platform_email(subject, html_body, to_email, html=True, text_body=text_body)
    if rc != 0:
        print("ERR platform sendEmail failed", file=sys.stderr)
        return 1
    sent_marker.write_text(datetime.datetime.now(datetime.timezone.utc).isoformat() + "\n")
    print(f"Sent report {report.name} to {to_email} via platform sendEmail (HTML + text)")
    print(f"  attachments ({len(attachments)}):")
    for p in attachments:
        print(f"    - {p.relative_to(WORKSPACE)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
