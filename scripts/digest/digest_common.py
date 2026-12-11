# -*- coding: utf-8 -*-
"""Shared helpers for the 0-token digest snapshots (email, calendar)."""
import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

WORKSPACE = Path(__file__).resolve().parent.parent.parent
DIGEST_DIR = WORKSPACE / "system" / "digest"
TZ = ZoneInfo("UTC")


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def fmt_local(ts_ms):
    return dt.datetime.fromtimestamp(ts_ms / 1000, TZ).strftime("%d/%m %H:%M")


def write_calendar_snapshot(events, now):
    items = []
    for ev in events:
        s, e = ev.get("start", {}), ev.get("end", {})
        all_day = "dateTime" not in s
        if all_day:
            start = dt.datetime.fromisoformat(s["date"]).replace(tzinfo=TZ)
            end = dt.datetime.fromisoformat(e.get("date", s["date"])).replace(tzinfo=TZ)
        else:
            start = dt.datetime.fromisoformat(s["dateTime"]).astimezone(TZ)
            end = dt.datetime.fromisoformat(e.get("dateTime", s["dateTime"])).astimezone(TZ)
        if ev.get("status") == "cancelled":
            continue
        if not all_day and start.time() == end.time() == dt.time(0, 0):
            all_day = True
        items.append({
            "id": ev.get("id"),
            "title": ev.get("summary", "(untitled)"),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "all_day": all_day,
            "location": ev.get("location", ""),
        })
    items.sort(key=lambda x: x["start"])
    today = now.date()
    lines = [f"[CALENDAR SNAPSHOT] generated {now.strftime('%d/%m %H:%M')} ({TZ.key}); next 7 days"]
    if not items:
        lines.append("No events in the next 7 days.")
    cur = None
    for it in items[:40]:
        st = dt.datetime.fromisoformat(it["start"])
        en = dt.datetime.fromisoformat(it["end"])
        d = st.date()
        ongoing = d < today
        key = "ONGOING" if ongoing else d
        if key != cur:
            cur = key
            delta = (d - today).days
            label = "ONGOING" if ongoing else {0: "TODAY", 1: "TOMORROW"}.get(delta, d.strftime("%a"))
            lines.append(label + ("" if ongoing else f" {d.strftime('%d/%m')}") + ":")
        if ongoing:
            when = f"until {en.strftime('%d/%m')}"
        else:
            when = "all day" if it["all_day"] else f"{st.strftime('%H:%M')}-{en.strftime('%H:%M')}"
        loc = f" @ {it['location']}" if it["location"] else ""
        lines.append(f"- {when} {it['title']}{loc}")
    lines.append("[/CALENDAR SNAPSHOT]")
    payload = {"generated_at": int(now.timestamp()), "events": items}
    atomic_write(DIGEST_DIR / "calendar.json", json.dumps(payload, ensure_ascii=False, indent=1))
    atomic_write(DIGEST_DIR / "calendar.txt", "\n".join(lines) + "\n")
