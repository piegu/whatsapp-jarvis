# -*- coding: utf-8 -*-
"""Mark open promises done (manual/edge cases) and re-inject open context.

Subcommands:
  done <id-or-key>        Mark a promise done (by message_id or exact key).
  done --all-open         Mark every open promise done (cleanup).
  reinject                Print a one-line [OPEN PROMISES] + last notes block
                          for context injection (used by the watcher plugin).
  list [--open]           List promises (default: open only).
"""
import argparse
import json
import signal
import sys

signal.signal(signal.SIGPIPE, signal.SIG_DFL)
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
WATCHER = WORKSPACE / "system" / "watcher"
PROMISES = WATCHER / "promises.jsonl"
BEHAVIOR = WATCHER / "behavior-notes.md"

NOTES_LIMIT = 3  # Full history stays on disk; only recent guidance enters each prompt.


def read():
    if not PROMISES.exists():
        return []
    return [json.loads(l) for l in PROMISES.read_text(encoding="utf-8").splitlines() if l.strip()]


def write(rows):
    PROMISES.parent.mkdir(parents=True, exist_ok=True)
    PROMISES.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def reinject_block():
    """Return the context block to prepend the root agent's next turn."""
    from datetime import datetime, timezone
    rows = read()
    # Only high-confidence, actionable commitments enter context: promise_*
    # categories (forward-looking), confirmed by the bekko classifier (>=0.75, not needs_llm),
    # and deduplicated by normalized text so repeats don't pile up.
    import unicodedata
    seen_text = set()
    open_promises = []
    for r in rows:
        if r.get("status") != "open" or r.get("needs_llm"):
            continue
        if not r.get("category", "").startswith("promise_"):
            continue
        norm = "".join(ch.lower() for ch in r.get("text", "")
                       if ch.isalnum() or ch.isspace())
        if not norm or norm in seen_text:
            continue
        seen_text.add(norm)
        open_promises.append(r)
    # Cap the injected promise list (avoid context bloat).
    shown = open_promises[-8:]
    lines = []
    if shown:
        lines.append("[OPEN PROMISES]")
        for i, p in enumerate(shown, 1):
            lines.append(f"{i}. ({p.get('category','?')}) {p.get('text','')}")
        lines.append("[/OPEN PROMISES]")
    # Behavioral notes: last NOTES_LIMIT dated entries.
    if BEHAVIOR.exists():
        notes = [l for l in BEHAVIOR.read_text(encoding="utf-8").splitlines() if l.strip().startswith("- ")]
        if notes:
            lines.append("[BEHAVIOR NOTES]")
            for n in notes[-NOTES_LIMIT:]:
                lines.append(n)
            lines.append("[/BEHAVIOR NOTES]")
    if not lines:
        return None
    return "[system-context]\n" + "\n".join(lines) + "\n[/system-context]"


def main():
    ap = argparse.ArgumentParser(description="Watcher promise utilities.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("done", help="Mark promise(s) done.")
    d.add_argument("id_or_key", nargs="?", help="message_id or exact key")
    d.add_argument("--all-open", action="store_true", help="Mark all open done.")

    l = sub.add_parser("list", help="List promises.")
    l.add_argument("--open", action="store_true", help="Open only (default).")

    r = sub.add_parser("reinject", help="Print context block.")
    args = ap.parse_args()

    if args.cmd == "reinject":
        block = reinject_block()
        print(block if block else "")
        return 0

    rows = read()

    if args.cmd == "done":
        if args.all_open:
            changed = 0
            for r in rows:
                if r.get("status") == "open":
                    r["status"] = "done"
                    r["completed_at"] = _now()
                    changed += 1
            write(rows)
            print(json.dumps({"done": changed}))
            return 0
        if not args.id_or_key:
            print(json.dumps({"error": "provide id_or_key or --all-open"}))
            return 1
        key = args.id_or_key
        changed = 0
        for r in rows:
            if r.get("status") == "open" and (r.get("key") == key or r.get("message_id") == key):
                r["status"] = "done"
                r["completed_at"] = _now()
                changed += 1
        write(rows)
        print(json.dumps({"done": changed}))
        return 0

    if args.cmd == "list":
        items = [r for r in rows if r.get("status") == "open"] if (args.open or True) else rows
        for p in items:
            print(f"[{p.get('status')}] {p.get('created_at','')} {p.get('category','?'):20s} {p.get('text','')[:70]}  ({p.get('message_id','')})")
        return 0

    return 0


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    sys.exit(main())
