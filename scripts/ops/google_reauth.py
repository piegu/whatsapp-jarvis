#!/usr/bin/env python3
"""
google_reauth.py -- Automated Google OAuth re-auth for Jarvis.

Purpose: make the painful manual OAuth flow as simple as possible. When the
Google refresh token is revoked (invalid_grant), the operator/user runs this
script and it:
  1. Starts the (patched) mcp-google auth server on a free port (3000-3004).
  2. Extracts the consent URL from the served page.
  3. Opens it in the VM's Chrome (Computer view) automatically.
  4. Polls tokens.json until it is rewritten (auth completed) or a timeout.
  5. Stops the auth server and reports success/failure.

The user still has to click "Connect Google Workspace" -> "Advanced" ->
"Go to (unsafe)" -> "Allow" in the browser: that final consent click is a
Google security requirement that cannot be automated (especially in test mode).

Usage:
  python3 google_reauth.py [--timeout 600] [--no-browser]

Exit codes: 0 = success, 1 = failed/timeout.
"""
from pathlib import Path
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
TOKEN_FILE = Path.home() / ".config/google-calendar-mcp/tokens.json"
CLIENT_SECRET = WORKSPACE / "credentials" / "client_secret.json"
AUTH_SERVER_JS = WORKSPACE / "vendor" / "mcp-google" / "build" / "auth-server.js"
PORT_RANGE = range(3000, 3005)


def find_auth_server_js():
    """Locate the patched mcp-google auth-server.js (vendored, versioned)."""
    js = AUTH_SERVER_JS
    return js if js.exists() else None


def start_auth_server(js_path):
    """Start the auth server on the first free port; return (proc, port, already_valid).

    already_valid=True means the token is still valid, so the auth server exits
    immediately with "Authentication successful." and no re-auth is needed.
    """
    env = dict(os.environ)
    env["GOOGLE_OAUTH_CREDENTIALS"] = str(CLIENT_SECRET)
    for port in PORT_RANGE:
        proc = subprocess.Popen(
            ["/usr/bin/node", str(js_path)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        # give it a moment to bind or exit
        time.sleep(1.5)
        if proc.poll() is not None:
            out = proc.stdout.read().decode() if proc.stdout else ""
            proc.wait()
            if "Authentication successful" in out:
                return None, None, True
            continue
        try:
            urllib.request.urlopen(f"http://localhost:{port}/", timeout=3)
            return proc, port, False
        except Exception:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    return None, None, False


def extract_consent_url(port):
    html = urllib.request.urlopen(f"http://localhost:{port}/", timeout=5).read().decode()
    for line in html.splitlines():
        if "accounts.google.com" in line and "redirect_uri" in line:
            start = line.find("href=\"") + len("href=\"")
            end = line.find("\"", start)
            return line[start:end]
    return None


def open_browser(url):
    # Try the VM Chrome via the debug port first, else plain chrome.
    for cmd in (
        ["google-chrome-stable", "--user-data-dir=" + str(Path(__file__).resolve().parents[2] / "tmp" / "google-mcp-auth-chrome"), url],
        ["google-chrome", "--user-data-dir=" + str(Path(__file__).resolve().parents[2] / "tmp" / "google-mcp-auth-chrome"), url],
    ):
        if shutil.which(cmd[0]):
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return False


def wait_for_token(timeout):
    """Poll tokens.json until its mtime changes (auth completed)."""
    before = TOKEN_FILE.stat().st_mtime_ns if TOKEN_FILE.exists() else 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        if TOKEN_FILE.exists() and TOKEN_FILE.stat().st_mtime_ns != before:
            return True
        time.sleep(2)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    js = find_auth_server_js()
    if not js:
        print("ERROR: patched mcp-google auth-server.js not found in vendor/mcp-google/build.")
        return 1

    proc, port, already_valid = start_auth_server(js)
    if already_valid:
        print("INFO: Google token is still valid — no re-auth needed.")
        return 0
    if not proc:
        print("ERROR: could not start auth server on ports 3000-3004.")
        return 1

    url = extract_consent_url(port)
    if not url:
        print("ERROR: could not extract consent URL from auth server page.")
        proc.terminate()
        return 1

    print(f"Auth server started on port {port}.")
    print("Consent URL:")
    print(url)
    if not args.no_browser:
        opened = open_browser(url)
        print("Browser opened automatically." if opened else "Open the URL in the VM Chrome (Computer view).")
    print("Waiting for you to complete the Google consent (Advanced -> Go to (unsafe) -> Allow)...")

    ok = wait_for_token(args.timeout)
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except Exception:
        proc.kill()

    if ok:
        print("SUCCESS: token refreshed. Google Calendar + Gmail restored.")
        return 0
    print("TIMEOUT: no token written. Re-run when ready.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
