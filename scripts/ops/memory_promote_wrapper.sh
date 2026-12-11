#!/bin/bash
# memory-promote wrapper (JARVIS-FIX 2026-11-14).
# OpenClaw >= 2026.11 refuses offline CLI memory commands while the gateway
# holds exclusive ownership of the state root, so the bare `openclaw memory
# promote` oneshot always failed (exit 1) while the gateway was up. This
# wrapper briefly stops the gateway, runs the promotion, then restarts it.
set -u
WS="$(cd "$(dirname "$0")/../.." && pwd)"
LOG="$WS/logs/memory-promote.log"
mkdir -p "$(dirname "$LOG")"
OC="${JARVIS_OPENCLAW:-$(command -v openclaw)}"
[ -n "$OC" ] || { echo "openclaw not found" >&2; exit 1; }
ts() { date '+%Y-%m-%d %H:%M:%S'; }
echo "[$(ts)] start" >> "$LOG"

XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR
if systemctl --user is-active --quiet openclaw-gateway; then
  echo "[$(ts)] stopping gateway for exclusive state ownership" >> "$LOG"
  systemctl --user stop openclaw-gateway
  # Wait for the state lock to release (max 30 s).
  for _ in $(seq 1 30); do
    "$OC" memory status --agent whatsapp >/dev/null 2>&1 && break
    sleep 1
  done
fi

"$OC" memory promote --apply --agent whatsapp >> "$LOG" 2>&1
rc=$?
echo "[$(ts)] promote rc=$rc" >> "$LOG"

if ! systemctl --user is-active --quiet openclaw-gateway; then
  systemctl --user start openclaw-gateway
  echo "[$(ts)] gateway restarted" >> "$LOG"
fi
exit $rc
