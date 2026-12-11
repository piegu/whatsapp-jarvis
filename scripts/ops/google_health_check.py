#!/usr/bin/env python3
"""
google_health_check.py -- Google Calendar health check for Jarvis.

Why: the recurring Google Calendar / Gmail breakage was caused by multiple
processes writing to the same tokens.json (guard, email_watch, calendar_watcher,
plugin, MCP server). The fix is single-owner: the vendored mcp-google server is
the ONLY writer, the google-token-refresh plugin is the live-call safety net,
and every other component is read-only.

This health check is the DEFINITION of "fixed". It performs a real end-to-end
read against Google Calendar using the same token file the MCP server uses.
If it passes, the token works for the Calendar part of the google-workspace
MCP server. (2026-11-07: the Gmail check was removed — the email sub-agent no
longer uses Gmail and will connect to the OVH mailbox via MCP instead.)

Design:
  - READ-ONLY. It never refreshes and never writes tokens.json. If the access
    token is expired, it fails loudly (exit 3) so the operator knows a refresh
    or re-auth is needed. The MCP server / plugin will refresh on the next live
    call; this check is not a refresher.
  - Runs daily via systemd user timer (google-health-check.timer).
  - 0 LLM tokens. Uses the project venv (google-auth + googleapiclient).

Exit codes:
  0 = OK (Calendar reachable)
  1 = unexpected error
  3 = token missing / revoked / expired (re-auth or refresh needed)
"""
import datetime as dt
import json
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
TOKEN_FILE = Path.home() / ".config/google-calendar-mcp/tokens.json"
CLIENT_SECRET = WORKSPACE / "credentials" / "client_secret.json"
LOG_FILE = WORKSPACE / "scripts" / "ops" / "google_health_check.log"


def log(msg):
    line = f"[{dt.datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    try:
        with LOG_FILE.open("a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_credentials():
    if not TOKEN_FILE.exists():
        raise RuntimeError("no token file found at " + str(TOKEN_FILE) + " — re-auth required")
    tok = json.loads(TOKEN_FILE.read_text())
    if not tok.get("refresh_token"):
        raise RuntimeError("token file has no refresh_token — re-auth required")
    secret = json.loads(CLIENT_SECRET.read_text())["installed"]

    from google.oauth2.credentials import Credentials

    creds = Credentials(
        token=tok.get("access_token"),
        refresh_token=tok.get("refresh_token"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=secret["client_id"],
        client_secret=secret["client_secret"],
        scopes=tok.get("scope", "").split(),
    )
    # Single-owner design: do NOT refresh here. If the access token is expired,
    # fail loudly and let the MCP server / plugin refresh on the next live call.
    if creds.expired:
        raise RuntimeError("access token expired; refusing to refresh from health check (single-owner design) — MCP server will refresh on next live call")
    return creds


def main():
    try:
        creds = load_credentials()
    except Exception as e:
        log(f"ALERT: {e}")
        return 3

    from googleapiclient.discovery import build

    results = []

    # Calendar: list one event from primary calendar.
    try:
        cal = build("calendar", "v3", credentials=creds, cache_discovery=False)
        cal.events().list(calendarId="primary", maxResults=1).execute()
        results.append("calendar:OK")
    except Exception as e:
        msg = str(e)
        if "invalid_grant" in msg or "401" in msg or "Invalid Credentials" in msg:
            log(f"ALERT: calendar auth failed: {msg}")
            return 3
        log(f"ERROR: calendar check failed: {msg}")
        return 1

    log("OK: " + ", ".join(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
