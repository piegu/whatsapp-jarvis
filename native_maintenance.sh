#!/usr/bin/env bash
# Native OpenClaw maintenance (complementary to run_watchdog.py).
# Runs the native task/session maintenance that the watchdog does NOT cover:
#   - "$OC" audit                -> recent failed agent runs (report only)
#   - "$OC" sessions cleanup     -> session-store maintenance
#   - media inbound retention       -> purge raw media cache > 30 days (wiki/ is canonical)
# Run daily via systemd timer (native-maintenance.timer).
set -u
export PATH="${JARVIS_NODE24_BIN:-$(dirname "$(command -v node)")}:$PATH"
OC="${JARVIS_OPENCLAW:-$(command -v openclaw)}"
[ -n "$OC" ] || { echo "openclaw not found" >&2; exit 1; }
: "${HOME:?HOME not set}"
LOG="$(cd "$(dirname "$0")" && pwd)/logs/native-maintenance.log"
mkdir -p "$(dirname "$LOG")"
echo "=== $(date -Is) ===" >> "$LOG"

XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR

# 1. Audit: report stale/broken tasks (warn only, never destructive)
"$OC" audit --kind agent_run --status failed --limit 20 --json >> "$LOG" 2>&1 || echo "audit failed rc=$?" >> "$LOG"

# 2. Maintenance: apply reconciliation + pruning (tasks + sessions, 7d retention)
# (task maintenance is native in OpenClaw >= 2026.9: `openclaw tasks` was removed)
:

# 3. Session-store cleanup (all agents)
"$OC" sessions cleanup --all-agents --enforce --json >> "$LOG" 2>&1 || echo "sessions cleanup failed rc=$?" >> "$LOG"

# 4. Media inbound retention: purge raw media cache older than 30 days.
#    The wiki/ copy (<workspace>/wiki/media) is the canonical, rule-governed
#    store; ~/.openclaw/media is OpenClaw's raw, unchecked cache.
MEDIA_DIR="${OPENCLAW_HOME:-$HOME/.openclaw}/media/inbound"
if [ -d "$MEDIA_DIR" ]; then
  REMOVED=$(find "$MEDIA_DIR" -type f -mtime +30 -delete -print 2>>"$LOG" | wc -l)
  echo "media retention: removed $REMOVED files older than 30 days in $MEDIA_DIR" >> "$LOG"
fi

echo "--- done ---" >> "$LOG"
