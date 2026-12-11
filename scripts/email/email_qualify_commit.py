# -*- coding: utf-8 -*-
"""Email qualifier commit: 0-token helper marking intake records as qualified.

Reads system/email/qualified.log (written by the whatsapp_email batch after it
successfully qualified emails and wrote qualified.md) and marks each processed
message id as done in qualified_state.json. This is the ONLY place that marks
records done, so a failed/crashed batch never loses emails: they simply
re-surface on the next run.

Deterministic, no LLM.
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
STATE_FILE = WORKSPACE / "system" / "email" / "qualified_state.json"
LOG_FILE = WORKSPACE / "system" / "email" / "qualified.log"


def main():
    if not LOG_FILE.exists():
        print("NO_LOG")
        return 0

    ids = []
    for line in LOG_FILE.read_text().splitlines():
        if not line.strip():
            continue
        parts = line.split(",")
        if len(parts) >= 2:
            ids.append(parts[1].strip())

    if not ids:
        print("NO_IDS")
        return 0

    state = {}
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text())
        except Exception:
            state = {}
    done = set(state.get("done", []))
    done |= set(ids)
    state["done"] = sorted(done)
    STATE_FILE.write_text(json.dumps(state, indent=2))
    print(f"COMMITTED={len(ids)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
