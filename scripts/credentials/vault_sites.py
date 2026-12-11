#!/usr/bin/env python3
"""Generate agents/whatsapp_web/VAULT_SITES.md from the encrypted vault.

Public metadata only (handle, site, login_url, updated_at) — never
secrets. Called automatically by vault.py after every set/delete, and by a
daily systemd timer as a safety net.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "agents" / "whatsapp_web" / "VAULT_SITES.md"
VAULT = ROOT / "scripts" / "credentials" / "vault.py"


def main() -> None:
    result = subprocess.run(
        [sys.executable, str(VAULT), "list"],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(result.stdout)
    entries = data.get("entries", [])
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        "# Vault sites (auto-generated — do not edit)",
        "",
        f"<!-- regenerated {now} by scripts/credentials/vault_sites.py -->",
        "",
        "Sites with stored credentials available for login-first access.",
        "Use the handle with `scripts/browser/stealth_fetch.py --login`.",
        "The runner uses `login_url` VERBATIM. Never guess a login URL.",
        "",
        "| handle | site | aliases | home_url | login_url | search_url | updated |",
        "|---|---|---|---|---|---|---|",
    ]
    for e in entries:
        aliases = ", ".join(e.get("aliases") or []) or "(none)"
        lines.append(
            f"| {e.get('handle')} | {e.get('site')} | {aliases} | {e.get('home_url')} "
            f"| {e.get('login_url')} | {e.get('search_url') or '(none)'} | {e.get('updated_at')} |"
        )
    if not entries:
        lines.append("| (none) | | | | | | |")
    lines.append("")
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {OUT} ({len(entries)} entries)")


if __name__ == "__main__":
    main()
