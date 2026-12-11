import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

WORKSPACE = Path(__file__).resolve().parent.parent.parent
USER_MD = WORKSPACE / "USER.md"


def fail(error, extra=None):
    payload = {"ok": False, "error": error}
    if extra:
        payload.update(extra)
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(1)


def read_user_timezone():
    try:
        content = USER_MD.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail(f"USER.md not found at {USER_MD}")
    match = re.search(r"\*\*Timezone:\*\*.*?`([A-Za-z0-9_+\-/]+)`", content, re.DOTALL)
    if not match:
        fail("No '**Timezone:** `IANA`' line found in USER.md")
    return match.group(1)


def parse_local_time(value, tz):
    value = value.strip()
    zone = ZoneInfo(tz)
    now = dt.datetime.now(zone)
    local = None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            local = dt.datetime.strptime(value, fmt).replace(tzinfo=zone)
            break
        except ValueError:
            continue
    if local is None:
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", value)
        if not match:
            fail(f"Cannot parse time: {value!r} (expected 'HH:MM' or 'YYYY-MM-DD HH:MM')")
        hh, mm = int(match.group(1)), int(match.group(2))
        if hh > 23 or mm > 59:
            fail(f"Invalid time: {value!r}")
        local = dt.datetime.combine(now.date(), dt.time(hh, mm), tzinfo=zone)
        if local <= now:
            local += dt.timedelta(days=1)
    if local <= now:
        fail(f"Time is in the past: {local.strftime('%Y-%m-%d %H:%M')} ({tz})")
    return local


def run_cli(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        fail(f"openclaw CLI failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def resolve_whatsapp_target():
    out = run_cli(["openclaw", "sessions", "list", "--agent", "whatsapp", "--json"])
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        fail("Cannot parse sessions list JSON")
    items = data.get("sessions", data) if isinstance(data, dict) else data
    candidates = []
    for item in items if isinstance(items, list) else []:
        key = item.get("key", "") if isinstance(item, dict) else ""
        if "whatsapp:direct:" not in key:
            continue
        number = key.rsplit(":", 1)[-1]
        recency = item.get("lastInteractionAt") or item.get("updatedAt") or 0
        candidates.append((recency, number))
    if not candidates:
        fail("No WhatsApp direct session found for agent 'whatsapp' — cannot resolve delivery target")
    candidates.sort(reverse=True)
    return candidates[0][1]


def main():
    parser = argparse.ArgumentParser(description="Create a one-shot WhatsApp reminder for the user.")
    parser.add_argument("--text", required=True, help="Reminder content (what the user must be told)")
    parser.add_argument("--at", help="Local time in the USER.md timezone: 'HH:MM' or 'YYYY-MM-DD HH:MM'")
    parser.add_argument("--cron", help="Recurring reminder: 5-field cron expression (uses USER.md timezone)")
    parser.add_argument("--name", help="Optional job name (default: reminder-<stamp>)")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be created without creating it")
    args = parser.parse_args()

    if not args.at and not args.cron:
        fail("Provide --at HH:MM (or 'YYYY-MM-DD HH:MM') or --cron")

    tz = read_user_timezone()
    target = resolve_whatsapp_target()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = args.name or f"reminder-{stamp}"

    if args.cron:
        schedule_args = ["--cron", args.cron]
        label = f"cron {args.cron} ({tz})"
        delete_args = []
    else:
        local = parse_local_time(args.at, tz)
        schedule_args = ["--at", local.strftime("%Y-%m-%dT%H:%M")]
        label = f"one-shot {local.strftime('%Y-%m-%d %H:%M')} ({tz})"
        delete_args = ["--delete-after-run"]

    message = (
        "[internal-turn]\n"
        f"Reminder scheduled by the user: {args.text}. "
        "Send this reminder to the user as a short, natural WhatsApp message.\n"
        "[/internal-turn]"
    )
    cli = [
        "openclaw", "automations", "add", name,
        *schedule_args,
        "--tz", tz,
        "--agent", "whatsapp",
        "--announce",
        "--channel", "whatsapp",
        "--to", target,
        "--message", message,
        "--description", f"Reminder for the user: {args.text}",
        *delete_args,
    ]

    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "name": name,
            "schedule": label,
            "timezone": tz,
            "text": args.text,
        }, ensure_ascii=False))
        return

    run_cli(cli)

    listing = run_cli(["openclaw", "automations", "list", "--json"])
    found = name in listing

    print(json.dumps({
        "ok": True,
        "created": found,
        "name": name,
        "schedule": label,
        "timezone": tz,
        "text": args.text,
    }, ensure_ascii=False))
    if not found:
        fail(f"Job {name} not found in automations list after creation")


if __name__ == "__main__":
    main()
