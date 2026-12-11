#!/usr/bin/env python3
"""Recipe store for Jarvis web automation.

A recipe is a saved, repeatable web procedure (login + clicks + waits +
verification) that Jarvis can replay on a schedule. Recipes contain NO secrets:
they reference a credentials handle that points into the encrypted vault.

Layout:
  <workspace>/system/processes/recipes.json   recipe store (clear metadata only)

CLI:
  recipe.py save --name <name> --site <site> --url <url> [--vault-handle <handle>] [--steps <json>] [--schedule <cron>] [--tz <tz>]
  recipe.py list
  recipe.py get --id <n>
  recipe.py delete --id <n>
  recipe.py set-schedule --id <n> --schedule <cron> [--tz <tz>]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

RECIPES_DIR = Path(__file__).resolve().parent.parent.parent / "system" / "processes"
RECIPES_FILE = RECIPES_DIR / "recipes.json"


def _load() -> list:
    try:
        return json.loads(RECIPES_FILE.read_text())
    except Exception:
        return []


def _save(data: list) -> None:
    RECIPES_DIR.mkdir(parents=True, exist_ok=True)
    RECIPES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _find(data: list, rid: int):
    for r in data:
        if r["id"] == rid:
            return r
    return None


def cmd_save(args) -> None:
    data = _load()
    steps = json.loads(args.steps) if args.steps else []
    rid = max((r["id"] for r in data), default=0) + 1
    recipe = {
        "id": rid,
        "id_process": args.id_process,
        "name": args.name,
        "site": {"name": args.site, "url": args.url},
        "vault_handle": args.vault_handle,
        "steps": steps,
        "schedule": {"expr": args.schedule, "tz": args.tz},
        "created_at": _now(),
        "updated_at": _now(),
    }
    data.append(recipe)
    _save(data)
    print(json.dumps({"saved": rid, "id_process": args.id_process, "updated_at": recipe["updated_at"]}, ensure_ascii=False))


def cmd_list(args) -> None:
    data = _load()
    out = []
    for r in data:
        out.append({
            "id": r["id"],
            "id_process": r.get("id_process"),
            "name": r.get("name"),
            "site": r.get("site", {}).get("name"),
            "url": r.get("site", {}).get("url"),
            "vault_handle": r.get("vault_handle"),
            "schedule": r.get("schedule"),
            "steps": len(r.get("steps", [])),
            "updated_at": r.get("updated_at"),
        })
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_get(args) -> None:
    data = _load()
    r = _find(data, args.id)
    if r is None:
        raise SystemExit(f"No recipe with id {args.id}.")
    print(json.dumps(r, ensure_ascii=False, indent=2))


def cmd_delete(args) -> None:
    data = _load()
    r = _find(data, args.id)
    if r is None:
        raise SystemExit(f"No recipe with id {args.id}.")
    data.remove(r)
    _save(data)
    print(json.dumps({"deleted": args.id}, ensure_ascii=False))


def cmd_set_schedule(args) -> None:
    data = _load()
    r = _find(data, args.id)
    if r is None:
        raise SystemExit(f"No recipe with id {args.id}.")
    r["schedule"] = {"expr": args.schedule, "tz": args.tz or r.get("schedule", {}).get("tz")}
    r["updated_at"] = _now()
    _save(data)
    print(json.dumps({"id": args.id, "schedule": r["schedule"]}, ensure_ascii=False))


def main() -> None:
    p = argparse.ArgumentParser(description="Jarvis web recipe store")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("save")
    ps.add_argument("--name", required=True)
    ps.add_argument("--site", required=True)
    ps.add_argument("--url", required=True)
    ps.add_argument("--id-process", type=int, required=True)
    ps.add_argument("--vault-handle")
    ps.add_argument("--steps", default="[]")
    ps.add_argument("--schedule")
    ps.add_argument("--tz", default="UTC")
    ps.set_defaults(fn=cmd_save)

    pl = sub.add_parser("list")
    pl.set_defaults(fn=cmd_list)

    pg = sub.add_parser("get")
    pg.add_argument("--id", type=int, required=True)
    pg.set_defaults(fn=cmd_get)

    pd = sub.add_parser("delete")
    pd.add_argument("--id", type=int, required=True)
    pd.set_defaults(fn=cmd_delete)

    pss = sub.add_parser("set-schedule")
    pss.add_argument("--id", type=int, required=True)
    pss.add_argument("--schedule", required=True)
    pss.add_argument("--tz", default="UTC")
    pss.set_defaults(fn=cmd_set_schedule)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
