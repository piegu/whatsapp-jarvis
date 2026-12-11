"""Shared e-mail transport for Jarvis: the platform sendEmail API.

Every e-mail Jarvis sends (alerts, reports, watch digests) goes through the
VM's platform API, so the sender address is the VM account's e-mail. This
keeps the sender identity tied to the instance, not to a personal Gmail
account, and stays portable: on a cloned VM the platform account e-mail of
that VM is the sender automatically.
"""
from __future__ import annotations

import html as _html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]

def _instance():
    try:
        return json.loads((WORKSPACE / "instance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _platform_env():
    """Read ABACUS_API_KEY / ABACUS_API_BASE_URL from env or the profile script."""
    env = dict(os.environ)
    profile = Path("/etc/profile.d/abacusai.sh")
    try:
        for line in profile.read_text().splitlines():
            m = re.match(
                r"\s*export\s+(ABACUS_API_KEY|ABACUS_API_BASE_URL)=['\"]?([^'\"]+)['\"]?\s*$", line
            )
            if m:
                env.setdefault(m.group(1), m.group(2))
    except OSError:
        pass
    return env


def html_to_text(html_body):
    """Minimal HTML-to-text fallback for clients that do not render HTML.

    Kept here so every sender uses the same rule: keep line structure, strip
    tags, unescape entities, normalize space.
    """
    t = re.sub(r"(?is)<br\s*/?>", "\n", html_body)
    t = re.sub(r"(?is)</(p|div|h[1-6]|li|ul|ol|blockquote|pre)>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = _html.unescape(t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def send_platform_email(subject, body, to_email, *, html=False, text_body=None):
    """Send a Jarvis e-mail through the platform sendEmail API.

    html=False: sends a plain-text body.
    html=True: sends an HTML e-mail — the platform API takes the HTML
    directly in `body` with `isHtml=true`. The `bodyHtml` parameter is NOT
    a supported HTML body field (the API rejects it as an attachment
    format), so a separate plain-text fallback cannot be delivered in the
    same message; `text_body` is accepted for API compatibility but is not
    sent. When the platform hourly quota is exhausted (HTTP 409
    QuotaExceededError), the message is queued on disk and retried by the
    email-queue flusher so no e-mail is lost.
    Returns 0 on success, 1 on failure. Raises ValueError when
    configuration is missing (no recipient, no API key).
    """
    if not to_email:
        raise ValueError("no recipient e-mail configured")
    env = _platform_env()
    key = env.get("ABACUS_API_KEY", "")
    base = env.get("ABACUS_API_BASE_URL", "https://api.abacus.ai")
    if not key:
        raise ValueError("ABACUS_API_KEY not available")
    params = {
        "email": to_email,
        "subject": subject,
        "body": body,
        "isHtml": "true" if html else "false",
    }
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(
        base + "/api/sendEmail",
        data=data,
        headers={"apiKey": key, "User-Agent": "jarvis-email-transport"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = json.loads(r.read() or b"{}")
            ok = r.status == 200 and not payload.get("error")
    except urllib.error.HTTPError as e:
        if e.code == 409:
            _queue_email(subject, body, to_email, html)
            print("platform sendEmail quota exceeded; message queued", file=sys.stderr)
            return 1
        print(f"ERROR: platform sendEmail failed: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"ERROR: platform sendEmail failed: {e}", file=sys.stderr)
        return 1
    return 0 if ok else 1


QUEUE_DIR = WORKSPACE / "logs" / "email-queue"


def _queue_email(subject, body, to_email, html):
    """Persist a message that hit the hourly quota, for later retry."""
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    entry = {
        "queued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "subject": subject,
        "body": body,
        "to_email": to_email,
        "html": bool(html),
    }
    path = QUEUE_DIR / f"{stamp}-{os.getpid()}.json"
    path.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")


def flush_email_queue():
    """Retry queued messages (oldest first). Returns number sent."""
    if not QUEUE_DIR.is_dir():
        return 0
    sent = 0
    for path in sorted(QUEUE_DIR.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            continue
        rc = send_platform_email(
            entry["subject"], entry["body"], entry["to_email"], html=entry.get("html", False)
        )
        if rc == 0:
            path.unlink(missing_ok=True)
            sent += 1
        else:
            break  # still rate-limited; stop to avoid burning quota on failures
    return sent


def send_instance_email(subject, body, field="support_email", *, html=False, text_body=None):
    """Send to the instance.json address given by `field` (support_email,
    report_email, user_email). Returns 0 on success, 1 on failure."""
    return send_platform_email(subject, body, _instance().get(field), html=html, text_body=text_body)
