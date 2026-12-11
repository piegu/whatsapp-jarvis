# -*- coding: utf-8 -*-
"""Promise follow-up watcher (0-token, deterministic).

Scans system/watcher/promises.jsonl for OPEN promises whose SLA has expired
(default 15 minutes). Unlike watcher_run.py's repeat-based overdue detection,
this catches the common failure mode: a promise ("je te confirme dans un
instant") that is NEVER answered and never repeated — the user is left in
silence.

Output contract (same as calendar_watcher.py, OpenClaw --command --announce):
  - prints one WhatsApp line per due promise (max 3 per run),
  - prints NO_REPLY when nothing is due,
  - never lets a traceback reach stdout (crash-hardened).

Idempotency: each promise key is alerted once (state in followup-state.json).
A promise marked done later is simply never re-alerted.
"""
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
WATCHER = WORKSPACE / "system" / "watcher"
PROMISES = WATCHER / "promises.jsonl"
ACTIONS_LOG = WORKSPACE / "system" / "actions" / "actions_log.jsonl"
ALERTS = WATCHER / "watcher-alerts.jsonl"
STATE = WATCHER / "followup-state.json"
LOG = WORKSPACE / "logs" / "promise-followup.log"

SLA_MINUTES = 15          # a "je te confirme dans un instant" must be answered fast
MAX_PER_RUN = 3           # never flood the user
MAX_AGE_HOURS = 72        # stop nagging about very old promises (daily batch territory)

# Categories that represent a commitment to come back to the user.
FOLLOWUP_CATEGORIES = {
    "promise_confirm", "promise_remind", "promise_action",
    "promise_followup", "promise_deliver_file", "promise_soft",
    "confirm_scheduled", "confirm_done",
}


def _now():
    return datetime.now(timezone.utc)


def _parse_ts(value):
    if not value:
        return None
    txt = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(txt)
    except ValueError:
        return None


def _log(msg):
    try:
        with LOG.open("a") as f:
            f.write(f"[{_now().isoformat()}] {msg}\n")
    except Exception:
        pass


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state):
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def due_promises():
    """Return open, SLA-expired promises not yet alerted."""
    state = load_state()
    alerted = set(state.get("alerted", []))
    now = _now()
    due = []
    # Latest record per key (the watcher appends duplicates).
    latest = {}
    if PROMISES.exists():
        for line in PROMISES.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            key = rec.get("key")
            if not key:
                continue
            prev = latest.get(key)
            if prev is None or (rec.get("message_seq") or 0) >= (prev.get("message_seq") or 0):
                latest[key] = rec
    for key, rec in latest.items():
        if rec.get("status") != "open":
            continue
        if rec.get("category") not in FOLLOWUP_CATEGORIES:
            continue
        if key in alerted:
            continue
        created = _parse_ts(rec.get("created_at"))
        if not created:
            continue
        age_min = (now - created).total_seconds() / 60.0
        if age_min < SLA_MINUTES:
            continue
        if age_min > MAX_AGE_HOURS * 60:
            continue
        due.append((age_min, key, rec))
    due.sort(reverse=True)  # oldest first
    return due, state



# --- actions_log.jsonl scan -------------------------------------------------
# The watcher capture can miss a promise entirely (e.g. 2026-11-19 13:10Z:
# "je te confirme dans un instant" exists only in actions_log). Scan every
# outgoing message for commitment phrasing and alert if nothing was sent to
# the same target afterwards within the SLA.
COMMIT_RE = re.compile(
    r"je (?:te |le |la |l')?(?:confirme|v\u00e9rifie|reviens|recontacte|rappelle)"
    r"|je te (?:dis|donne|envoie)"
    r"|dans un instant|dans quelques minutes|je te tiens",
    re.IGNORECASE,
)
# Internal self-talk / English runtime text never reaches the user as a
# promise; restrict the actions_log scan to French user-facing commitments.
FRENCH_RE = re.compile(
    r"[\u00e0\u00e2\u00e9\u00e8\u00ea\u00eb\u00ee\u00f4\u00fb\u00e7]"
    r"|\b(je|ton|ta|tes|nous|pas|c'est|d'un|d'une|l'agenda|aujourd'hui)\b",
    re.IGNORECASE,
)
RESOLVED_RE = re.compile(
    r"c'est (?:not\u00e9|fait|ajout\u00e9|cr\u00e9\u00e9|v\u00e9rifi\u00e9|confirm\u00e9)"
    r"|voil\u00e0|r\u00e9sultat|aucun \u00e9v\u00e9nement|rien (?:le|pour|dans)"
    r"|j'ai (?:ajout\u00e9|cr\u00e9\u00e9|v\u00e9rifi\u00e9|v\u00e9rifi\u00e9 ton agenda)"
    r"|ton rdv|ton rendez-vous|\b8h00\b|\b8h\b",
    re.IGNORECASE,
)


FAILURE_RE = re.compile(
    r"d\u00e9sol\u00e9|impossible de|je n'ai pas (?:pu|r\u00e9ussi)|\u00e9chec|probl\u00e8me",
    re.IGNORECASE,
)


def due_action_promises(state, now):
    alerted = set(state.get("alerted_actions", []))
    entries = []
    if ACTIONS_LOG.exists():
        for line in ACTIONS_LOG.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            preview = rec.get("preview") or ""
            # Watcher-generated alert lines are NOT user promises: skipping them
            # prevents the self-reference loop (alert -> actions_log -> new
            # promise -> new alert -> ...).
            if "Je te dois une r\u00e9ponse" in preview or preview.startswith("\u26a0\ufe0f"):
                continue
            ts = _parse_ts(rec.get("ts"))
            if not ts:
                continue
            entries.append((ts, rec))
    entries.sort()
    due = []
    for i, (ts, rec) in enumerate(entries):
        key = "act:" + (rec.get("hash") or f"{rec.get('ts')}")
        if key in alerted:
            continue
        # Only commitments are candidates. The full entries timeline is kept
        # so ordinary replies can still resolve an earlier promise.
        preview = rec.get("preview") or ""
        if not COMMIT_RE.search(preview) or not FRENCH_RE.search(preview):
            continue
        age_min = (now - ts).total_seconds() / 60.0
        if age_min < SLA_MINUTES or age_min > MAX_AGE_HOURS * 60:
            continue
        # Resolved if ANY later message to the same target looks like a real
        # answer (success phrase, failure/apology, or a substantive reply).
        # Scanning all outgoing messages (not just promise-shaped ones) is the
        # fix for confirmations like "C'est confirm\u00e9 \u2705 ..." being missed.
        target = rec.get("target")
        resolved = any(
            later.get("target") == target
            and "Je te dois une r\u00e9ponse" not in (later.get("preview") or "")
            and (
                RESOLVED_RE.search(later.get("preview") or "")
                or FAILURE_RE.search(later.get("preview") or "")
            )
            for later_ts, later in entries[i + 1:]
            if (later_ts - ts).total_seconds() < 24 * 3600
        )
        if resolved:
            continue
        due.append((age_min, key, rec))
    due.sort(reverse=True)
    return due, alerted


def main():
    state = load_state()
    now = _now()
    due_p, _ = due_promises()
    due_a, alerted_actions = due_action_promises(state, now)
    if not due_p and not due_a:
        print("NO_REPLY")
        return
    alerted = set(state.get("alerted", []))
    lines = []
    for age_min, key, rec in (due_p + due_a)[:MAX_PER_RUN]:
        text = (rec.get("text") or rec.get("preview") or "").strip()
        delay = f"{int(age_min)} min" if age_min < 120 else f"{age_min / 60.0:.1f} h"
        lines.append(
            f"\U0001f9b8 Je te dois une r\u00e9ponse : \u00ab {text[:120]} \u00bb \u2014 promis il y a {delay}, "
            "je reviens vers toi tout de suite avec le r\u00e9sultat."
        )
        if key.startswith("act:"):
            alerted_actions.add(key)
        else:
            alerted.add(key)
        try:
            with ALERTS.open("a") as f:
                f.write(json.dumps({
                    "ts": _now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "severity": "major",
                    "category": "promise_sla_expired",
                    "source": "actions_log" if key.startswith("act:") else "promises",
                    "text": text[:160],
                    "message_id": rec.get("message_id") or rec.get("hash"),
                    "promise_id": key,
                    "age_minutes": round(age_min, 1),
                }, ensure_ascii=False) + "\n")
        except Exception as e:
            _log(f"alert write failed: {e}")
    state["alerted"] = sorted(alerted)[-500:]
    state["alerted_actions"] = sorted(alerted_actions)[-500:]
    state["updated_at"] = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    save_state(state)
    print("\n".join(lines))


def _main():
    try:
        main()
    except KeyboardInterrupt:
        raise
    except Exception as e:
        import traceback
        _log(f"ERROR: {e}\n{traceback.format_exc()}")
        print("NO_REPLY")


if __name__ == "__main__":
    _main()
