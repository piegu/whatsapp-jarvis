#!/usr/bin/env python3
"""
gateway-health.py -- Watchdog for the Jarvis OpenClaw gateway.

Two-layer health check so a "running but silent" gateway is still caught:
  1. systemd unit active? systemctl --user is-active openclaw-gateway == active
  2. fresh log activity in the last N seconds? /tmp/openclaw/openclaw-YYYY-MM-DD.log
     must have a log line with a timestamp within the window.
If either fails, restart the gateway (systemctl --user restart openclaw-gateway)
and log the event so we can correlate with transcript data later.

Runs on a systemd user timer (~every 2 minutes). Safe: restart is idempotent
and does NOT touch any other unit or the WhatsApp connection config.
"""
import datetime, glob, json, os, re, subprocess, sys, time
from pathlib import Path

UNIT = "openclaw-gateway"
LOG_GLOB = str(Path(__file__).resolve().parents[2] / "tmp" / "openclaw" / "openclaw-*.log")
STALE_SECONDS = int(os.environ.get("GATEWAY_STALE_SECONDS", "300"))
SERVICE_NAME = "openclaw-gateway.service"


def log(msg):
    print(f"[{datetime.datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def is_active():
    r = subprocess.run(["systemctl", "--user", "is-active", UNIT], capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == "active"


def latest_log_mtime():
    files = sorted(glob.glob(LOG_GLOB), key=os.path.getmtime)
    return os.path.getmtime(files[-1]) if files else None


def restart():
    r = subprocess.run(["systemctl", "--user", "restart", UNIT], capture_output=True, text=True)
    return r.returncode == 0, r.stderr.strip()


def main():
    active = is_active()
    mtime = latest_log_mtime()
    now = time.time()
    fresh = mtime is not None and (now - mtime) <= STALE_SECONDS

    if active and fresh:
        log(f"OK active={active} log={mtime is not None}")
        return 0

    ok, err = restart()
    if ok:
        log(f"RESTARTED unit={UNIT} active={active} log_mtime={mtime} reason={'inactive' if not active else 'stale-log'}")
        return 2
    log(f"RESTART FAILED unit={UNIT} active={active} log_mtime={mtime} err={err}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
