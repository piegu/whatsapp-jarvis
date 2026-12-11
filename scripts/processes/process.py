#!/usr/bin/env python3
"""Process state manager for web automation processes.

All LLM/sub-agent interactions with processes.json go through this script
to guarantee schema correctness and auto-increment ids.

Usage:
  process.py add --name <name> --site <name> --url <url> --description <desc> [--vault-handle <h>] [--notes <n>]
  process.py get --id <n>
  process.py list [--status <status>]
  process.py update --id <n> [--name] [--site] [--url] [--description] [--vault-handle] [--status] [--notes]
  process.py set-step --id <n> --step <credentials|recipe_saved|test_run|cron_created> --value <true|false|done|pending|failed>
  process.py set-cron --id <n> --cron-job-name <str> --cron-expr <expr> --cron-tz <tz>
  process.py delete --id <n>
"""
import json, sys, argparse, os
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
PROCESSES_FILE = WORKSPACE / "system" / "processes" / "processes.json"
VALID_STEPS = {"credentials", "recipe_saved", "test_run", "cron_created"}
VALID_STATUSES = {"draft", "credentials_saved", "recipe_saved", "test_passed", "active", "paused", "deleted"}

def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def load():
    if not os.path.exists(PROCESSES_FILE):
        return []
    with open(PROCESSES_FILE) as f:
        return json.load(f)

def save(data):
    os.makedirs(os.path.dirname(PROCESSES_FILE), exist_ok=True)
    with open(PROCESSES_FILE, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def find(data, pid):
    for p in data:
        if p["id"] == pid:
            return p
    return None

def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")

    p_add = sub.add_parser("add")
    p_add.add_argument("--name", required=True)
    p_add.add_argument("--site", required=True)
    p_add.add_argument("--url", required=True)
    p_add.add_argument("--description", required=True)
    p_add.add_argument("--vault-handle", default=None)
    p_add.add_argument("--notes", default="")

    p_get = sub.add_parser("get")
    p_get.add_argument("--id", type=int, required=True)

    p_list = sub.add_parser("list")
    p_list.add_argument("--status", default=None)

    p_update = sub.add_parser("update")
    p_update.add_argument("--id", type=int, required=True)
    p_update.add_argument("--name", default=None)
    p_update.add_argument("--site", default=None)
    p_update.add_argument("--url", default=None)
    p_update.add_argument("--description", default=None)
    p_update.add_argument("--vault-handle", default=None)
    p_update.add_argument("--status", default=None)
    p_update.add_argument("--notes", default=None)

    p_step = sub.add_parser("set-step")
    p_step.add_argument("--id", type=int, required=True)
    p_step.add_argument("--step", required=True, choices=sorted(VALID_STEPS))
    p_step.add_argument("--value", required=True)

    p_cron = sub.add_parser("set-cron")
    p_cron.add_argument("--id", type=int, required=True)
    p_cron.add_argument("--cron-job-name", required=True)
    p_cron.add_argument("--cron-expr", required=True)
    p_cron.add_argument("--cron-tz", required=True)

    p_del = sub.add_parser("delete")
    p_del.add_argument("--id", type=int, required=True)

    args = parser.parse_args()
    data = load()

    if args.command == "add":
        pid = max((p["id"] for p in data), default=0) + 1
        entry = {
            "id": pid,
            "name": args.name,
            "description": args.description,
            "status": "draft",
            "site": {"name": args.site, "url": args.url},
            "vault_handle": args.vault_handle or args.name,
            "cron": {"job_name": None, "expr": None, "tz": None},
            "progress": {"credentials": False, "recipe_saved": False, "test_run": False, "cron_created": False},
            "notes": args.notes,
            "created_at": now_utc(),
            "updated_at": now_utc(),
        }
        data.append(entry)
        save(data)
        print(json.dumps({"ok": True, "id": pid}))
        return

    if args.command == "get":
        p = find(data, args.id)
        print(json.dumps(p, indent=2, ensure_ascii=False) if p else json.dumps({"error": "not found"}))
        return

    if args.command == "list":
        result = [p for p in data if args.status is None or p["status"] == args.status]
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    p = find(data, args.id)
    if not p:
        print(json.dumps({"error": "not found", "id": args.id}))
        sys.exit(1)

    if args.command == "update":
        for key in ("name", "site", "description", "vault_handle", "status", "notes"):
            val = getattr(args, key.replace("-", "_"), None)
            if val is not None:
                if key == "status" and val not in VALID_STATUSES:
                    print(json.dumps({"error": f"invalid status, must be one of {sorted(VALID_STATUSES)}"}))
                    sys.exit(1)
                if key == "site":
                    p.setdefault("site", {})["url"] = val
                else:
                    p[key] = val
        p["updated_at"] = now_utc()
        save(data)
        print(json.dumps({"ok": True, "id": p["id"]}))
        return

    if args.command == "set-step":
        if args.step not in VALID_STEPS:
            print(json.dumps({"error": f"invalid step, must be one of {sorted(VALID_STEPS)}"}))
            sys.exit(1)
        val = args.value.lower()
        if val not in ("true", "false", "done", "pending", "failed"):
            print(json.dumps({"error": "value must be true/false/done/pending/failed"}))
            sys.exit(1)
        p["progress"][args.step] = val
        p["updated_at"] = now_utc()
        save(data)
        print(json.dumps({"ok": True, "id": p["id"], "step": args.step, "value": val}))
        return

    if args.command == "set-cron":
        p["cron"] = {"job_name": args.cron_job_name, "expr": args.cron_expr, "tz": args.cron_tz}
        p["updated_at"] = now_utc()
        save(data)
        print(json.dumps({"ok": True, "id": p["id"], "cron_job_name": args.cron_job_name}))
        return

    if args.command == "delete":
        data.remove(p)
        save(data)
        print(json.dumps({"ok": True, "deleted": args.id}))
        return

if __name__ == "__main__":
    main()
