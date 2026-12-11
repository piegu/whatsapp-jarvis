#!/usr/bin/env python3
"""Shared CDP helpers for driving the OpenClaw browser (no external deps).

Extracted from scripts/credentials/vault_fill.py so the recipe replay engine
can navigate, click, fill, wait and evaluate against the browser over the same
minimal WebSocket client. The model never sees secret values; it only passes
handles and step descriptors.
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import urllib.request
from urllib.parse import urlsplit

CDP_DEFAULT = 18800

# URLs matching this pattern are treated as login pages: cookies are
# automatically cleared before navigating to them.
LOGIN_HINT_RE = re.compile(r"login|signin|sign-in|connexion|auth", re.IGNORECASE)


def cdp_http(port: int, path: str) -> list:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def find_page(port: int):
    """Return the first real browser page (skip browser_ui / omnibox popups)."""
    pages = cdp_http(port, "/json")
    for p in pages:
        if p.get("type") == "page" and not p.get("url", "").startswith("chrome://"):
            return p
    return None


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def ws_send(ws_url: str, method: str, params: dict, timeout: float = 15.0):
    """Minimal CDP WebSocket client (no external deps)."""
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


def eval_js(page, expression: str, timeout: float = 15.0):
    """Evaluate a JS expression on the page and return its value."""
    ws = page["webSocketDebuggerUrl"]
    result = ws_send(ws, "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
    }, timeout=timeout)
    return (result.get("result") or {}).get("value")


def clear_cookies(page, timeout: float = 5.0):
    """Clear all browser cookies via CDP (Network.clearBrowserCookies)."""
    ws = page["webSocketDebuggerUrl"]
    ws_send(ws, "Network.clearBrowserCookies", {}, timeout=timeout)


def navigate(page, url: str, timeout: float = 20.0):
    """Navigate the current page to a URL and wait for load."""
    ws = page["webSocketDebuggerUrl"]
    ws_send(ws, "Page.navigate", {"url": url}, timeout=timeout)
    # Give the page a moment to start loading, then wait for a settled state.
    import time
    time.sleep(1.5)
    try:
        eval_js(page, "document.readyState", timeout=5)
    except Exception:
        pass


def wait_ms(ms: int):
    import time
    time.sleep(ms / 1000.0)


def click_selector(page, selector: str, timeout: float = 10.0) -> bool:
    """Click the first element matching a CSS selector. Returns True if clicked."""
    js = r"""
    (function (sel) {
      const el = document.querySelector(sel);
      if (!el) return false;
      el.scrollIntoView({block:'center'});
      el.click();
      return true;
    })
    """
    return bool(eval_js(page, f"({js})({json.dumps(selector)})", timeout=timeout))


def fill_selector(page, selector: str, value: str, timeout: float = 10.0) -> bool:
    """Set the value of the first input matching a CSS selector. Returns True."""
    js = r"""
    (function (sel, value) {
      const el = document.querySelector(sel);
      if (!el) return false;
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement : HTMLInputElement;
      const setter = Object.getOwnPropertyDescriptor(proto.prototype, 'value').set;
      setter.call(el, value);
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    })
    """
    return bool(eval_js(page, f"({js})({json.dumps(selector)},{json.dumps(value)})", timeout=timeout))


def wait_selector(page, selector: str, timeout_ms: int = 15000) -> bool:
    """Poll until a CSS selector exists (or timeout). Returns True if found."""
    import time
    deadline = time.time() + timeout_ms / 1000.0
    js = r"(function (sel) { return !!document.querySelector(sel); })"
    while time.time() < deadline:
        try:
            if eval_js(page, f"({js})({json.dumps(selector)})", timeout=5):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def page_url(page) -> str:
    """Return the page's current URL, re-read live from CDP.

    The page dict from /json is a snapshot; after a navigation it goes stale.
    Re-fetch the page list and match by id so the URL reflects reality.
    """
    pid = page.get("id")
    if pid:
        try:
            for p in cdp_http(CDP_DEFAULT, "/json"):
                if p.get("id") == pid:
                    return p.get("url", "")
        except Exception:
            pass
    return page.get("url", "")


def page_text(page, max_len: int = 2000) -> str:
    """Return a truncated text snapshot of the page body."""
    js = "document.body ? document.body.innerText.slice(0, %d) : ''" % max_len
    try:
        return str(eval_js(page, js, timeout=5) or "")
    except Exception:
        return ""
