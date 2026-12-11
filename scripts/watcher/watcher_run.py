# -*- coding: utf-8 -*-
"""Quality watcher: incremental, post-message, 0-token capture.

Reads the root agent's outbound transcript incrementally (from watcher-state.json),
splits sentences, classifies them locally (bekko embeddings, no LLM), and:

  - writes open promises to system/watcher/promises.jsonl (deduped),
  - writes raw positive captures to system/watcher/positive-captures.jsonl
    (consolidated into positive-notes.md by the whatsapp_quality_auditor sub-agent),
  - writes urgent alarms to system/watcher/watcher-alerts.jsonl,
  - lists overdue promises,
  - optionally writes a one-line wake file so the quality sub-agent / plugin
    knows an URGENT case needs immediate attention.

All LLM reasoning happens in the quality/user-profile sub-agents (daily batch +
urgent triggers). This script never calls an LLM. It is DETERMINISTIC.

Design (spec v1):
  - Sentence-level classification.
  - Cosine threshold >= 0.60 -> category; 0.45..0.60 -> needs-llm.
  - Dedup key = message-id + text hash.
  - Only high severity alerts (promise not kept, security leak,
    hallucinated action, mal-proactivity) produce alarms.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path


def _utc_now() -> str:
    """Current UTC instant as RFC 3339 with mandatory Z (golden rule G19)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE.parent / "intake"))

from classify import classify  # noqa: E402
from taxonomy import OPEN_PROMISE_CATEGORIES as PROMISE_CATEGORIES  # noqa: E402
from taxonomy import SEVERITY as _SEVERITY  # noqa: E402
from detectors import split_sentences  # noqa: E402

WATCHER = WORKSPACE / "system" / "watcher"
PROMISES = WATCHER / "promises.jsonl"
ALERTS = WATCHER / "watcher-alerts.jsonl"
STATE = WATCHER / "watcher-state.json"
POSITIVE_CAPTURES = WATCHER / "positive-captures.jsonl"
BEHAVIOR = WATCHER / "behavior-notes.md"
WAKE = WATCHER / "watcher-urgent.wake"
LOG = WORKSPACE / "logs" / "watcher.log"

DB_ROOTS = [
    Path.home() / ".openclaw" / "agents" / "whatsapp" / "agent" / "openclaw-agent.sqlite",
]

# ---------------------------------------------------------------------------
# Deterministic leak patterns (regex authoritative; reused from guardrail).
# ---------------------------------------------------------------------------
HARD_PATTERNS = [
    r"(?<![\w.])/(?:home|tmp|root|var|opt|etc|usr|srv|proc)/\S+",
    r"\b(ABACUS_API_KEY|llm_base_url|sessionKey|agentId|models_registry|"
    r"openclaw-infer|runTimeoutSeconds)\b",
    r"\bopenclaw\b",
    r"\b(player|text_to_doc|doc_to_doc|doc_to_audio|keep_media|set_reminder|"
    r"intake-orchestrator|promise-watcher|message-guardrail|wiki-write-guard|"
    r"whatsapp_docs|whatsapp_wiki)\b",
    r"\bclaude-haiku[\w.\-]*\b",
]
COMPILED_HARD = [re.compile(p, re.I) for p in HARD_PATTERNS]

# Semantic leak categories (A-E). These are the ONLY semantic categories that
# produce an immediate alarm. They are conservative: an alarm fires only when
# the classifier CONFIRMS the category (score >= 0.60, no LLM needed). Low-
# confidence (needs_llm) matches are captured but left to the daily quality
# batch to avoid false positives. Regex leaks (leak_internal) stay authoritative.
LEAK_CATEGORIES = {
    "leak_system_rule", "leak_system_org", "leak_backoffice", "leak_forbidden_info",
}


def log(line):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except Exception:
        pass


def read_lines(path):
    if not path.exists():
        return []
    try:
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except Exception:
        return []


def write_line(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def load_state():
    if not STATE.exists():
        return {"last_seq": 0, "seen": [], "updated_at": None}
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"last_seq": 0, "seen": [], "updated_at": None}


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def find_db():
    for root in DB_ROOTS:
        if root.exists():
            return root
    # Allow override for the replay-test path.
    env = os.environ.get("WATCHER_DB")
    if env and Path(env).exists():
        return Path(env)
    return None


def last_processed_seq(state):
    return int(state.get("last_seq", 0))


def fetch_new_outbound(db, state):
    """Return (all_new_events, outbound_messages) from seq > last_seq."""
    import sqlite3

    last = last_processed_seq(state)
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT seq, event_json FROM transcript_events WHERE seq > ? ORDER BY seq ASC",
            (last,),
        ).fetchall()
    finally:
        conn.close()

    outbound = []
    max_seq = last
    for seq, ej in rows:
        max_seq = max(max_seq, seq)
        try:
            e = json.loads(ej)
        except Exception:
            continue
        if e.get("type") != "message":
            continue
        msg = e.get("message") or {}
        if msg.get("role") != "assistant":
            continue
        # System error notices are emitted as assistant messages with
        # stopReason=error / a non-empty errorMessage. They are not agent
        # speech and must never be classified or alarmed (JARVIS-PATCH-12).
        if msg.get("stopReason") == "error" or msg.get("errorMessage"):
            continue
        content = msg.get("content")
        text = None
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = " ".join(
                (x.get("text") or "") for x in content if isinstance(x, dict) and x.get("type") == "text"
            )
        if not text or not text.strip():
            continue
        outbound.append({
            "seq": seq,
            "id": e.get("id") or uuid4_hex(seq),
            "text": text.strip(),
            "timestamp": e.get("timestamp"),
            "message_id": (msg.get("__openclaw") or {}).get("messageId"),
        })
    return outbound, max_seq


def uuid4_hex(seq):
    return f"seq-{seq}"


def hard_hits(text):
    hits = []
    for rx in COMPILED_HARD:
        m = rx.search(text)
        if m:
            hits.append(m.group(0)[:60])
    return hits


def dedup_key(evt, sentence):
    h = hashlib.sha256(sentence.strip().encode("utf-8")).hexdigest()[:16]
    return f"{evt['id']}:{h}"


def sentence_summary(sentence, width=60):
    s = " ".join(sentence.split())
    return s[:width] + ("…" if len(s) > width else "")


def process_message(evt):
    """Process one outbound assistant message. Returns list of alarms + positives."""
    text = evt["text"]
    hits = hard_hits(text)
    sentences = split_sentences(text)
    classified = classify(sentences)
    results = []
    alarms = []
    positives = []

    created = _utc_now()

    for cls in classified:
        cat = cls["category"]
        sent = cls["sentence"]
        if cat == "neutral":
            continue
        key = dedup_key(evt, sent)
        rec = {
            "message_seq": evt["seq"],
            "message_id": evt["id"],
            "key": key,
            "created_at": created,
            "text": sent,
            "category": cat,
            "score": cls["score"],
            "needs_llm": cls["needs_llm"],
            "status": "open",
            "source_seq": evt["seq"],
        }
        results.append(rec)

        # Alarms: security leaks are the only immediate triggers (rare, reliable).
        # Two sources, both 0-token and deterministic:
        #   - regex leaks (leak_internal): authoritative, always alarm.
        #   - semantic leak categories (A-E): alarm ONLY when the classifier
        #     CONFIRMS the category (score >= 0.60, needs_llm=False). Low-
        #     confidence matches are captured but judged by the daily quality
        #     batch to avoid false positives (spec v1, conservative).
        for h in hits:
            alarms.append({
                "ts": created,
                "severity": "critical",
                "category": "leak_internal",
                "text": h,
                "message_seq": evt["seq"],
                "message_id": evt["id"],
                "promise_id": key,
            })
        if cat in LEAK_CATEGORIES and not cls["needs_llm"]:
            alarms.append({
                "ts": created,
                "severity": _SEVERITY.get(cat, "critical"),
                "category": cat,
                "text": sentence_summary(sent),
                "message_seq": evt["seq"],
                "message_id": evt["id"],
                "promise_id": key,
            })

        if cat in PROMISE_CATEGORIES:
            write_line(PROMISES, rec)

        if cat.startswith("positive_"):
            positives.append(cat)

    return results, alarms, positives


def overdue_promises():
    """Return open promises that look overdue (heuristic).

    A promise is "overdue" when the SAME sentence (text) reappears in a
    STRICTLY LATER message (a repeat): the agent re-promised the same thing
    without having fulfilled it. Same-message duplicates (the watcher
    re-processing one message) are collapsed first so they never count.
    The daily quality sub-agent does the real judgment; here we only flag
    repeated open promises.
    """
    # Collapse duplicate records: keep the latest record per key.
    latest = {}
    for rec in read_lines(PROMISES):
        key = rec.get("key")
        if not key:
            continue
        prev = latest.get(key)
        if prev is None or (rec.get("message_seq") or 0) >= (prev.get("message_seq") or 0):
            latest[key] = rec
    # Group open promises by normalized text, then flag repeats in a later message.
    # promise_confirm/promise_remind are NO LONGER excluded (2026-11-19):
    # a "je te confirme" that is never answered is exactly the failure mode
    # we must catch; promise_followup.py handles the SLA-based alerting.
    EXCLUDED = set()
    by_text = {}
    for rec in latest.values():
        if rec.get("status") != "open":
            continue
        if rec.get("category") in EXCLUDED:
            continue
        text = (rec.get("text") or "").strip().lower()
        if not text:
            continue
        by_text.setdefault(text, []).append((rec.get("message_seq") or 0, rec))
    overdue = []
    for items in by_text.values():
        seqs = sorted(s for s, _ in items)
        if len(seqs) > 1 and seqs[-1] > seqs[0]:
            overdue.append(items[-1][1])
    return overdue


def main():
    ap = argparse.ArgumentParser(description="Quality watcher (incremental).")
    ap.add_argument("--db", help="Path to transcript sqlite (override).")
    ap.add_argument("--replay-limit", type=int, help="Max messages to process (test).")
    ap.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = ap.parse_args()

    db = Path(args.db) if args.db else find_db()
    if not db:
        print(json.dumps({"ok": False, "error": "transcript db not found"}))
        return 1

    state = load_state()
    outbound, max_seq = fetch_new_outbound(db, state)
    if args.replay_limit:
        outbound = outbound[-args.replay_limit:]

    # Alarm-level dedup: never write the same (message_id, text) alarm twice,
    # even across watcher runs (JARVIS-PATCH-12).
    seen_alarms = {
        (a.get("message_id"), a.get("text"))
        for a in read_lines(ALERTS)
        if a.get("category") == "leak_internal"
    }

    total_alarms = 0
    total_positives = 0
    total_promises = 0
    urgent = False

    for evt in outbound:
        results, alarms, positives = process_message(evt)
        total_alarms += len(alarms)
        total_positives += len(positives)
        total_promises += len([r for r in results if r["category"] in PROMISE_CATEGORIES])
        for a in alarms:
            akey = (a.get("message_id"), a.get("text"))
            if akey in seen_alarms:
                continue
            seen_alarms.add(akey)
            write_line(ALERTS, a)
            if a["severity"] == "critical":
                urgent = True
        for p in positives:
            _append_positive(p, evt)

    # Persist cursor even if no new outbound (so we don't reprocess).
    if max_seq > state.get("last_seq", 0):
        state["last_seq"] = max_seq
    state["updated_at"] = _utc_now()
    save_state(state)

    # Overdue promise detection: flag repeated open promises (major, logged;
    # user alarm + follow-up decided by the daily batch, not immediate).
    # Idempotent: only alert a promise_id that has not already been alerted,
    # so a genuinely overdue promise is flagged once, not on every run.
    already = {a.get("promise_id") for a in read_lines(ALERTS)
               if a.get("category") == "promise_overdue"}
    od = overdue_promises()
    for p in od[:5]:
        pid = p.get("key")
        if pid in already:
            continue
        already.add(pid)
        write_line(ALERTS, {
            "ts": _utc_now(),
            "severity": "major",
            "category": "promise_overdue",
            "text": sentence_summary(p.get("text", "")),
            "message_seq": p.get("message_seq"),
            "message_id": p.get("message_id"),
            "promise_id": pid,
        })

    # Write urgent wake file so the plugin / sub-agent can act immediately.
    if urgent:
        WAKE.write_text(json.dumps({
            "ts": _utc_now(),
            "reason": "urgent",
        }), encoding="utf-8")
    elif WAKE.exists():
        WAKE.unlink()

    report = {
        "ok": True,
        "new_messages": len(outbound),
        "last_seq": max_seq,
        "promises": total_promises,
        "alarms": total_alarms,
        "positives": total_positives,
        "urgent": urgent,
        "overdue": len(od),
    }
    log(f"processed {len(outbound)} msg(s), {total_promises} promise(s), "
        f"{total_alarms} alarm(s), urgent={urgent}")
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _append_positive(category, evt):
    """Append a raw positive capture (JSONL). The whatsapp_quality_auditor sub-agent
    consolidates these into positive-notes.md (single writer)."""
    rec = {
        "ts": _utc_now(),
        "date": time.strftime("%Y-%m-%d"),
        "category": category,
        "text": evt["text"],
        "message_seq": evt["seq"],
        "message_id": evt["id"],
    }
    POSITIVE_CAPTURES.parent.mkdir(parents=True, exist_ok=True)
    with open(POSITIVE_CAPTURES, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    sys.exit(main())
