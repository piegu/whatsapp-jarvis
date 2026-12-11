#!/usr/bin/env python3
"""
outbound-guardrail-watch.py -- Watchdog for the Jarvis outbound guardrail plugin.

Why: the `message-guardrail-outbound` plugin is the structural block that stops
Jarvis from sending a "system"/self-talk message to the user right after a real
reply (the final text that follows a message-tool send). On 2026-10-06 it was
silently disabled (enabled:false) during an unrelated config edit, and the leak
came back. This watchdog makes that impossible to miss again.

Checks (all must pass):
  1. The plugin is present in ~/.openclaw/openclaw.json with enabled != false.
  2. The plugin directory exists and its index.js is non-empty.
  3. The guard log exists and has been written recently (proves the plugin is
     actually loaded and firing on outbound events).

If any check fails, the watchdog RE-ENABLES the plugin (writes enabled:true,
backs up the config first) and restarts the gateway so the fix is applied
immediately -- a mechanical, self-healing block, not just an instruction.

Pure stdlib, zero tokens, no LLM. Never contacts the user.

Usage:
  python3 outbound-guardrail-watch.py            # check + self-heal (exit 0/1/2)
  python3 outbound-guardrail-watch.py --log      # also append to a log file
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

WS = Path(__file__).resolve().parent.parent.parent
HOME = Path.home()
CONFIG = HOME / ".openclaw" / "openclaw.json"
PLUGIN_DIR = WS / "plugins" / "message-guardrail-outbound"
PLUGIN_JS = PLUGIN_DIR / "index.js"
GUARD_LOG = WS / "logs" / "message-guardrail.log"
LOG_PATH = WS / "logs" / "outbound-guardrail-watch.log"
PLUGIN_ID = "message-guardrail-outbound"
GATEWAY_UNIT = "openclaw-gateway"
STALE_SECONDS = int(os.environ.get("GUARD_STALE_SECONDS", "86400"))  # 24h of quiet is fine

# The anticipation-wake cron job must stay DISABLED: delivery of anticipation
# results is by the anticipation-inject plugin only. A silent re-enable on
# 2026-10-10 made Jarvis deliver run-report system messages to the user
# (2026-10-13 18:10 and 2026-10-14 08:10 user timezone). See
# system/docs/SYSTEM.md §6.5sexies. The watchdog re-disables it on drift.
CRON_DB = HOME / ".openclaw" / "state" / "openclaw.sqlite"
WAKE_JOB_ID = "f09dcba7-063d-45ab-9982-62d18e6e79a4"
WAKE_JOB_NAME = "anticipation-wake"
NODE24_BIN = os.environ.get("JARVIS_NODE24_BIN", os.path.dirname(sys.executable))
# The openclaw launcher lives in the npm bin dir; the Node bin dir only provides
# the Node runtime the launcher needs.
NPM_BIN = os.environ.get("JARVIS_NPM_BIN", "/usr/local/bin")


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S %Z')}] {msg}", flush=True)


def read_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"cannot read {CONFIG}: {e}")
        return None


def plugin_enabled(cfg):
    try:
        return cfg["plugins"]["entries"][PLUGIN_ID].get("enabled", True) is not False
    except Exception:
        return None


def reenable(cfg):
    """Back up config, set enabled:true, write back. Returns True on success."""
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(CONFIG, CONFIG.with_name(f"openclaw.json.bak-{stamp}-guardwatch"))
        cfg["plugins"]["entries"][PLUGIN_ID]["enabled"] = True
        CONFIG.write_text(
            json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return True
    except Exception as e:
        log(f"re-enable FAILED: {e}")
        return False


def restart_gateway():
    r = subprocess.run(
        ["systemctl", "--user", "restart", GATEWAY_UNIT],
        capture_output=True,
        text=True,
    )
    return r.returncode == 0, r.stderr.strip()


def wake_job_enabled():
    """True/False from the live cron store; None if the job is gone;
    'unknown' if the store cannot be read."""
    try:
        con = sqlite3.connect(f"file:{CRON_DB}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT enabled FROM cron_jobs WHERE job_id = ?", (WAKE_JOB_ID,)
            ).fetchone()
        finally:
            con.close()
        if row is None:
            return None
        return bool(row[0])
    except Exception as e:
        log(f"cron store read failed: {e}")
        return "unknown"


def disable_wake_job():
    """Disable the anticipation-wake automation via the OpenClaw CLI (Node 24)."""
    env = dict(os.environ)
    env["PATH"] = NODE24_BIN + os.pathsep + NPM_BIN + os.pathsep + env.get("PATH", "")
    try:
        r = subprocess.run(
            ["openclaw", "cron", "disable", WAKE_JOB_ID],
            capture_output=True, text=True, timeout=120, env=env,
        )
    except Exception as e:
        return False, str(e)[:200]
    if r.returncode == 0:
        return True, ""
    return False, (r.stderr or r.stdout).strip()[:200]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", action="store_true", help="append result to log file")
    args = ap.parse_args()

    problems = []
    healed = False

    # 1. config present + plugin enabled
    cfg = read_config()
    if cfg is None:
        problems.append("openclaw.json unreadable")
    else:
        en = plugin_enabled(cfg)
        if en is None:
            problems.append(f"plugin entry '{PLUGIN_ID}' missing from config")
        elif not en:
            problems.append(f"plugin '{PLUGIN_ID}' is DISABLED")
            if reenable(cfg):
                healed = True
                log(f"RE-ENABLED plugin '{PLUGIN_ID}' in {CONFIG}")
            else:
                log("re-enable failed; config left unchanged")

    # 2. plugin dir + index.js present
    if not PLUGIN_DIR.is_dir():
        problems.append(f"plugin dir missing: {PLUGIN_DIR}")
    elif not PLUGIN_JS.exists() or PLUGIN_JS.stat().st_size == 0:
        problems.append(f"plugin index.js missing/empty: {PLUGIN_JS}")

    # 3. guard log fresh (proves plugin loaded + firing)
    if not GUARD_LOG.exists():
        problems.append(f"guard log missing: {GUARD_LOG}")
    else:
        age = time.time() - GUARD_LOG.stat().st_mtime
        if age > STALE_SECONDS:
            problems.append(
                f"guard log STALE ({int(age)}s > {STALE_SECONDS}s) -- plugin may not be firing"
            )

    # 4. the anticipation-wake cron job must stay disabled (see header note).
    en = wake_job_enabled()
    if en is True:
        problems.append(f"cron job '{WAKE_JOB_NAME}' is ENABLED (must stay disabled)")
        ok_disable, err = disable_wake_job()
        recheck = wake_job_enabled() if ok_disable else "unknown"
        if recheck is False:
            healed = True
            log(f"RE-DISABLED cron job '{WAKE_JOB_NAME}' via OpenClaw CLI")
        else:
            problems.append(f"failed to disable cron job '{WAKE_JOB_NAME}': {err}")
    elif en == "unknown":
        problems.append(f"cron job '{WAKE_JOB_NAME}' state UNKNOWN (store unreadable)")
    # en False (disabled) or None (job removed) -> fine

    # If we healed the config, restart the gateway so the fix takes effect now.
    if healed:
        ok, err = restart_gateway()
        if ok:
            log(f"gateway restarted to apply re-enabled plugin (unit={GATEWAY_UNIT})")
        else:
            problems.append(f"gateway restart FAILED: {err}")

    ok = not problems
    status = "OK" if ok else "FAIL"
    log(status)
    for p in problems:
        log(f"  PROBLEM: {p}")

    if args.log:
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_PATH, "a") as f:
                f.write(
                    "%s %s %s\n"
                    % (
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        status,
                        "; ".join(problems) if problems else "outbound guardrail active",
                    )
                )
        except OSError:
            pass

    return 0 if ok else (2 if healed else 1)


if __name__ == "__main__":
    sys.exit(main())
