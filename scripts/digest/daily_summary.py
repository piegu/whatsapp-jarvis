#!/usr/bin/env python3
"""Digest summary collector (redesigned 2026-10-26).

This script is a COLLECTOR only. It reads the existing 0-token snapshots
(calendar, e-mail, proactive context, memory), composes the full user prompt for the
whatsapp_digest sub-agent (data + user instructions + language), and writes it
to system/digest/daily_prompt.txt. It never sends anything.

The sub-agent (spawned by the OpenClaw automation) reads that prompt, writes the
final message in the user's language, sends it on WhatsApp, and renders the
audio with the local Piper TTS.

Task types:
  daily  -> only today's activities (strict filter)
  weekly -> Monday..Sunday of the current week (or next week if run on Sunday)
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

WORKSPACE = Path(__file__).resolve().parent.parent.parent
OPENCLAW_HOME = Path(os.environ.get("OPENCLAW_HOME", Path.home() / ".openclaw"))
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


def filter_system_info_lines(lines):
    """Drop any anticipation/context line that narrates Jarvis's own
    infrastructure (disk, storage, cleanup offers, tokens, costs, internal
    errors). Pure code barrier: such content never reaches the digest prompt,
    regardless of what the anticipation agent wrote (2026-11-14)."""
    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "outtake"))
        from system_info_guard import COMPILED
    except Exception:
        return lines
    out = []
    for line in lines:
        if any(rx.search(line) for rx in COMPILED):
            continue
        out.append(line)
    return out


def load_task(task_id):
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else data.get("tasks", [])
        for t in items:
            if t.get("id") == task_id:
                return t
    except Exception:
        pass
    return {}


def filter_calendar_lines(lines, task_type, today):
    """Keep only the calendar lines relevant to the task window.

    daily  -> only the TODAY block
    weekly -> TODAY + TOMORROW + weekday blocks within the current week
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
                # weekday block: keep if within the current week (Mon..Sun)
                try:
                    d = dt.datetime.strptime(m.group(2), "%d/%m").date().replace(year=today.year)
                except ValueError:
                    in_block = False
                    continue
                week_start = today - dt.timedelta(days=today.weekday())
                week_end = week_start + dt.timedelta(days=6)
                in_block = week_start <= d <= week_end
            if in_block:
                out.append(line)
            continue
        if in_block and s.startswith("- "):
            out.append(line)
            continue
        if in_block and not s:
            out.append(line)
    return out





def _automations_cost_section():
    """Yesterday's OpenRouter spend for the Jarvis key (0-token API call)."""
    import json, urllib.request, datetime
    try:
        cfg = json.load(open(OPENCLAW_HOME / 'openclaw.json'))
        key = cfg['models']['providers']['openrouter']['apiKey']
        req = urllib.request.Request("https://openrouter.ai/api/v1/key",
                                     headers={"Authorization": f"Bearer {key}"})
        resp = urllib.request.urlopen(req, timeout=10)
        data = json.loads(resp.read())['data']
        daily = data.get('usage_daily', 0)
        weekly = data.get('usage_weekly', 0)
        monthly = data.get('usage_monthly', 0)
        return (f"=== OPENROUTER COST (Jarvis key) ===\n"
                f"Yesterday: ${daily:.4f}\n"
                f"This week: ${weekly:.4f}\n"
                f"This month: ${monthly:.4f}\n")
    except Exception as e:
        return f"=== OPENROUTER COST (Jarvis key) ===\nIndisponible: {e}\n"

def _google_token_section():
    """Google OAuth token status from the guard log (last 24 h), 0-token."""
    from pathlib import Path
    import time as _t
    log = WORKSPACE / 'scripts/ops/google_token_guard.log'
    try:
        cutoff = _t.time() - 86400
        lines = []
        for line in log.read_text(encoding='utf-8').splitlines()[-200:]:
            try:
                ts = _t.mktime(_t.strptime(line[1:20], '%Y-%m-%dT%H:%M:%S'))
            except (ValueError, IndexError):
                continue
            if ts >= cutoff:
                lines.append(line)
        alerts = [l for l in lines if 'ALERT' in l]
        refreshed = [l for l in lines if 'REFRESHED' in l]
        ok = [l for l in lines if l.startswith('[') and 'OK: token valid' in l]
        out = "=== GOOGLE TOKEN (24h) ===\n"
        if alerts:
            out += "\n".join(alerts[-3:]) + "\n"
        if refreshed:
            out += "\n".join(refreshed[-2:]) + "\n"
        if not alerts and not refreshed:
            out += "Token valid, no incidents in the last 24 h.\n"
        return out + "\n"
    except OSError:
        return "=== GOOGLE TOKEN (24h) ===\nNo guard log.\n\n"


def _infra_health_section():
    """Compact system-health snapshot for the daily digest (2026-11-18).

    Built from a live quick system_check run (gateway, services, ports,
    disk, RAM+swap, crons, caches, purge-adjacent checks) plus the daily
    restart result of the morning. Formatted as user-facing bullet lines:
    no internal jargon beyond service names, no costs, no internal errors
    narration beyond the one-line status per item.
    """
    import subprocess, shutil, json as _json
    from pathlib import Path as _P
    lines = ["=== SYSTEM HEALTH (auto) ==="]
    def svc(unit, scope="--user"):
        cmd = ["systemctl"] + ([scope] if scope else []) + ["is-active", unit]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return (r.stdout or "").strip()
    gw = svc("openclaw-gateway")
    lines.append(f"- Gateway OpenClaw: {'OK' if gw == 'active' else 'EN PANNE (' + gw + ')'}")
    for unit in ("intent-server", "run-watchdog", "webvault"):
        st = svc(unit, scope="")
        if st != "active":
            st2 = svc(unit)
            if st2 == "active":
                continue
            lines.append(f"- {unit}: EN PANNE ({st})")
    for name, url in (("searxng", "http://127.0.0.1:8888/"),
                      ("search-cache", "http://127.0.0.1:8889/"),
                      ("webvault", "http://127.0.0.1:8787/healthz")):
        try:
            import urllib.request
            urllib.request.urlopen(url, timeout=5)
        except Exception:
            lines.append(f"- {name}: injoignable")
    mem = {}
    for l in _P("/proc/meminfo").read_text().splitlines():
        k, _, v = l.partition(":")
        mem[k] = int(v.split()[0])
    ram_free = (mem["MemAvailable"] + mem["SwapFree"]) / 1024 / 1024
    lines.append(f"- RAM disponible: {ram_free:.1f} Go (RAM+swap)")
    # Swap health: browser processes can be OOM-killed when the
    # fstab swapfile was not active. Surface it in the morning digest.
    try:
        sw = subprocess.run(["swapon", "--show", "--noheadings"], capture_output=True, text=True, timeout=10).stdout
        swap_rows = [l for l in sw.splitlines() if l.strip()]
        if swap_rows:
            total_bytes = 0
            for l in swap_rows:
                parts = l.split()
                if len(parts) < 3:
                    continue
                size = parts[2]
                mult = {"G": 1024**3, "M": 1024**2, "K": 1024, "T": 1024**4}
                if size[-1].upper() in mult and size[:-1].replace(".", "", 1).isdigit():
                    total_bytes += float(size[:-1]) * mult[size[-1].upper()]
                elif size.isdigit():
                    total_bytes += int(size) * 1024  # raw KB column
            lines.append(f"- Swap: actif ({total_bytes / 1024**3:.0f} Go)")
        else:
            lines.append("- Swap: INACTIF (mémoire de secours absente — correction automatique en cours par la surveillance)")
    except Exception:
        pass
    for mount in ("/", str(WORKSPACE)):
        if mount != "/" and Path(mount).anchor == "/":
            continue
        u = shutil.disk_usage(mount)
        lines.append(f"- Disque {mount}: {int(100 * u.used / u.total)}% utilisé")
    # digest-1 cron health (2026-11-18)
    try:
        out = subprocess.run(["openclaw", "cron", "list"], capture_output=True, text=True, timeout=20)
        for row in out.stdout.splitlines():
            if "digest-1" in row:
                lines.append("- Cron rapport matinal: " + ("OK" if " ok" in row.lower() else "ERREUR"))
                break
    except Exception:
        pass
    if _P("/tmp/openclaw").is_dir():
        lines.append("- Données volatiles sous /tmp: /tmp/openclaw (à purger)")
    try:
        log = WORKSPACE / "logs/system-check.log"
        recent = log.read_text(encoding="utf-8").splitlines()[-20:]
        fails = [l for l in recent if "FAIL" in l and ("cache" in l.lower() or "purge" in l.lower())]
        if fails:
            lines.append("- Nettoyage/caches: " + fails[-1].split("FAIL: ", 1)[-1][:80])
    except Exception:
        pass
    # Daily restart of the morning (05:00) — result from the job state.
    import glob as _glob
    restart_lines = []
    try:
        out = subprocess.run(
            ["journalctl", "--user", "-u", "openclaw-gateway-restart-job", "--since", "today", "--no-pager"],
            capture_output=True, text=True, timeout=15).stdout
        if "Finished" in out or "Deactivated successfully" in out:
            restart_lines.append("redémarrage quotidien 05:00: OK")
        elif "Failed" in out:
            restart_lines.append("redémarrage quotidien 05:00: ÉCHEC")
    except Exception:
        pass
    if restart_lines:
        lines.append("- " + restart_lines[0])
    lines.append("")
    return "\n".join(lines)


def _watchdog_section():
    """Cron-watchdog events from the last 24 h (auto-heal actions, incidents)."""
    from pathlib import Path
    import time as _t
    log = WORKSPACE / 'system/logs/cron_watchdog.log'
    try:
        cutoff = _t.time() - 86400
        lines = []
        for line in log.read_text(encoding='utf-8').splitlines()[-200:]:
            try:
                ts = _t.mktime(_t.strptime(line[1:20], '%Y-%m-%dT%H:%M:%S'))
            except (ValueError, IndexError):
                continue
            if ts >= cutoff:
                lines.append(line)
        if not lines:
            return "=== WATCHDOG (24h) ===\nNo events.\n"
        incidents = [l for l in lines if 'STALE' in l or 'UNREADABLE' in l or 'EMPTY' in l]
        fixes = [l for l in lines if 'FIXED' in l or 'GATEWAY_RESTART' in l]
        out = "=== WATCHDOG (24h) ===\n"
        if incidents:
            out += "\n".join(incidents[-5:]) + "\n"
        if fixes:
            out += "\n".join(fixes[-5:]) + "\n"
        if not incidents and not fixes:
            out += "All critical cron jobs healthy.\n"
        return out + "\n"
    except OSError:
        return "=== WATCHDOG (24h) ===\nNo events.\n"


def _heartbeat_errors_section():
    """Count cron/heartbeat errors over the last 24h for the daily report."""
    import sqlite3, time
    try:
        c = sqlite3.connect(OPENCLAW_HOME / 'state/openclaw.sqlite')
        now = time.time() * 1000
        rows = c.execute(
            "select agent_id, status, error_text from cron_run_receipts "
            "where started_at_ms > ?", (now - 86400_000,)).fetchall()
        errs = [r for r in rows if r[1] == 'error']
        if not errs:
            return "=== HEARTBEAT ERRORS (24h) ===\nAucune erreur.\n"
        from collections import Counter
        by_agent = Counter(r[0] for r in errs)
        lines = [f"{a}: {n}" for a, n in by_agent.most_common()]
        return "=== HEARTBEAT ERRORS (24h) ===\n%d erreurs\n" % len(errs) + "\n".join(lines) + "\n"
    except Exception as e:
        return "=== HEARTBEAT ERRORS (24h) ===\nIndisponible: %s\n" % e


MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "janvier": 1, "fevrier": 2, "février": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6,
    "juillet": 7, "aout": 8, "août": 8, "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12, "décembre": 12,
}


def _parse_personal_date(text):
    """Extract a (month, day) tuple from a profile line, or None."""
    s = text.lower()
    m = re.search(r"(\d{1,2})\s+([a-zéûôàè]+)", s)
    if m and m.group(2).rstrip(".,;") in MONTHS:
        return (MONTHS[m.group(2).rstrip(".,;")], int(m.group(1)))
    m = re.search(r"([a-zéûôàè]+)\s+(\d{1,2})", s)
    if m and m.group(1).rstrip(".,;") in MONTHS:
        return (MONTHS[m.group(1).rstrip(".,;")], int(m.group(2)))
    m = re.search(r"(\d{1,2})/(\d{1,2})", s)
    if m:
        return (int(m.group(2)), int(m.group(1)))  # DD/MM
    return None


def _personal_dates_section(today):
    """Birthday/anniversary lines from USER.md + user-knowledge.md matching today/tomorrow."""
    hits = []
    for rel in ("USER.md", "system/user_profile/user-knowledge.md"):
        try:
            lines = (WORKSPACE / rel).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if not re.search(r"birthday|anniversar|anniversaire", line, re.I):
                continue
            d = _parse_personal_date(line)
            if not d:
                continue
            month, day = d
            for offset, label in ((0, "today"), (1, "tomorrow")):
                target = today + dt.timedelta(days=offset)
                if (target.month, target.day) == (month, day):
                    entry = f"- User birthday: {target.strftime('%d/%m')} ({label})"
                    if entry not in hits:
                        hits.append(entry)
    if not hits:
        return ""
    return "=== PERSONAL DATES ===\n" + "\n".join(hits) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-id", default="", help="Task id from the registry (daily_summary.json)")
    ap.add_argument("--sections", default="", help="Override sections (comma list)")
    ap.add_argument("--instructions", default="", help="Override user instructions")
    args = ap.parse_args()

    task = load_task(args.task_id) if args.task_id else {}
    task_type = task.get("type", "daily")
    sections = args.sections or ",".join(task.get("sections", ["agenda", "emails", "anticipation", "personal_dates"]))
    instructions = args.instructions or task.get("instructions", "")
    lang = resolve_user_language()
    today = dt.date.today()

    parts = [
        f"DATE_TODAY={today.isoformat()} ({today.strftime('%A')})",
        f"USER_LANGUAGE={lang}",
        f"USER_INSTRUCTIONS:\n{instructions or '(none)'}",
        f"SECTIONS_TO_INCLUDE={', '.join(s.strip() for s in sections.split(',') if s.strip())}",
        f"TASK_TYPE={task_type}",
        "",
    ]

    if "agenda" in sections:
        cal = strip_brackets(read_text(DIGEST_DIR / "calendar.txt"))
        cal = filter_calendar_lines(cal, task_type, today)
        scope = "today only" if task_type == "daily" else "current week (Monday..Sunday)"
        parts.append(f"=== CALENDAR SNAPSHOT ({scope}) ===")
        parts.extend(cal if cal else ["(no calendar data)"])
        parts.append("")
    if "emails" in sections:
        em = strip_brackets(read_text(DIGEST_DIR / "email.txt"))
        parts.append("=== EMAIL SNAPSHOT ===")
        parts.extend(em if em else ["(no email data)"])
        parts.append("")
    if "context" in sections or "anticipation" in sections:
        ant = filter_system_info_lines(read_text(ANTICIPATION_DIR / "digest.md"))
        ww = read_text(ANTICIPATION_DIR / "web-watch.md")
        parts.append("=== USEFUL CONTEXT (weave naturally, never as a titled section) ===")
        parts.extend(ant if ant else (ww if ww else ["(no extra context)"]))
        parts.append("")
    if "personal_dates" in sections:
        pd = _personal_dates_section(today)
        if pd:
            parts.append(pd)
            parts.append("")
    if "infra" in sections:
        parts.append(_infra_health_section())
    if "memory" in sections:
        mem = read_text(WORKSPACE / "system" / "relations" / "contacts.md", last=40)
        parts.append("=== MEMORY / RELATIONS (context only) ===")
        parts.extend(mem if mem else ["(no memory data)"])
        parts.append("")

    if task_type == "daily":
        scope_rule = "Only today's activities matter. Do not include tomorrow or later days unless the user's custom instructions explicitly ask for them."
    else:
        scope_rule = "Include the whole current week (Monday..Sunday). Do not include days outside this week."

    parts.append(
        "TASK: Write the user's summary message in USER_LANGUAGE, following "
        "USER_INSTRUCTIONS and including only the SECTIONS_TO_INCLUDE. "
        + scope_rule +
        (" Summarize the SYSTEM HEALTH section as a single compact bullet list in USER_LANGUAGE (per-item status, one line each). "
           if "infra" in sections else
           " No system information, no internal names, no counters. ") +
        "Then send it on WhatsApp to the DELIVERY_TO number via the message tool, "
        "and if AUDIO=on also generate and send the audio version."
    )

    # 2026-11-14: the four internal sections (OpenRouter cost, heartbeat
    # errors, watchdog, Google token) are NO LONGER injected into the
    # user-facing digest prompt. They are back-office data; the digest agent
    # kept weaving them into WhatsApp messages despite the "no system
    # information" instruction. They remain available to internal ops via
    # their own logs; the user-facing prompt contains only user-relevant data.
    text = "\n".join(parts) + "\n"
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    out = DIGEST_DIR / "daily_prompt.txt"
    out.write_text(text, encoding="utf-8")
    print(f"[daily_summary] prompt written: {out.name} ({len(text)} chars, lang={lang}, task={task_type})")


if __name__ == "__main__":
    main()
