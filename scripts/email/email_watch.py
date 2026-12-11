# -*- coding: utf-8 -*-
"""Email watcher: 0-token IMAP poller for Jarvis.

Detects NEW emails since a cursor and writes lightweight intake records to
system/email/intake/YYYY-MM-DD.jsonl. Deterministic, no LLM. Runs on a
systemd timer during wake hours only (night = nothing to do).

Reads IMAP credentials from the mcp-email-server config
(~/.config/mcp-email-server/config.toml) — the same account the email MCP
server uses. Read-only: never sends, never modifies, never deletes.

Design:
  - Cursor = highest internal date seen, in ms (stored in system/email/state.json).
  - IMAP SEARCH SINCE is date-granular (no time), so the poll fetches the last
    LOOKBACK_H hours bounded by MAX_RECORDS and filters precisely by cursor.
  - Never reads full bodies here (that is the LLM qualifier's job).
"""
import argparse
import email
import email.utils
import imaplib
import json
import ssl
import sys
import time
import tomllib
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
CONFIG = Path.home() / ".config" / "mcp-email-server" / "config.toml"
STATE = WORKSPACE / "system" / "email" / "state.json"
INTAKE_DIR = WORKSPACE / "system" / "email" / "intake"
LOG = WORKSPACE / "logs" / "email-watch.log"

LOOKBACK_H = 24
MAX_RECORDS = 50
MAILBOX = "INBOX"


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_state():
    if STATE.exists():
        try:
            return json.loads(STATE.read_text())
        except Exception:
            pass
    return {"cursor": 0}


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))


def get_imap_config():
    cfg = tomllib.loads(CONFIG.read_text())
    accounts = cfg.get("emails") or []
    if not accounts:
        raise RuntimeError("no accounts in mcp-email-server config")
    acc = accounts[0]
    inc = acc.get("incoming") or {}
    host = inc.get("host")
    port = int(inc.get("port", 993))
    user = inc.get("user_name")
    password = inc.get("password")
    if not (host and user and password):
        raise RuntimeError("incomplete IMAP config in mcp-email-server config")
    return host, port, user, password


def decode_hdr(value):
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def parse_internaldate_ms(meta: bytes):
    """Parse INTERNALDATE from an IMAP fetch response line, return ms or None."""
    try:
        idate = meta.split(b'INTERNALDATE "')[1].split(b'"')[0].decode()
        # IMAP format: "07-Nov-2026 09:30:00 +0000" (parsedate_to_datetime accepts it)
        return int(parsedate_to_datetime(idate).timestamp() * 1000)
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    try:
        host, port, user, password = get_imap_config()
    except Exception as e:
        log(f"ERROR config: {e}")
        return 1

    state = load_state()
    cursor = state.get("cursor", 0)

    ctx = ssl.create_default_context()
    try:
        imap = imaplib.IMAP4_SSL(host, port, ssl_context=ctx)
        imap.login(user, password)
        imap.select(MAILBOX, readonly=True)
    except Exception as e:
        log(f"ERROR imap: {e}")
        return 1

    try:
        # IMAP SINCE is date-granular; the cursor filter below does the precise cut.
        since_date = time.strftime("%d-%b-%Y", time.gmtime(time.time() - LOOKBACK_H * 3600))
        status, data = imap.search(None, f'(SINCE "{since_date}")')
        if status != "OK":
            log(f"ERROR search: {status}")
            return 1
        uids = data[0].split()
        # UID order is ascending; take the latest MAX_RECORDS.
        uids = uids[-MAX_RECORDS:]

        new_records = []
        new_cursor = cursor
        for uid in reversed(uids):
            status, msg_data = imap.fetch(uid, "(INTERNALDATE BODY.PEEK[HEADER])")
            if status != "OK" or not msg_data or not msg_data[0]:
                continue
            raw = msg_data[0]
            if not (isinstance(raw, tuple) and len(raw) > 1):
                continue
            internal_ts = parse_internaldate_ms(raw[0])
            if internal_ts is None or internal_ts <= cursor:
                continue
            msg = email.message_from_bytes(raw[1])
            rec = {
                "id": uid.decode(),
                "thread_id": (msg.get("Message-ID") or "").strip() or None,
                "internal_date": internal_ts,
                "from": decode_hdr(msg.get("From", "")),
                "subject": decode_hdr(msg.get("Subject", "")),
                "snippet": "",
                "seen": False,
            }
            new_records.append(rec)
            if internal_ts > new_cursor:
                new_cursor = internal_ts
    finally:
        try:
            imap.logout()
        except Exception:
            pass

    if not new_records:
        log(f"no new beyond cursor (cursor={cursor})")
        return 0

    if args.dry_run:
        log(f"DRY-RUN: would write {len(new_records)} record(s)")
        return 0

    INTAKE_DIR.mkdir(parents=True, exist_ok=True)
    day = time.strftime("%Y-%m-%d")
    intake_file = INTAKE_DIR / f"{day}.jsonl"
    with open(intake_file, "a") as f:
        for rec in new_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    state["cursor"] = new_cursor
    state["last_run_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    save_state(state)

    log(f"wrote {len(new_records)} new email(s) to {intake_file.name} (cursor {cursor}->{new_cursor})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
