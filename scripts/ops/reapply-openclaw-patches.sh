#!/usr/bin/env bash
# Wrapper: run the re-apply script; restart the gateway only when a patch was
# actually applied (script exits 2). Idempotent and safe to run repeatedly.
set -u
: "${HOME:?HOME not set}"
XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR
WS="$(cd "$(dirname "$0")/../.." && pwd)"
LOG="$WS/logs/openclaw-patch-reapply.log"

python3 "$WS/scripts/ops/reapply-openclaw-patches.py"
rc=$?
if [ "$rc" -eq 2 ]; then
  echo "[$(date -Is)] patches applied -> restarting openclaw-gateway" >> "$LOG"
  /usr/bin/systemctl --user restart openclaw-gateway.service >> "$LOG" 2>&1 || exit 1
  exit 0
fi
exit "$rc"
