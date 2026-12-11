#!/usr/bin/env bash
# Install the fast-stop drop-in for openclaw-gateway.service.
# The gateway (node) ignores SIGTERM; without this, every restart hangs for
# the full 330s stop timeout and blocks watchdog + daily timer restarts.
set -euo pipefail
DROPIN_DIR="${HOME}/.config/systemd/user/openclaw-gateway.service.d"
mkdir -p "$DROPIN_DIR"
cat > "$DROPIN_DIR/70-fast-stop.conf" <<'UNIT'
[Service]
# The gateway (node) ignores SIGTERM and can hang the stop job for the full
# 330s timeout, blocking every restart (watchdog, daily timer, manual).
# Cap the stop timeout so systemd SIGKILLs the main PID after 30s.
TimeoutStopSec=30
TimeoutAbortSec=30
UNIT
systemctl --user daemon-reload
echo "installed $DROPIN_DIR/70-fast-stop.conf"
