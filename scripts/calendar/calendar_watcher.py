#!/usr/bin/env python3
"""
calendar_watcher.py — 0-token Google Calendar watcher for Jarvis.

Reads the user's Google Calendar (primary) via the existing OAuth token and
emits WhatsApp alerts for upcoming events. Designed to run every 5 minutes as
an OpenClaw automation with `--command` (no LLM tokens).

Alert windows (per event, in the user's timezone):
  - "day-before": once, the day before the event (18:00 local).
  - "30min-before": once, 30 minutes before the event start.

Deduplication: a local state file records which (event_id, window) pairs have
already been notified, so the same event is not re-alerted every 5 minutes.

Single-owner design (2026-10-08):
  - The vendored mcp-google server is the ONLY writer of tokens.json. It
    reloads the token from disk on every call, refreshes on 401, and persists
    via setupTokenRefresh().
  - The google-token-refresh plugin is the live-call safety net.
  - This watcher is READ-ONLY. It never refreshes and never writes tokens.json.
    Refreshing from here was part of the root cause of the recurring Google
    breakage: multiple writers raced each other and rotated the refresh_token.
  - If the token is expired, this watcher fails loudly (NO_REPLY + local log)
    and lets the MCP server / plugin refresh on the next live call.

Output contract for OpenClaw `--command`:
  - Prints a WhatsApp alert line (delivered via --announce) when there is
    something to notify.
  - Prints NO_REPLY (silently suppressed) when there is nothing to notify.
"""

import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

WORKSPACE = Path(__file__).resolve().parent.parent.parent
TOKEN_FILE = Path.home() / ".config/google-calendar-mcp/tokens.json"
CLIENT_SECRET = WORKSPACE / "credentials" / "client_secret.json"
STATE_FILE = WORKSPACE / "scripts" / "calendar" / "watcher_state.json"
TZ = "UTC"
DAY_BEFORE_HOUR = 18  # local hour for the "day before" alert
LEAD_MINUTES = 30  # minutes before start for the "30min-before" alert
LOOKAHEAD_DAYS = 7  # how far ahead to scan for day-before alerts


def resolve_user_language():
    """User default language via the single source of truth (0 tokens)."""
    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
        from resolve_user_language import resolve
        return str(resolve().get("user_default_language") or "en").lower().split("-")[0]
    except Exception:
        return "en"


# Alert strings per user default language; fallback en.
ALERT_STRINGS = {
    "fr": {
        "tomorrow": "Demain",
        "reminder": "Rappel",
        "starts_at": "commence à",
        "on": "le",
        "at": "à",
    },
    "pt": {
        "tomorrow": "Amanhã",
        "reminder": "Lembrete",
        "starts_at": "começa às",
        "on": "em",
        "at": "às",
    },
    "es": {
        "tomorrow": "Mañana",
        "reminder": "Recordatorio",
        "starts_at": "empieza a las",
        "on": "el",
        "at": "a las",
    },
    "de": {
        "tomorrow": "Morgen",
        "reminder": "Erinnerung",
        "starts_at": "beginnt um",
        "on": "am",
        "at": "um",
    },
    "it": {
        "tomorrow": "Domani",
        "reminder": "Promemoria",
        "starts_at": "inizia alle",
        "on": "il",
        "at": "alle",
    },
    "nl": {
        "tomorrow": "Morgen",
        "reminder": "Herinnering",
        "starts_at": "begint om",
        "on": "op",
        "at": "om",
    },
    "ja": {
        "tomorrow": "明日",
        "reminder": "リマインダー",
        "starts_at": "開始",
        "on": "",
        "at": "",
    },
    "zh": {
        "tomorrow": "明天",
        "reminder": "提醒",
        "starts_at": "开始",
        "on": "",
        "at": "",
    },
    "ar": {
        "tomorrow": "غدا",
        "reminder": "تذكير",
        "starts_at": "يبدأ في",
        "on": "يوم",
        "at": "في",
    },
    "ko": {
        "tomorrow": "내일",
        "reminder": "알림",
        "starts_at": "시작",
        "on": "",
        "at": "",
    },
    "ru": {
        "tomorrow": "Завтра",
        "reminder": "Напоминание",
        "starts_at": "начинается в",
        "on": "",
        "at": "в",
    },
    "en": {
        "tomorrow": "Tomorrow",
        "reminder": "Reminder",
        "starts_at": "starts at",
        "on": "on",
        "at": "at",
    },
}


def log(msg):
    print(f"[calendar_watcher] {msg}", file=sys.stderr)


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2))


def get_service():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    tok = json.loads(TOKEN_FILE.read_text())
    if not tok.get("refresh_token"):
        raise RuntimeError("token file has no refresh_token; re-auth required")
    secret = json.loads(CLIENT_SECRET.read_text())["installed"]
    creds = Credentials(
        token=tok["access_token"],
        refresh_token=tok["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=secret["client_id"],
        client_secret=secret["client_secret"],
        scopes=tok["scope"].split(),
    )
    # Single-owner design: do NOT refresh here. If the access token is expired,
    # fail loudly and let the MCP server / google-token-refresh plugin handle
    # the refresh on the next live call. Refreshing here would rotate the
    # refresh_token and race the MCP server.
    if creds.expired:
        raise RuntimeError("access token expired; refusing to refresh from calendar_watcher (single-owner design) — MCP server will refresh on next live call")
    return build("calendar", "v3", credentials=creds)


def main():
    lang = resolve_user_language()
    now = dt.datetime.now(ZoneInfo(TZ))
    state = load_state()
    service = get_service()

    # Primary calendar id
    cal_id = None
    for c in service.calendarList().list().execute().get("items", []):
        if c.get("primary"):
            cal_id = c["id"]
            break
    if not cal_id:
        log("no primary calendar found")
        print("NO_REPLY")
        return

    time_min = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    time_max = (now + dt.timedelta(days=LOOKAHEAD_DAYS)).isoformat()
    events = (
        service.events()
        .list(
            calendarId=cal_id,
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
        .get("items", [])
    )

    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "digest"))
        from digest_common import write_calendar_snapshot
        write_calendar_snapshot(events, now)
    except Exception as e:  # noqa: BLE001 - snapshot is best-effort, never breaks alerts
        log(f"snapshot failed: {e}")

    alerts = []
    for ev in events:
        start = ev.get("start", {})
        if "dateTime" not in start:
            continue  # all-day events: skip (no precise time)
        start_dt = dt.datetime.fromisoformat(start["dateTime"]).astimezone(ZoneInfo(TZ))
        ev_id = ev["id"]
        summary = ev.get("summary", "(untitled)")

        # 30-min-before alert
        if now >= start_dt - dt.timedelta(minutes=LEAD_MINUTES) and now < start_dt:
            key = f"{ev_id}:30min"
            if not state.get(key):
                state[key] = True
                t = ALERT_STRINGS.get(lang, ALERT_STRINGS["en"])
                alerts.append(
                    f"⏰ {t['reminder']}: « {summary} » {t['starts_at']} "
                    f"{start_dt.strftime('%H:%M')} {t['on']} {start_dt.strftime('%d/%m')}."
                )

        # day-before alert (fires once at DAY_BEFORE_HOUR the day before)
        day_before = start_dt - dt.timedelta(days=1)
        if (
            now.date() == day_before.date()
            and now.hour == DAY_BEFORE_HOUR
            and now.minute < 5
        ):
            key = f"{ev_id}:daybefore"
            if not state.get(key):
                state[key] = True
                t = ALERT_STRINGS.get(lang, ALERT_STRINGS["en"])
                alerts.append(
                    f"📅 {t['tomorrow']}: « {summary} » {t['at']} "
                    f"{start_dt.strftime('%H:%M')} ({start_dt.strftime('%d/%m')})."
                )

    save_state(state)

    if alerts:
        print("\n".join(alerts))
    else:
        print("NO_REPLY")


def _main():
    # Hard guarantee: NEVER let an exception/traceback reach stdout. The cron
    # runs --command --announce, so any stdout is delivered to WhatsApp. A crash
    # must be logged locally and produce NO_REPLY (silently suppressed), never
    # a traceback sent to the user.
    try:
        main()
    except KeyboardInterrupt:
        raise
    except Exception as e:  # noqa: BLE001 - deliberate catch-all for the watcher
        import traceback
        LOG_FILE = Path(__file__).resolve().parent / "calendar_watcher.log"
        try:
            with LOG_FILE.open("a") as f:
                f.write(f"[{dt.datetime.now(ZoneInfo(TZ)).isoformat()}] ERROR: {e}\n")
                f.write(traceback.format_exc())
        except Exception:  # noqa: BLE001 - logging must never break delivery
            pass
        print("NO_REPLY")


if __name__ == "__main__":
    _main()
