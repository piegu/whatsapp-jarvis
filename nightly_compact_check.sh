#!/usr/bin/env bash
# Nightly proactive compaction check for Jarvis (OpenClaw).
# Reads the active-transcript byte size directly from the session store and,
# if a session is at/above the compaction threshold (maxActiveTranscriptBytes),
# runs the native `openclaw sessions compact` RPC so compaction happens at night
# instead of mid-conversation during the day.
#
# Threshold is read from ~/.openclaw/openclaw.json (agents.defaults.compaction.
# maxActiveTranscriptBytes). We compact when active bytes >= threshold (the same
# rule OpenClaw's preflightCompaction uses), so this only ever *advances* the
# native compaction, never invents a new one.
#
# Run daily via systemd timer (nightly-compact-check.timer), AFTER the nightly
# USER.md/AGENTS.md writers (wiki 04:20, native-maintenance 04:30, user-profile
# ~06:00) so the prefix cache is already invalidated before we compact.
set -u
: "${HOME:?HOME not set}"
LOG="$(cd "$(dirname "$0")" && pwd)/logs/nightly-compact-check.log"
mkdir -p "$(dirname "$LOG")"
echo "=== $(date -Is) ===" >> "$LOG"

XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR
# Use the same Node 24 runtime as the gateway (openclaw shebang is `env node`).
export PATH="${JARVIS_NODE24_BIN:-$(dirname "$(command -v node)")}:$PATH"
OC="${JARVIS_OPENCLAW:-$(command -v openclaw)}"
[ -n "$OC" ] || { echo "openclaw not found" >&2; exit 1; }

# --- Resolve threshold from config ---
THRESHOLD=$(python3 - <<'PY'
import json,re,os
c=json.load(open(os.path.join(os.environ.get('OPENCLAW_HOME', os.path.expanduser('~/.openclaw')), 'openclaw.json')))
v=c.get('agents',{}).get('defaults',{}).get('compaction',{}).get('maxActiveTranscriptBytes')
if v is None: raise SystemExit(0)
s=str(v).strip().lower()
m=re.match(r'^([0-9]+(?:\.[0-9]+)?)\s*(b|kb|mb|gb)?$', s)
if not m: raise SystemExit(0)
val=float(m.group(1)); unit=m.group(2) or 'b'
mult={'b':1,'kb':1024,'mb':1024**2,'gb':1024**3}[unit]
print(int(val*mult))
PY
)
if [ -z "$THRESHOLD" ] || [ "$THRESHOLD" -eq 0 ]; then
  echo "maxActiveTranscriptBytes unset/zero -> compaction disabled, nothing to do" >> "$LOG"
  exit 0
fi
echo "threshold=$THRESHOLD bytes" >> "$LOG"

# --- Sessions to check (Jarvis) ---
DB="${OPENCLAW_HOME:-$HOME/.openclaw}/agents/whatsapp/agent/openclaw-agent.sqlite"
[ -f "$DB" ] || { echo "db not found: $DB" >> "$LOG"; exit 1; }

# Map session_id -> session key via `openclaw sessions list --json`
KEYS_JSON=$($OC sessions list --agent whatsapp --json 2>>"$LOG")
[ -n "$KEYS_JSON" ] || { echo "sessions list returned nothing" >> "$LOG"; exit 1; }

# For each session, compute active transcript bytes and compare to threshold.
python3 - "$DB" "$THRESHOLD" "$KEYS_JSON" "$OC" >> "$LOG" 2>&1 <<'PY'
import json, sqlite3, sys
db, threshold, keys_json, oc = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
keys = {s['sessionId']: s['key'] for s in json.loads(keys_json).get('sessions', [])}
c = sqlite3.connect(db)
rows = c.execute("""
  SELECT te.session_id, SUM(LENGTH(te.event_json))
  FROM session_transcript_active_events a
  JOIN transcript_events te ON te.session_id=a.session_id AND te.seq=a.event_seq
  WHERE a.context_eligible=1
  GROUP BY te.session_id
""").fetchall()
for sid, nbytes in rows:
    key = keys.get(sid, sid)
    pct = (nbytes / threshold * 100) if threshold else 0
    flag = "COMPACT" if nbytes >= threshold else "ok"
    print(f"{flag} {key} bytes={nbytes} pct={pct:.1f}% threshold={threshold}")
    if nbytes >= threshold:
        print(f"  -> openclaw sessions compact {key}")
        openclaw_rc = __import__('subprocess').call(
            [oc,'sessions','compact',key,'--json'],
            stdout=open('/dev/null','w'), stderr=open('/dev/null','w'))
        print(f"  compact rc={openclaw_rc}")
PY

echo "--- done ---" >> "$LOG"
