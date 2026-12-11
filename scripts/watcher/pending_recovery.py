# -*- coding: utf-8 -*-
"""Pending sub-agent recovery watcher (0-token, deterministic).

Detects sub-agent runs whose completion delivery to the requester FAILED or
was DISCARDED (delivery.status in {"failed", "discarded"} or disposition
"intentional_non_delivery" with lastError) and are older than
STALE_MINUTES. For each stale row it emits ONE deterministic WhatsApp line
telling the user the task could not be delivered and how to re-trigger it.

Also logs each emitted incident to logs/pending-recovery.log for follow-up.

Output contract (same as promise_followup.py):
  - prints at most MAX_PER_RUN WhatsApp lines,
  - prints NO_REPLY when nothing is due,
  - never lets a traceback reach stdout (crash-hardened).
"""
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
LOG = WORKSPACE / "logs" / "pending-recovery.log"
ALERTS = WORKSPACE / "system" / "watcher" / "watcher-alerts.jsonl"
STATE = WORKSPACE / "system" / "watcher" / "pending-recovery-state.json"

STALE_MINUTES = 15
MAX_PER_RUN = 2
MAX_AGE_HOURS = 24

# Delivery dispositions that mean the result was lost for the requester.
LOST_DISPOSITIONS = {"discarded", "intentional_non_delivery"}

TASK_MAP = {
    "whatsapp_calendar": "l'agenda",
    "whatsapp_web": "l'action web (site/réservation)",
    "whatsapp_email": "l'e-mail",
    "whatsapp_wiki": "le wiki",
    "whatsapp_veille": "la veille",
    "whatsapp_travel": "le voyage",
    "whatsapp_finance": "les finances",
}


def _now():
    return datetime.now(timezone.utc)


def _log(msg):
    line = f"[{_now().isoformat()}] {msg}\n"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a") as f:
            f.write(line)
    except Exception:
        pass


def _load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def _save_state(state):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    except Exception as e:
        _log(f"state save failed: {e}")


def _agent_id(child_session_key):
    # agent:whatsapp_calendar:subagent:<uuid> -> whatsapp_calendar
    try:
        return child_session_key.split(":")[1]
    except Exception:
        return "sous-agent"


def main():
    db_path = Path.home() / ".openclaw" / "state" / "openclaw.sqlite"
    if not db_path.is_file():
        print("NO_REPLY")
        return
    state = _load_state()
    alerted = set(state.get("alerted", []))
    now_ms = int(_now().timestamp() * 1000)
    lines = []

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT run_id, child_session_key, requester_session_key, created_at, payload_json "
            "FROM subagent_runs ORDER BY created_at DESC LIMIT 500"
        ).fetchall()
    finally:
        con.close()

    for run_id, child_key, req_key, created_ms, payload_json in rows:
        if len(lines) >= MAX_PER_RUN:
            break
        if run_id in alerted:
            continue
        try:
            p = json.loads(payload_json) if payload_json else {}
        except Exception:
            continue
        delivery = p.get("delivery") or {}
        status = delivery.get("status")
        disposition = delivery.get("disposition")
        lost = (
            status == "failed"
            or (status == "discarded" and disposition in LOST_DISPOSITIONS)
            or (disposition == "intentional_non_delivery" and delivery.get("lastError"))
        )
        if not lost:
            continue
        created = int(created_ms or 0)
        age_min = (now_ms - created) / 60000.0
        if age_min < STALE_MINUTES or age_min > MAX_AGE_HOURS * 60:
            continue
        # Only alert the user for runs the USER requested. Cron/agent-internal
        # pipelines (anticipation, digest...) are back-office: the user cannot
        # "re-send" them and must never see internal delivery noise.
        if req_key and "cron:" in req_key:
            continue
        child_agent = _agent_id(child_key)
        task_label = TASK_MAP.get(child_agent, "la tâche demandée")
        subject = (p.get("task") or "").strip().replace("\n", " ")[:80]
        lines.append(
            f"⚠️ La tâche {task_label} lancée il y a {int(age_min)} min n'a pas pu "
            f"t'être confirmée (résultat perdu en interne). Réécris ta demande "
            f"(ex. « relance ») et je la refais proprement."
        )
        alerted.add(run_id)
        try:
            ALERTS.parent.mkdir(parents=True, exist_ok=True)
            with open(ALERTS, "a") as f:
                f.write(json.dumps({
                    "ts": _now().isoformat(timespec="seconds") + "Z",
                    "severity": "major",
                    "category": "subagent_delivery_lost",
                    "run_id": run_id,
                    "child_agent": child_agent,
                    "requester_session_key": req_key,
                    "age_minutes": round(age_min, 1),
                    "delivery_status": status,
                    "disposition": disposition,
                    "task_excerpt": subject,
                }, ensure_ascii=False) + "\n")
        except Exception as e:
            _log(f"alert write failed: {e}")
        _log(f"alerted run={run_id} agent={child_agent} status={status} disposition={disposition}")

    state["alerted"] = sorted(alerted)[-500:]
    state["updated_at"] = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    _save_state(state)
    print("\n".join(lines) if lines else "NO_REPLY")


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
