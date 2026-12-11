#!/usr/bin/env python3
"""Boundary-aware context_eligible maintenance for OpenClaw sessions.

Works around the OpenClaw 2026.11.5 bug where compaction writes a boundary
(compaction event with firstKeptEntryId) but never clears context_eligible on
pre-boundary events. The byte-pressure metric (readCompactionTranscriptBytes)
sums ALL context_eligible active events, ignoring boundaries, so once a session
crosses maxActiveTranscriptBytes it stays "over threshold" forever and preflight
compaction re-fires on every turn (pure latency, "Nothing to compact").

This script finds each session's latest compaction boundary, resolves
firstKeptEntryId to its transcript seq, and sets context_eligible=0 on all
active events strictly before that seq. The boundary window itself (the model
context) is untouched. Run nightly after the compact check.
"""
import json, os, sqlite3, sys
import zstandard

DB = os.path.expanduser("~/.openclaw/agents/whatsapp/agent/openclaw-agent.sqlite")

def decode(ej, ez):
    if ej:
        return ej.decode() if isinstance(ej, bytes) else ej
    if ez:
        return zstandard.ZstdDecompressor().decompressobj().decompress(ez).decode()
    return None

def main():
    db = sqlite3.connect(DB, timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    sessions = [r[0] for r in db.execute(
        "SELECT DISTINCT session_id FROM session_transcript_active_events")]
    fixed = 0
    # JARVIS: system-prompt snapshots never belong in compaction pressure.
    # The dist patch (JARVIS-PATCH-13) keeps NEW appends ineligible; this clears
    # any snapshot already persisted with context_eligible=1.
    cur = db.execute(
        "UPDATE session_transcript_active_events SET context_eligible=0 "
        "WHERE context_eligible=1 AND event_seq IN ("
        "  SELECT a.event_seq FROM session_transcript_active_events a"
        "  JOIN transcript_events e ON e.session_id=a.session_id AND e.seq=a.event_seq"
        "  WHERE e.navigation_custom_type='openclaw.system-prompt'"
        "     OR (e.event_json LIKE '%openclaw.system-prompt%')"
        "     OR (e.event_json IS NULL AND e.event_zstd IS NOT NULL))")
    if cur.rowcount:
        fixed += cur.rowcount
        print(f"cleared {cur.rowcount} system-prompt snapshot rows")
    for sid in sessions:
        row = db.execute(
            "SELECT event_json, event_zstd FROM transcript_events "
            "WHERE session_id=? AND navigation_type='compaction' "
            "ORDER BY seq DESC LIMIT 1", (sid,)).fetchone()
        if not row:
            continue
        ev = json.loads(decode(*row))
        kept_id = ev.get("firstKeptEntryId")
        if not kept_id:
            continue
        kept_seq = None
        for seq, ej, ez in db.execute(
                "SELECT seq, event_json, event_zstd FROM transcript_events "
                "WHERE session_id=? AND seq > (SELECT COALESCE(MAX(seq),0) - 5000 "
                "FROM transcript_events WHERE session_id=?) ORDER BY seq",
                (sid, sid)):
            raw = decode(ej, ez)
            if not raw:
                continue
            try:
                if json.loads(raw).get("id") == kept_id:
                    kept_seq = seq
                    break
            except Exception:
                continue
        if kept_seq is None:
            print(f"WARN {sid}: firstKeptEntryId {kept_id} not found, skipping")
            continue
        cur = db.execute(
            "UPDATE session_transcript_active_events SET context_eligible=0 "
            "WHERE session_id=? AND context_eligible=1 AND event_seq < ?",
            (sid, kept_seq))
        if cur.rowcount:
            fixed += cur.rowcount
            print(f"fixed {sid}: cleared {cur.rowcount} pre-boundary events "
                  f"(boundary seq {kept_seq})")
    db.commit()
    print(f"done: {fixed} rows cleared across {len(sessions)} sessions")

if __name__ == "__main__":
    main()
