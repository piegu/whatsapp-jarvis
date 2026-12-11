#!/usr/bin/env python3
"""Digest summary collector (redesigned 2026-10-26, refactored 2026-10-27).

This script is a COLLECTOR only. It reads the existing 0-token snapshots
(calendar, e-mail, proactive context, memory), and composes a text-only model
prompt. The deterministic run_digest.py runner owns model invocation, TTS and
delivery. This script never sends anything.

Task types and their calendar scope:
  daily         -> only today's activities (strict filter)
  every_n_days  -> today + the next N-1 days
  weekly        -> Monday..Sunday of the current week (or next week if run on Sunday)
  monthly       -> today + the next 30 days
  custom        -> today + the next 7 days (safe default; user instructions override)
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

WORKSPACE = Path(__file__).resolve().parent.parent.parent
DIGEST_DIR = WORKSPACE / "system" / "digest"
ANTICIPATION_DIR = WORKSPACE / "system" / "anticipation"
TZ = ZoneInfo("UTC")
REGISTRY = DIGEST_DIR / "digest.json"


def resolve_user_language():
    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
        from resolve_user_language import resolve
        return str(resolve().get("user_default_language") or "en").lower().split("-")[0]
    except Exception:
        return "en"


def read_text(path, last=0):
    try:
        lines = [l for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        return []
    return lines[-last:] if last else lines


def strip_brackets(lines):
    return [l for l in lines if not l.strip().startswith("[") or not l.strip().endswith("]")]


def load_task(task_id):
    """Load one task from the registry (digest.json is a list of task objects)."""
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
        tasks = data if isinstance(data, list) else data.get("tasks", [])
        tid = int(task_id) if task_id else None
        for t in tasks:
            if t.get("id") == tid:
                return t
    except Exception:
        pass
    return {}


def filter_calendar_lines(lines, task_type, today, interval_days=1):
    """Keep only the calendar lines relevant to the task window.

    daily         -> only the TODAY block
    every_n_days  -> TODAY + the next N-1 days
    weekly        -> TODAY + TOMORROW + weekday blocks within the current week
    monthly       -> TODAY + the next 30 days
    custom        -> TODAY + the next 7 days
    """
    out = []
    in_block = False
    for line in lines:
        s = line.strip()
        m = re.match(r"^(TODAY|TOMORROW)\s+(\d{2}/\d{2}):", s)
        if m:
            label = m.group(1)
            if task_type == "daily":
                in_block = label == "TODAY"
            else:
                in_block = True
            if in_block:
                out.append(line)
            continue
        m = re.match(r"^(\w{3})\s+(\d{2}/\d{2}):", s)
        if m:
            if task_type == "daily":
                in_block = False
            else:
                try:
                    d = dt.datetime.strptime(m.group(2), "%d/%m").date().replace(year=today.year)
                except ValueError:
                    in_block = False
                    continue
                if task_type == "weekly":
                    week_start = today - dt.timedelta(days=today.weekday())
                    week_end = week_start + dt.timedelta(days=6)
                    in_block = week_start <= d <= week_end
                elif task_type == "every_n_days":
                    in_block = today <= d < today + dt.timedelta(days=interval_days)
                elif task_type == "monthly":
                    in_block = today <= d <= today + dt.timedelta(days=30)
                else:  # custom
                    in_block = today <= d <= today + dt.timedelta(days=7)
            if in_block:
                out.append(line)
            continue
        if in_block and s.startswith("- "):
            out.append(line)
            continue
        if in_block and not s:
            out.append(line)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-id", default="", help="Task id from the registry (digest.json)")
    ap.add_argument("--sections", default="", help="Override sections (comma list)")
    ap.add_argument("--instructions", default="", help="Override user instructions")
    ap.add_argument("--output", default="", help="Prompt output path (default: digest_prompt.txt)")
    ap.add_argument("--date", default="", help="Scheduled local date, YYYY-MM-DD (default: today)")
    args = ap.parse_args()

    task = load_task(args.task_id) if args.task_id else {}
    task_type = task.get("type", "daily")
    sections = args.sections or ",".join(task.get("sections", ["agenda", "emails", "anticipation"]))
    instructions = args.instructions or task.get("instructions", "")
    lang = resolve_user_language()
    if args.date:
        try:
            today = dt.date.fromisoformat(args.date)
        except ValueError:
            ap.error("--date must be a valid YYYY-MM-DD date")
    else:
        today = dt.date.today()
    interval_days = task.get("schedule", {}).get("interval_days", 2)

    parts = [
        f"DATE_TODAY={today.isoformat()} ({today.strftime('%A')})",
        f"USER_LANGUAGE_DEFAULT={lang}",
        f"USER_INSTRUCTIONS:\n{instructions or '(none)'}",
        f"SECTIONS_TO_INCLUDE={', '.join(s.strip() for s in sections.split(',') if s.strip())}",
        f"TASK_TYPE={task_type}",
        "",
    ]

    if "agenda" in sections:
        cal = strip_brackets(read_text(DIGEST_DIR / "calendar.txt"))
        cal = filter_calendar_lines(cal, task_type, today, interval_days)
        scope_map = {
            "daily": "today only",
            "every_n_days": f"today + the next {interval_days - 1} days",
            "weekly": "current week (Monday..Sunday)",
            "monthly": "today + the next 30 days",
            "custom": "today + the next 7 days",
        }
        scope = scope_map.get(task_type, "today only")
        parts.append(f"=== CALENDAR SNAPSHOT ({scope}) ===")
        parts.extend(cal if cal else ["(no calendar data)"])
        parts.append("")
    if "emails" in sections:
        em = strip_brackets(read_text(DIGEST_DIR / "email.txt"))
        parts.append("=== EMAIL SNAPSHOT ===")
        parts.extend(em if em else ["(no email data)"])
        parts.append("")
    if "context" in sections or "anticipation" in sections:
        # Prefer the direct anticipation product (context-report.md, written by
        # the anticipation cron and injected into Jarvis) over the generic
        # morning recap (digest.md). Fall back to digest.md, then web-watch.md.
        ant = read_text(ANTICIPATION_DIR / "context-report.md")
        if not ant:
            ant = read_text(ANTICIPATION_DIR / "digest.md")
        ww = read_text(ANTICIPATION_DIR / "web-watch.md")
        parts.append("=== USEFUL CONTEXT (weave naturally, never as a titled section) ===")
        parts.extend(ant if ant else (ww if ww else ["(no extra context)"]))
        parts.append("")
    if "memory" in sections:
        mem = read_text(WORKSPACE / "system" / "relations" / "contacts.md", last=40)
        parts.append("=== MEMORY / RELATIONS (context only) ===")
        parts.extend(mem if mem else ["(no memory data)"])
        parts.append("")

    scope_rules = {
        "daily": "Only today's activities matter. Do not include tomorrow or later days unless the user's custom instructions explicitly ask for them.",
        "every_n_days": f"Include today and the next {interval_days - 1} days. Do not include days outside this window.",
        "weekly": "Include the whole current week (Monday..Sunday). Do not include days outside this week.",
        "monthly": "Include today and the next 30 days. Do not include days outside this window.",
        "custom": "Include today and the next 7 days unless the user's custom instructions specify a different window.",
    }
    scope_rule = scope_rules.get(task_type, scope_rules["daily"])

    parts.append(
        "TASK: Write only the final user summary message in USER_LANGUAGE_DEFAULT, following "
        "USER_INSTRUCTIONS and including only the SECTIONS_TO_INCLUDE. "
        + scope_rule +
        " No system information, no internal names, no counters. "
        "Return only the message body, without a code fence or commentary. "
        "Do not call tools, send messages, create audio, or describe actions."
    )

    text = "\n".join(parts) + "\n"
    out = Path(args.output).expanduser() if args.output else DIGEST_DIR / "digest_prompt.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"[digest] prompt written: {out.name} ({len(text)} chars, lang={lang}, task={task_type})")


if __name__ == "__main__":
    main()
