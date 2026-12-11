#!/usr/bin/env python3
"""Resolve the user's WhatsApp number from instance.json (user_tel).

Single source of truth for the owner's phone number across the whole system.
Scripts must never hardcode the number: read it from here so a deployment on
another VM with another user works by changing instance.json only.

Usage:
    python3 resolve_user_tel.py            -> prints the number (E.164)
    python3 resolve_user_tel.py --json     -> {"user_tel": "..."}
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
INSTANCE_JSON = WORKSPACE / "instance.json"


def resolve_user_tel() -> str:
    data = json.loads(INSTANCE_JSON.read_text(encoding="utf-8"))
    tel = str(data.get("user_tel", "")).strip()
    if not tel:
        raise SystemExit("instance.json: missing 'user_tel'")
    return tel


if __name__ == "__main__":
    tel = resolve_user_tel()
    if "--json" in sys.argv[1:]:
        print(json.dumps({"user_tel": tel}))
    else:
        print(tel)
