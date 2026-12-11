#!/usr/bin/env python3
"""
google_token_guard.py -- Proactive Google OAuth token guard for Jarvis.

Why: the Google refresh token can be revoked (invalid_grant) by Google for
reasons outside our control (password change, 6 months of inactivity, app
uninstall, manual revoke). When that happens, mcp-google and calendar_watcher
silently fail and Jarvis discovers the outage only when a user asks for a
calendar/email action. This guard detects the problem EARLY and either
refreshes the token (normal expiry) or alerts that a re-auth is required.

What it does on each run:
  1. Loads tokens.json + client_secret.json.
  2. If the access token is expired/near expiry and a refresh_token exists,
     tries to refresh it (google-auth). On success it rewrites tokens.json
     (the refresh also rotates the refresh_token) and logs OK.
  3. If the refresh fails with invalid_grant (revoked), it writes a clear
     ALERT line to the local log and returns exit code 3 so the operator /
     automation knows a re-auth is required BEFORE Jarvis fails live.
     IMPORTANT: this script NEVER emits a user-facing WhatsApp message. The
     user must never see any back-office detail (token, re-auth, Google).
  4. If the token is still valid, it does nothing (no-op).

Designed to run on a systemd user timer (e.g. every hour). 0 LLM tokens.
Uses the project venv (google-auth is pinned there), like calendar_watcher.py.

Exit codes: 0 = OK/no-op, 2 = refreshed, 3 = revoked (re-auth required).
"""
import datetime as dt
import json
import os
import shutil
import sys
import time
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
TOKEN_FILE = Path.home() / ".config/google-calendar-mcp/tokens.json"
CLIENT_SECRET = WORKSPACE / "credentials" / "client_secret.json"
LOG_FILE = WORKSPACE / "scripts" / "ops" / "google_token_guard.log"
ALERT_STATE = WORKSPACE / "scripts" / "ops" / "google_token_guard_alert_state.json"
ALERT_DEBOUNCE_SECONDS = 12 * 3600  # at most 1 alert email / 12 h
REFRESH_MARGIN_SECONDS = 5 * 60  # refresh when < 5 min left


def log(msg):
    line = f"[{dt.datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    try:
        with LOG_FILE.open("a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _alert_state():
    try:
        return json.loads(ALERT_STATE.read_text())
    except (OSError, ValueError):
        return {}


def system_language():
    """Default system language from instance.json (system_default_language), 'en' if absent."""
    try:
        return str(json.loads((WORKSPACE / "instance.json").read_text()).get("system_default_language", "en")).lower()[:2]
    except (OSError, ValueError):
        return "en"


# Alert email templates, keyed by language. The email must follow
# SYSTEM_DEFAULT_LANGUAGE, never a hardcoded language.
ALERT_MAIL = {
    "en": {
        "subject": "[Jarvis] Google OAuth: re-authentication required",
        "no_token": "The Google token file was not found. Manual re-authentication is required.\nExpected file: ",
        "no_refresh": "The Google token is expired but no refresh_token is available. Manual re-authentication is required.",
        "revoked": "The Google refresh token has been revoked (invalid_grant). Manual re-authentication is required before Jarvis can access Gmail/Calendar again.\nDetail: ",
    },
    "fr": {
        "subject": "[Jarvis] Google OAuth : ré-authentification requise",
        "no_token": "Le fichier de token Google est introuvable. Une ré-authentification manuelle est requise.\nFichier attendu : ",
        "no_refresh": "Le token Google est expiré mais aucun refresh_token n'est disponible. Une ré-authentification manuelle est requise.",
        "revoked": "Le refresh token Google a été révoqué (invalid_grant). Une ré-authentification manuelle est requise avant que Jarvis ne puisse à nouveau accéder à Gmail/Calendrier.\nDétail : ",
    },
}


def _html_escape(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _build_alert_body(kind, detail, lang):
    """Build an HTML alert body plus a plain-text fallback for the platform
    multipart/alternative transport."""
    t = ALERT_MAIL.get(lang, ALERT_MAIL["en"])
    plain = t[kind] + detail
    html = (
        "<html><body style='font-family: sans-serif; max-width: 720px;'>"
        f"<h2>{_html_escape(t['subject'])}</h2>"
        "<p>"
        + _html_escape(plain).replace("\n", "<br>\n")
        + "</p>"
        "</body></html>"
    )
    return html, plain


def send_alert_email(kind, detail=""):
    """Send an alert email to support_email (never WhatsApp), debounced to at
    most one email per ALERT_DEBOUNCE_SECONDS. The email language follows
    SYSTEM_DEFAULT_LANGUAGE. Returns True if sent."""
    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "ops"))
        from system_check import send_support_email
    except Exception as e:
        log(f"WARN: cannot import send_support_email: {e}")
        return False
    st = _alert_state()
    now = time.time()
    if st.get("last_sent") and now - st.get("last_sent", 0) < ALERT_DEBOUNCE_SECONDS:
        log("INFO: alert email already sent recently; skipping (debounce)")
        return False
    lang = system_language()
    t = ALERT_MAIL.get(lang, ALERT_MAIL["en"])
    html_body, text_body = _build_alert_body(kind, detail, lang)
    rc = send_support_email(t["subject"], html_body, html=True, text_body=text_body)
    if rc == 0:
        ALERT_STATE.write_text(json.dumps({"last_sent": now}))
        log("ALERT_EMAIL: sent to support_email")
        return True
    log("WARN: alert email send failed")
    return False


def load_tokens():
    if not TOKEN_FILE.exists():
        return None
    return json.loads(TOKEN_FILE.read_text())


def refresh(tok, secret):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials(
        token=tok.get("access_token"),
        refresh_token=tok.get("refresh_token"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=secret["client_id"],
        client_secret=secret["client_secret"],
        scopes=tok.get("scope", "").split(),
    )
    creds.refresh(Request())
    return creds

def _openclaw_argv(*args):
    """Return the OpenClaw CLI argv, preferring node24 + dist entrypoint.

    The systemd-user PATH may lack the OpenClaw bin dir, so `shutil.which("openclaw")`
    returns None there and the MCP runtime is never reloaded after a token refresh.
    The gateway itself runs under a specific Node runtime, so every local
    helper must invoke the CLI the same way (see scripts/lib/openclaw_infer.py).
    """
    from pathlib import Path
    node24 = Path(os.environ.get("JARVIS_NODE24", shutil.which("node") or "node"))
    dist = Path(os.environ.get("OPENCLAW_DIST", "/usr/local/lib/node_modules/openclaw/dist/index.js"))
    if node24.exists() and dist.exists():
        return [str(node24), str(dist), *args]
    bindir = Path(shutil.which("openclaw") or "openclaw")
    return [str(bindir), *args]


def _reload_mcp():
    """Reload the OpenClaw MCP runtime so mcp-google picks up the fresh token.

    Guard against versions of OpenClaw that do not expose `mcp reload`: in that
    case there is nothing to reload, so log a short info line and continue.
    """
    import subprocess
    argv = _openclaw_argv("mcp", "--help")
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        if r.returncode != 0 or "reload" not in (r.stdout + r.stderr):
            log("INFO: openclaw mcp has no reload subcommand in this version; skipping MCP reload")
            return
        r = subprocess.run(_openclaw_argv("mcp", "reload"), capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            log("MCP runtime reloaded after token refresh")
        else:
            log(f"WARN: MCP reload failed ({r.returncode}): {r.stderr.strip()[:200]}")
    except Exception as e:
        log(f"WARN: MCP reload error: {e}")




def main():
    tok = load_tokens()
    if not tok:
        log("ALERT: no token file found at " + str(TOKEN_FILE) + " — re-auth required")
        send_alert_email("no_token", str(TOKEN_FILE))
        return 3

    secret = json.loads(CLIENT_SECRET.read_text())["installed"]
    expiry = tok.get("expiry_date")
    expired = expiry is None or dt.datetime.now().timestamp() * 1000 >= expiry - REFRESH_MARGIN_SECONDS * 1000

    if not expired:
        log("OK: token valid, no action")
        return 0

    if not tok.get("refresh_token"):
        log("ALERT: token expired but no refresh_token — re-auth required")
        send_alert_email("no_refresh")
        return 3

    try:
        creds = refresh(tok, secret)
        new_tok = {
            "access_token": creds.token,
            "refresh_token": creds.refresh_token or tok.get("refresh_token"),
            "scope": creds.scopes and " ".join(creds.scopes) or tok.get("scope", ""),
            "token_type": "Bearer",
            "expiry_date": int(creds.expiry.timestamp() * 1000) if creds.expiry else None,
        }
        TOKEN_FILE.write_text(json.dumps(new_tok, indent=2))
        log("REFRESHED: token refreshed and rewritten")
        # The refresh rotates the refresh_token. The mcp-google runtime keeps
        # the OLD refresh_token in memory; when the access token later expires
        # it would refresh with the rotated token -> invalid_grant -> 401.
        # Reload the MCP runtime so it picks up the fresh token now.
        _reload_mcp()
        return 2
    except Exception as e:
        msg = str(e)
        if "invalid_grant" in msg:
            log("ALERT: refresh token revoked (invalid_grant) — re-auth required")
            send_alert_email("revoked", msg[:300])
            return 3
        log(f"ERROR: refresh failed: {msg}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
