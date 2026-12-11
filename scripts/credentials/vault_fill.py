#!/usr/bin/env python3
"""Server-side credential injection into the OpenClaw browser via CDP.

The model calls this with a handle only. This script:
  1. Resolves the secret from the encrypted vault (never printed).
  2. Connects to the OpenClaw browser CDP endpoint (default 127.0.0.1:18800).
  3. Verifies the active page origin matches the origin bound to the handle
     (origin binding) — refuses otherwise.
  4. Injects login/password into the matching fields via JS.
  5. Locks out autofill-sensitive fields (new-password / one-time-code).
  6. Returns only {filled_fields, origin, success} — values are redacted.

Usage:
  vault_fill.py <handle> [--cdp-port 18800] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vault import _load  # noqa: E402


CDP_DEFAULT = 18800
_cdp_port = CDP_DEFAULT

LOGIN_STATE_FILE = Path("/dev/shm") / f"jarvis-vault-login-{os.getuid()}.json"


def _mark_login_success(handle: str) -> None:
    """Record a verified successful injection for this handle (session marker).

    The browser-isolation-guard plugin reads this file to mechanically allow
    post-login navigation on the site. TTL is enforced by the guard (10 min).
    """
    try:
        import time
        data = {}
        if LOGIN_STATE_FILE.exists():
            data = json.loads(LOGIN_STATE_FILE.read_text())
        data[handle] = int(time.time() * 1000)
        LOGIN_STATE_FILE.write_text(json.dumps(data))
    except Exception:
        pass  # marker is best-effort; guard fails closed without it


def _cdp_http(port: int, path: str) -> list:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def _find_page(port: int):
    pages = _cdp_http(port, "/json")
    # Prefer a real page (type == "page"), skip browser_ui / omnibox popups.
    for p in pages:
        if p.get("type") == "page" and not p.get("url", "").startswith("chrome://"):
            return p
    return None


def _origin_of(url: str) -> str:
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _clear_cookies(port: int) -> None:
    """Clear all browser cookies via CDP (Network.clearBrowserCookies)."""
    pages = _cdp_http(port, "/json")
    for pg in pages:
        if pg.get("type") == "page" and not pg.get("url", "").startswith("chrome://"):
            try:
                _ws_send(pg["webSocketDebuggerUrl"], "Network.clearBrowserCookies", {}, timeout=5)
                return
            except Exception:
                continue


def _navigate_to(port: int, url: str) -> None:
    """Navigate the first real page to a URL via CDP Page.navigate."""
    pages = _cdp_http(port, "/json")
    for pg in pages:
        if pg.get("type") == "page" and not pg.get("url", "").startswith("chrome://"):
            try:
                _ws_send(pg["webSocketDebuggerUrl"], "Page.navigate", {"url": url}, timeout=15)
                import time
                time.sleep(2)
                return
            except Exception:
                continue


def _ws_send(ws_url: str, method: str, params: dict, timeout: float = 10.0):
    """Minimal CDP WebSocket client (no external deps)."""
    import base64
    import hashlib
    import os
    import socket
    import struct

    from urllib.parse import urlsplit

    u = urlsplit(ws_url)
    host, port = u.hostname, u.port or 80
    path = u.path or "/"
    key = base64.b64encode(os.urandom(16)).decode()
    sock = socket.create_connection((host, port), timeout=timeout)
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(req.encode())
    # Read HTTP upgrade response headers.
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("CDP websocket closed during handshake")
        buf += chunk
    headers, _ = buf.split(b"\r\n\r\n", 1)
    if b"101" not in headers.split(b"\r\n", 1)[0]:
        raise RuntimeError(f"CDP websocket upgrade failed: {headers.decode(errors='replace')}")

    msg_id = 1
    payload = json.dumps({"id": msg_id, "method": method, "params": params}).encode()
    # Server frames are masked by client; build a masked text frame.
    mask = os.urandom(4)
    length = len(payload)
    header = bytearray([0x81])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", length)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", length)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + mask + masked)

    # Read response frames until we get our id.
    while True:
        hdr = sock.recv(2)
        if len(hdr) < 2:
            raise RuntimeError("CDP websocket closed")
        opcode = hdr[0] & 0x0F
        ln = hdr[1] & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", sock.recv(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", sock.recv(8))[0]
        data = b""
        while len(data) < ln:
            data += sock.recv(ln - len(data))
        if opcode == 0x8:  # close
            sock.close()
            raise RuntimeError("CDP websocket closed by peer")
        if opcode == 0x1:  # text
            try:
                msg = json.loads(data.decode("utf-8"))
            except Exception:
                continue
            if msg.get("id") == msg_id:
                sock.close()
                if "error" in msg:
                    raise RuntimeError(f"CDP error: {msg['error']}")
                return msg.get("result", {})


def _inject(page, handle: str, entry: dict, dry_run: bool) -> dict:
    ws = page["webSocketDebuggerUrl"]
    url = page.get("url", "")
    actual_origin = _origin_of(url)
    bound_origin = entry.get("origin", "")

    if not bound_origin:
        raise SystemExit(f"Handle '{handle}' has no bound origin; refusing to inject.")
    login_url = entry.get("login_url", "")
    if actual_origin != bound_origin and not (
        login_url and actual_origin == _origin_of(login_url)
    ):
        raise SystemExit(
            f"Origin mismatch: page is '{actual_origin}' but handle '{handle}' "
            f"is bound to '{bound_origin}'. Refusing to inject."
        )

    # General rule: clear session cookies before navigating to the login URL,
    # so the login form is always shown (no stale-session redirect).
    if login_url:
        _clear_cookies(_cdp_port)
        if actual_origin != _origin_of(login_url):
            _navigate_to(_cdp_port, login_url)
            actual_origin = _origin_of(page.get("url", ""))

    login = entry.get("login", "")
    password = entry.get("password", "")

    js = r"""
    (function () {
      const login = arguments[0];
      const password = arguments[1];
      const locked = [];
      const filled = [];

      function setValue(el, value) {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement : HTMLInputElement;
        const setter = Object.getOwnPropertyDescriptor(proto.prototype, 'value').set;
        setter.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      }

      function isLocked(el) {
        const t = (el.getAttribute('type') || '').toLowerCase();
        const n = (el.getAttribute('name') || '').toLowerCase();
        const id = (el.getAttribute('id') || '').toLowerCase();
        const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
        return t === 'new-password' || t === 'one-time-code' ||
               n.includes('new-password') || n.includes('otp') || n.includes('2fa') ||
               id.includes('new-password') || id.includes('otp') || id.includes('2fa') ||
               auto === 'new-password' || auto === 'one-time-code';
      }

      function isLogin(el) {
        const t = (el.getAttribute('type') || '').toLowerCase();
        const n = (el.getAttribute('name') || '').toLowerCase();
        const id = (el.getAttribute('id') || '').toLowerCase();
        const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
        if (t === 'password' || t === 'new-password') return false;
        if (auto === 'username' || auto === 'email' || auto === 'login') return true;
        if (n.includes('user') || n.includes('login') || n.includes('email') ||
            n.includes('account')) return true;
        if (id.includes('user') || id.includes('login') || id.includes('email') ||
            id.includes('account')) return true;
        return false;
      }

      function isPassword(el) {
        const t = (el.getAttribute('type') || '').toLowerCase();
        const n = (el.getAttribute('name') || '').toLowerCase();
        const id = (el.getAttribute('id') || '').toLowerCase();
        if (t === 'password') return true;
        if (n.includes('pass') || id.includes('pass')) return true;
        return false;
      }

      const inputs = Array.from(document.querySelectorAll('input, textarea'))
        .filter(el => !el.disabled && !el.readOnly && el.type !== 'hidden');

      let loginEl = null, passEl = null;
      for (const el of inputs) {
        if (isLocked(el)) { locked.push(el.getAttribute('name') || el.getAttribute('id') || '?'); continue; }
        if (!loginEl && isLogin(el)) loginEl = el;
        if (!passEl && isPassword(el)) passEl = el;
      }
      if (loginEl) { setValue(loginEl, login); filled.push('login'); }
      if (passEl) { setValue(passEl, password); filled.push('password'); }
      return { filled: filled, locked: locked };
    })
    """
    if dry_run:
        return {"filled_fields": [], "origin": actual_origin, "success": True,
                "dry_run": True, "locked": []}

    result = _ws_send(ws, "Runtime.evaluate", {
        "expression": f"({js})({json.dumps(login)},{json.dumps(password)})",
        "returnByValue": True,
    })
    value = (result.get("result") or {}).get("value") or {}
    filled = value.get("filled", [])
    return {
        "filled_fields": filled,
        "locked": value.get("locked", []),
        "origin": actual_origin,
        "success": bool(filled),
        "error": None if filled else "No login/password field found on the current page.",
    }


def main() -> None:
    p = argparse.ArgumentParser(description="Inject vault credentials via CDP")
    p.add_argument("handle")
    p.add_argument("--cdp-port", type=int, default=CDP_DEFAULT)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    global _cdp_port
    _cdp_port = args.cdp_port

    data = _load()
    entry = data["entries"].get(args.handle)
    if entry is None:
        raise SystemExit(f"No entry for handle '{args.handle}'.")

    page = _find_page(args.cdp_port)
    if page is None:
        raise SystemExit("No usable browser page found on CDP. Start the browser and open the site first.")

    result = _inject(page, args.handle, entry, args.dry_run)
    if result.get("success") and not args.dry_run:
        _mark_login_success(args.handle)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
