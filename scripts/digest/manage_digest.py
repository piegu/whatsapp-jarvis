#!/usr/bin/env python3
"""Manage the digest summary tasks registry and their OpenClaw automations.

Subcommands (called by the whatsapp_digest sub-agent, delegated by Jarvis):
  list                          print all tasks as JSON
  show <id>                     print one task as JSON
  create --type daily|every_n_days|weekly|monthly|custom
          [--time HH:MM] [--interval-days N] [--day 0-6] [--day-of-month 1-31]
          [--cron "m h * * *"] [--tz IANA] [--instructions <text>]
          [--sections <csv>] [--audio on|off] [--channels whatsapp,email]
          [--label <text>]
  edit <id> [--time HH:MM] [--interval-days N] [--day 0-6] [--day-of-month 1-31]
          [--cron "m h * * *"] [--tz IANA] [--instructions <text>]
          [--sections <csv>] [--audio on|off] [--channels whatsapp,email]
          [--label <text>] [--enable|--disable]
  delete <id>                   remove task + automation
  sync <id>                     (re)create the OpenClaw automation from config

The registry is system/digest/digest.json (a list of task objects).
Each task has its own OpenClaw command automation. The deterministic runner
owns model invocation, TTS and WhatsApp delivery; the sub-agent only handles
conversational task management.

Task types:
  daily         every day at the given time(s)
  every_n_days  every N days at the given time
  weekly        once a week on the given weekday (0=Monday)
  monthly       once a month on the given day of month
  custom        raw cron expression in schedule.cron
"""
import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
REGISTRY = WORKSPACE / "system" / "digest" / "digest.json"
NODE = Path(os.environ.get("JARVIS_NODE24", shutil.which("node") or "node"))
DIST = Path(os.environ.get("OPENCLAW_DIST", ""))
DEFAULT_TZ = "UTC"
VALID_SECTIONS = ["agenda", "emails", "anticipation", "memory"]
VALID_TYPES = ["daily", "every_n_days", "weekly", "monthly", "custom"]
VALID_CHANNELS = ["whatsapp", "email"]
def _user_tel() -> str:
    """Owner WhatsApp number from instance.json (user_tel) — never hardcode."""
    import json as _json
    return str(_json.loads((WORKSPACE / "instance.json").read_text())["user_tel"]).strip()

WHATSAPP_TO = _user_tel()

DEFAULT_LABELS = {
    "daily": "Daily digest",
    "every_n_days": "Recurring digest",
    "weekly": "Weekly digest",
    "monthly": "Monthly digest",
    "custom": "Custom digest",
}

DEFAULT_INSTRUCTIONS = {
    "daily": "Daily digest: today's agenda only, important emails, useful points from yesterday's context.",
    "every_n_days": "Recurring digest: agenda for the next N days, important emails, useful points from recent context.",
    "weekly": "Weekly digest: agenda for the coming week (Monday to Sunday), important emails, useful points from recent context.",
    "monthly": "Monthly digest: agenda for the coming month, important emails, useful points from recent context.",
    "custom": "Custom digest: agenda for the relevant period, important emails, useful points from recent context.",
}


def load():
    if REGISTRY.exists():
        try:
            data = json.loads(REGISTRY.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return {"tasks": data}
            if isinstance(data, dict) and isinstance(data.get("tasks"), list):
                return data
        except Exception:
            pass
    return {"tasks": []}


def save(data):
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY.with_suffix(".tmp")
    tmp.write_text(json.dumps(data["tasks"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(REGISTRY)


def now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def next_id(tasks):
    ids = [t.get("id") for t in tasks if isinstance(t.get("id"), int)]
    return (max(ids) + 1) if ids else 1


def find_task(tasks, tid):
    try:
        tid = int(tid)
    except (ValueError, TypeError):
        return None
    for t in tasks:
        if t.get("id") == tid:
            return t
    return None


def oc(*args):
    cmd = [str(NODE), str(DIST), *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except Exception as e:
        return False, None, str(e)
    out = r.stdout.strip()
    try:
        return r.returncode == 0, json.loads(out), None
    except json.JSONDecodeError:
        return r.returncode == 0, out, (r.stderr.strip() or None)


def cron_from_schedule(task):
    """Build a cron expression from task type + schedule fields."""
    sched = task.get("schedule", {})
    stime = sched.get("time", "06:00")
    try:
        hh, mm = stime.split(":")
        hh, mm = int(hh), int(mm)
    except ValueError:
        hh, mm = 6, 0
    ttype = task.get("type", "daily")
    if ttype == "daily":
        return f"{mm} {hh} * * *"
    if ttype == "every_n_days":
        n = sched.get("interval_days", 2)
        return f"{mm} {hh} */{n} * *"
    if ttype == "weekly":
        day = sched.get("day", 0)
        return f"{mm} {hh} * * {day}"
    if ttype == "monthly":
        dom = sched.get("day_of_month", 1)
        return f"{mm} {hh} {dom} * *"
    if ttype == "custom":
        return sched.get("cron", f"{mm} {hh} * * *")
    return f"{mm} {hh} * * *"


def sync_automation(task):
    """Create or update the OpenClaw automation for one task."""
    if not task.get("enabled"):
        return True, "disabled: no automation created"
    aid = task.get("automation_id")
    cron = cron_from_schedule(task)
    sched = task.get("schedule", {})
    runner = [
        str(WORKSPACE / ".venv" / "bin" / "python3"),
        str(WORKSPACE / "scripts" / "digest" / "run_digest.py"),
        "--task-id", str(task["id"]),
    ]
    common = [
        "--name", f"digest-{task['id']}",
        "--cron", cron, "--tz", sched.get("tz", DEFAULT_TZ),
        "--command-argv", json.dumps(runner),
        "--command-cwd", str(WORKSPACE),
        "--timeout-seconds", "1200",
        "--no-deliver",
    ]
    if aid:
        ok, data, err = oc(
            "automations", "edit", aid, *common,
            "--clear-agent", "--clear-channel", "--clear-to", "--enable",
        )
    else:
        # New automations are enabled by default; add has no --enable option.
        ok, data, err = oc("automations", "add", *common)
    if not ok:
        return False, f"openclaw failed: {err}"
    new_id = aid or (data.get("id") if isinstance(data, dict) else None)
    task["automation_id"] = new_id
    return True, f"automation {'updated' if aid else 'created'} id={new_id}"


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("show"); p.add_argument("id")
    p = sub.add_parser("create")
    p.add_argument("--type", dest="ttype", choices=VALID_TYPES, required=True)
    p.add_argument("--time", default="06:00", help="HH:MM local time")
    p.add_argument("--interval-days", type=int, default=None, help="N for every_n_days")
    p.add_argument("--day", type=int, default=None, help="0-6 weekday for weekly (0=Monday)")
    p.add_argument("--day-of-month", type=int, default=None, help="1-31 for monthly")
    p.add_argument("--cron", default=None, help="raw cron for custom type")
    p.add_argument("--tz", default=DEFAULT_TZ, help="IANA timezone")
    p.add_argument("--instructions", default="")
    p.add_argument("--sections", default="agenda,emails,anticipation")
    p.add_argument("--audio", choices=["on", "off"], default="on")
    p.add_argument("--channels", default="whatsapp", help="comma list: whatsapp,email")
    p.add_argument("--label", default="")
    p = sub.add_parser("edit")
    p.add_argument("id")
    p.add_argument("--time", default=None)
    p.add_argument("--interval-days", type=int, default=None)
    p.add_argument("--day", type=int, default=None)
    p.add_argument("--day-of-month", type=int, default=None)
    p.add_argument("--cron", default=None)
    p.add_argument("--tz", default=None)
    p.add_argument("--instructions", default=None)
    p.add_argument("--sections", default=None)
    p.add_argument("--audio", choices=["on", "off"], default=None)
    p.add_argument("--channels", default=None)
    p.add_argument("--label", default=None)
    p.add_argument("--enable", action="store_true")
    p.add_argument("--disable", action="store_true")
    p = sub.add_parser("delete"); p.add_argument("id")
    p = sub.add_parser("sync"); p.add_argument("id")
    args = ap.parse_args()

    data = load()
    tasks = data["tasks"]

    if args.cmd == "list":
        print(json.dumps(data, ensure_ascii=False, indent=1)); return
    if args.cmd == "show":
        t = find_task(tasks, args.id)
        if t is None:
            print(f"error: no task with id {args.id}", file=sys.stderr); sys.exit(2)
        print(json.dumps(t, ensure_ascii=False, indent=1)); return

    if args.cmd == "create":
        sched = {"time": args.time, "tz": args.tz}
        if args.ttype == "every_n_days":
            sched["interval_days"] = args.interval_days or 2
        if args.ttype == "weekly":
            sched["day"] = args.day if args.day is not None else 0
        if args.ttype == "monthly":
            sched["day_of_month"] = args.day_of_month if args.day_of_month is not None else 1
        if args.ttype == "custom":
            sched["cron"] = args.cron or "0 6 * * *"
        chans = [c.strip() for c in args.channels.split(",") if c.strip() in VALID_CHANNELS] or ["whatsapp"]
        delivery = {"channel": chans[0], "to": WHATSAPP_TO if "whatsapp" in chans else ""}
        task = {
            "id": next_id(tasks),
            "type": args.ttype,
            "label": args.label or DEFAULT_LABELS[args.ttype],
            "enabled": True,
            "schedule": sched,
            "instructions": args.instructions or DEFAULT_INSTRUCTIONS[args.ttype],
            "sections": [s.strip() for s in args.sections.split(",") if s.strip() in VALID_SECTIONS],
            "audio": args.audio == "on",
            "delivery": delivery,
            "channels": chans,
            "automation_id": None,
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "history": [{"occurred_at": now_iso(), "action": "created", "by": "jarvis", "note": None}],
        }
        tasks.append(task)
        save(data)
        ok, msg = sync_automation(task)
        save(data)
        print(("OK: " if ok else "FAIL: ") + msg)
        sys.exit(0 if ok else 1)
        return

    t = find_task(tasks, args.id)
    if t is None:
        print(f"error: no task with id {args.id}", file=sys.stderr); sys.exit(2)

    if args.cmd == "edit":
        changed = False
        sched = t.setdefault("schedule", {})
        if args.time is not None:
            sched["time"] = args.time; changed = True
        if args.interval_days is not None:
            sched["interval_days"] = args.interval_days; changed = True
        if args.day is not None:
            sched["day"] = args.day; changed = True
        if args.day_of_month is not None:
            sched["day_of_month"] = args.day_of_month; changed = True
        if args.cron is not None:
            sched["cron"] = args.cron; changed = True
        if args.tz is not None:
            sched["tz"] = args.tz; changed = True
        if args.instructions is not None:
            t["instructions"] = args.instructions; changed = True
        if args.sections is not None:
            t["sections"] = [s.strip() for s in args.sections.split(",") if s.strip() in VALID_SECTIONS]; changed = True
        if args.audio is not None:
            t["audio"] = args.audio == "on"; changed = True
        if args.channels is not None:
            chans = [c.strip() for c in args.channels.split(",") if c.strip() in VALID_CHANNELS] or ["whatsapp"]
            t["channels"] = chans; changed = True
            t["delivery"] = {"channel": chans[0], "to": WHATSAPP_TO if "whatsapp" in chans else ""}
        if args.label is not None:
            t["label"] = args.label; changed = True
        if args.enable:
            t["enabled"] = True; changed = True
        if args.disable:
            t["enabled"] = False; changed = True
        if changed:
            t["updated_at"] = now_iso()
            t.setdefault("history", []).append({"occurred_at": now_iso(), "action": "edited", "by": "jarvis", "note": None})
            save(data)
            if args.time or args.interval_days or args.day is not None or args.day_of_month is not None or args.cron or args.tz or args.enable or args.disable:
                ok, msg = sync_automation(t)
                save(data)
                print(("OK: " if ok else "FAIL: ") + msg)
                sys.exit(0 if ok else 1)
                return
            print("OK: config saved")
        else:
            print("OK: nothing changed")
        return

    if args.cmd == "delete":
        aid = t.get("automation_id")
        if aid:
            oc("automations", "rm", aid)
        tasks.remove(t)
        save(data)
        print("removed"); return

    if args.cmd == "sync":
        ok, msg = sync_automation(t)
        save(data)
        print(("OK: " if ok else "FAIL: ") + msg)
        sys.exit(0 if ok else 1)
        return


if __name__ == "__main__":
    main()
