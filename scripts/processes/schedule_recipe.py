#!/usr/bin/env python3
"""Create/update the OpenClaw cron that replays a saved recipe on a schedule.

Runs the recipe replay engine (`replay.py`) as a 0-token OpenClaw cron
`--command` job with `--announce`, so the result is delivered to WhatsApp
without any LLM tokens.

The cron command is:
  <python> <replay.py> <recipe_id> --cdp-port 18800
with delivery announce -> whatsapp:<to>.

Usage:
  schedule_recipe.py <recipe_id> --cron <expr> [--tz <tz>] [--to <e164>] \
      [--python <path>] [--cdp-port 18800]
  schedule_recipe.py <recipe_id> --show
  schedule_recipe.py <recipe_id> --remove
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
REPLAY = WORKSPACE / "scripts" / "processes" / "replay.py"
DEFAULT_PYTHON = os.environ.get("JARVIS_PYTHON", str(WORKSPACE / ".venv" / "bin" / "python3"))
DEFAULT_TZ = "UTC"
CDP_DEFAULT = 18800


def _default_to() -> str:
    """Resolve the user's WhatsApp E.164 number from USER.md at runtime.

    Keeps the code cloneable: no hardcoded user data. USER.md is the single
    source of truth for the user's contact details (see USER.md "Identity &
    contact"). Falls back to an explicit --to if USER.md is missing/unparseable.
    """
    user_md = WORKSPACE / "USER.md"
    try:
        text = user_md.read_text()
    except OSError:
        return ""
    m = re.search(r"WhatsApp:\s*\+?([\d\s\-()]+)", text)
    if not m:
        return ""
    digits = re.sub(r"\D", "", m.group(1))
    return "+" + digits if digits else ""


def _openclaw() -> str:
    return os.environ.get("JARVIS_OPENCLAW", shutil.which("openclaw") or "openclaw")


def _run(args: list) -> str:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(args)}\n{proc.stderr}")
    return proc.stdout


def _job_name(recipe_id: int) -> str:
    return f"recipe-replay-{recipe_id}"


def _find_job(recipe_id: int) -> str | None:
    """Return the cron id for a recipe job, or None.

    Matches on the internal job name (`recipe-replay-<id>`) via `cron list
    --json`, which is more robust than parsing the human-readable table.
    """
    out = _run([_openclaw(), "cron", "list", "--json"])
    try:
        jobs = json.loads(out).get("jobs", [])
    except Exception:
        return None
    for job in jobs:
        if job.get("name") == _job_name(recipe_id):
            return job.get("id")
    return None


def cmd_schedule(args) -> None:
    job_name = _job_name(args.recipe_id)
    existing = _find_job(args.recipe_id)
    cmd = f"{args.python} {REPLAY} {args.recipe_id} --cdp-port {args.cdp_port}"
    base = [
        _openclaw(), "cron", "add",
        "--cron", args.cron,
        "--tz", args.tz,
        "--name", job_name,
        "--display-name", f"Recipe replay: {args.recipe_id}",
        "--command", cmd,
        "--command-cwd", str(WORKSPACE),
        "--announce",
        "--channel", "whatsapp",
        "--to", args.to,
        "--description", f"Replays saved web recipe '{args.recipe_id}' on schedule.",
    ]
    # Always pass --declaration-key so re-adding with the same name is
    # idempotent (updates the existing job instead of creating a duplicate).
    base += ["--declaration-key", job_name]
    _run(base)
    action = "updated" if existing else "scheduled"
    print(json.dumps({action: args.recipe_id, "cron": args.cron, "tz": args.tz,
                      "to": args.to, "job": job_name}))


def cmd_remove(args) -> None:
    existing = _find_job(args.recipe_id)
    if existing is None:
        print(json.dumps({"removed": args.recipe_id, "job": None}))
        return
    _run([_openclaw(), "cron", "rm", existing])
    print(json.dumps({"removed": args.recipe_id, "job": existing}))


def cmd_show(args) -> None:
    existing = _find_job(args.recipe_id)
    if existing is None:
        print(json.dumps({"recipe": args.recipe_id, "job": None}))
        return
    out = _run([_openclaw(), "cron", "show", existing])
    print(out)


def main() -> None:
    p = argparse.ArgumentParser(description="Schedule a Jarvis web recipe replay")
    p.add_argument("recipe_id", type=int)
    p.add_argument("--cron", help="cron expression (5-field), e.g. '0 6 * * 4'")
    p.add_argument("--tz", default=DEFAULT_TZ)
    p.add_argument("--to", default=_default_to(),
                   help="WhatsApp E.164 destination (default: from USER.md)")
    p.add_argument("--python", default=DEFAULT_PYTHON)
    p.add_argument("--cdp-port", type=int, default=CDP_DEFAULT)
    p.add_argument("--remove", action="store_true", help="remove the scheduled job")
    p.add_argument("--show", action="store_true", help="show the scheduled job")
    args = p.parse_args()

    if args.remove:
        cmd_remove(args)
    elif args.show:
        cmd_show(args)
    elif args.cron:
        cmd_schedule(args)
    else:
        p.error("provide --cron <expr>, or --show / --remove")


if __name__ == "__main__":
    main()
