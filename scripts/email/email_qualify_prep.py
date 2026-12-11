# -*- coding: utf-8 -*-
"""Email qualifier prep: 0-token helper for the LLM batch.

Reads the intake records that have NOT yet been qualified (tracked in
system/email/qualified_state.json by message id) and prints a compact prompt
context for the whatsapp_email batch automation. The LLM then reads full
bodies via MCP for the important ones and writes qualified.md (reply proposals only, no drafts).

Deterministic, no LLM. Keeps the batch cheap by only surfacing new items.
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
INTAKE_DIR = WORKSPACE / "system" / "email" / "intake"
STATE_FILE = WORKSPACE / "system" / "email" / "qualified_state.json"
MAX_ITEMS = 15


def main():
    state = {}
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text())
        except Exception:
            state = {}
    done = set(state.get("done", []))

    new_items = []
    for f in sorted(INTAKE_DIR.glob("*.jsonl")):
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec["id"] in done:
                continue
            new_items.append(rec)

    if not new_items:
        print("NO_NEW_EMAILS")
        return 0

    # Cap to keep the batch bounded.
    new_items = new_items[:MAX_ITEMS]
    print(f"NEW_EMAILS={len(new_items)}")
    for rec in new_items:
        print(json.dumps({
            "id": rec["id"],
            "from": rec.get("from", ""),
            "subject": rec.get("subject", ""),
            "snippet": rec.get("snippet", ""),
            "internal_date": rec.get("internal_date", 0),
        }, ensure_ascii=False))

    # NOTE: we do NOT mark ids done here. The batch marks them done only after
    # it has successfully qualified them and written qualified.log (via
    # email_qualify_commit.py). If the batch crashes, the records simply
    # re-surface on the next run instead of being lost.
    return 0


if __name__ == "__main__":
    sys.exit(main())
