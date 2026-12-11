#!/usr/bin/env python3
"""Standalone Google OAuth flow for Jarvis (no-webkit, no PKCE dependency).

Serves http://localhost:3000/, shows a "Authorize Google" link that points to
redirect_uri=http://localhost:3000/oauth2callback, exchanges the code directly
with https://oauth2.googleapis.com/token using client_id/client_secret, then
writes ~/.config/google-calendar-mcp/tokens.json.
"""
import json, shutil, subprocess, sys, time, urllib.parse, urllib.request, threading, os, re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
REAL_CLIENT_SECRET = WORKSPACE / "credentials" / "client_secret.json"
REAL_TOKEN = Path.home() / ".config" / "google-calendar-mcp" / "tokens.json"
PORT = 3000
REDIRECT = f"http://localhost:{PORT}/oauth2callback"
SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.labels",
]
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"

def load_secret():
    secret = json.loads(REAL_CLIENT_SECRET.read_text())
    inst = secret.get("installed") or secret.get("web") or {}
    return inst

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/" or parsed.path == "/oauth2callback":
            qs = urllib.parse.parse_qs(parsed.query)
            code = (qs.get("code") or [None])[0]
            if code:
                self.finish_auth(code)
                return
            if parsed.path == "/":
                self.serve_root()
                return
        self.send_error(404, "Not found")

    def serve_root(self):
        inst = load_secret()
        params = {
            "response_type": "code",
            "client_id": inst["client_id"],
            "redirect_uri": REDIRECT,
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",
        }
        auth_url = AUTH_ENDPOINT + "?" + urllib.parse.urlencode(params)
        body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Jarvis Google Auth</title></head>
<body style="font-family:sans-serif;text-align:center;margin-top:4em">
<h1>Jarvis — Google Authorization</h1>
<p>Click below to authorize Google Calendar + Gmail for Jarvis.</p>
<p><a href="{auth_url}" style="font-size:1.2em">Authorize Google</a></p>
</body></html>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def finish_auth(self, code):
        inst = load_secret()
        data = urllib.parse.urlencode({
            "code": code,
            "client_id": inst["client_id"],
            "client_secret": inst["client_secret"],
            "redirect_uri": REDIRECT,
            "grant_type": "authorization_code",
        }).encode()
        req = urllib.request.Request(TOKEN_ENDPOINT, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                tok = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            err = e.read().decode(errors="replace")
            result["err"] = f"token endpoint {e.code}: {err}"
            body = f"<h1>Authentication Failed</h1><pre>{urllib.parse.quote(result['err'])}</pre>"
            self.send_response(500)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        result["tok"] = tok
        body = "<h1>Authentication Successful!</h1><p>You can close this window.</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())
        threading.Thread(target=self.server.shutdown, daemon=True).start()


result = {}

def main():
    if REAL_TOKEN.exists():
        shutil.copy(REAL_TOKEN, REAL_TOKEN.with_suffix(f".json.bak-{time.strftime('%Y%m%d-%H%M%S')}"))
    srv = HTTPServer(("0.0.0.0", PORT), Handler)
    print("Auth server started at", REDIRECT)
    print("Open http://localhost:3000/ in Chrome (VNC view).")
    chrome = shutil.which("google-chrome-stable") or shutil.which("google-chrome")
    if chrome:
        subprocess.Popen([chrome, "--user-data-dir=" + str(Path(__file__).resolve().parents[2] / "tmp" / "google-mcp-auth-standalone-chrome"), "--no-sandbox", "--disable-gpu", "http://127.0.0.1:3000/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("Chrome launched on :99.")
    timeout = 900
    if "--timeout" in sys.argv:
        timeout = int(sys.argv[sys.argv.index("--timeout") + 1])
    srv.timeout = 0.5
    start = time.time()
    while time.time() - start < timeout:
        srv.handle_request()
        if result:
            break
    srv.server_close()
    if result.get("err"):
        print("FAILED:", result["err"])
        return 1
    tok = result.get("tok")
    if not tok:
        print("TIMEOUT: no token obtained.")
        return 1
    if not tok.get("refresh_token"):
        print("WARNING: no refresh_token in response. Retry or revoke app access and re-run.")
        return 1
    REAL_TOKEN.write_text(json.dumps(tok, indent=2))
    print("SUCCESS: token written to", REAL_TOKEN)
    return 0

if __name__ == "__main__":
    sys.exit(main())
