# -*- coding: utf-8 -*-
"""Hourly 0-token email digest for Jarvis.

Keeps a rolling memory of inbox emails (metadata only, no bodies) and renders
a compact snapshot (system/digest/email.txt|json) so Jarvis can answer
"any urgent email?" without a live Gmail call. Read-only: never refreshes the
token, never sends, never modifies.
"""
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "email"))
from digest_common import DIGEST_DIR, TZ, WORKSPACE, atomic_write, fmt_local, load_json  # noqa: E402
def get_credentials():
	"""Gmail OAuth credentials from the shared Google token file (read-only)."""
	import json as _json
	from google.oauth2.credentials import Credentials
	token_file = Path.home() / ".config/google-calendar-mcp/tokens.json"
	secret_file = WORKSPACE / "credentials" / "client_secret.json"
	tok = _json.loads(token_file.read_text())
	if not tok.get("refresh_token"):
		raise RuntimeError("token file has no refresh_token; re-auth required")
	secret = _json.loads(secret_file.read_text())["installed"]
	return Credentials(
		token=tok["access_token"],
		refresh_token=tok["refresh_token"],
		token_uri="https://oauth2.googleapis.com/token",
		client_id=secret["client_id"],
		client_secret=secret["client_secret"],
		scopes=tok["scope"].split(),
	)

MEMORY = DIGEST_DIR / "email_memory.json"
QUALIFIED = WORKSPACE / "system" / "email" / "qualified.md"
LOG = WORKSPACE / "logs" / "email-digest.log"
KEEP_DAYS = 30
MAX_FETCH = 60
URGENT_RE = re.compile(r"urgent|urgente|asap|immediately|deadline|prazo|vence|expires?|expir|échéance|echeance|dernier rappel|final notice|payment|paiement|pagamento|boleto|facture|invoice|fatura|security alert|alerte de sécurité|alerta de segurança|action required|ação necessária|action requise", re.I)
BULK_RE = re.compile(r"no-?reply|noreply|newsletter|notifications?@|mailer|marketing|promo", re.I)


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def score(rec):
    s = 0
    if "IMPORTANT" in rec["labels"]:
        s += 2
    if URGENT_RE.search(rec["subj"]) or URGENT_RE.search(rec["snip"]):
        s += 2
    if rec["bulk"] or BULK_RE.search(rec["from"]):
        s -= 2
    else:
        s += 1
    return s


def read_qualified():
    out = {}
    try:
        for line in QUALIFIED.read_text().splitlines():
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) >= 5 and re.fullmatch(r"[0-9a-f]{12,20}", c[0]) and c[4].isdigit():
                out[c[0]] = (c[3], int(c[4]))
    except OSError:
        pass
    return out


def short_from(v):
    m = re.match(r'\s*"?([^"<]+?)"?\s*<', v)
    return (m.group(1) if m else v).strip()[:40]


def main():
    try:
        creds = get_credentials()
        from googleapiclient.discovery import build
        svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
        ids = [m["id"] for m in svc.users().messages().list(userId="me", q="in:inbox newer_than:3d", maxResults=100).execute().get("messages", [])]
        unread = {m["id"] for m in svc.users().messages().list(userId="me", q="in:inbox is:unread newer_than:14d", maxResults=200).execute().get("messages", [])}
    except Exception as e:
        log(f"ERROR gmail: {e}")
        return 1

    mem = load_json(MEMORY, {})
    fetched = 0
    for mid in ids:
        if mid in mem or fetched >= MAX_FETCH:
            continue
        try:
            meta = svc.users().messages().get(userId="me", id=mid, format="metadata", metadataHeaders=["From", "Subject", "List-Unsubscribe"]).execute()
        except Exception as e:
            log(f"ERROR get {mid}: {e}")
            continue
        fetched += 1
        h = {x["name"].lower(): x["value"] for x in meta.get("payload", {}).get("headers", [])}
        mem[mid] = {"t": int(meta.get("internalDate", "0") or 0), "from": h.get("from", ""), "subj": h.get("subject", ""),
                    "snip": meta.get("snippet", "")[:160], "labels": meta.get("labelIds", []), "bulk": "list-unsubscribe" in h}

    cutoff = (time.time() - KEEP_DAYS * 86400) * 1000
    mem = {k: v for k, v in mem.items() if v["t"] >= cutoff}
    for k, v in mem.items():
        v["unread"] = k in unread
        v["score"] = score(v)

    prev = load_json(DIGEST_DIR / "email.json", {})
    prev_at = prev.get("generated_at", 0)
    now = time.time()
    qual = read_qualified()
    rows = sorted(mem.items(), key=lambda kv: kv[1]["t"], reverse=True)
    unread_rows = [(k, v) for k, v in rows if v["unread"]]
    new_rows = [(k, v) for k, v in unread_rows if v["t"] > prev_at * 1000] if prev_at else []
    priority = [(k, v) for k, v in unread_rows if v["score"] >= 3 or qual.get(k, ("", 0))[1] >= 4]

    def line(k, v):
        q = qual.get(k)
        tag = f" [{q[0]} u{q[1]}]" if q else ""
        return f"- {fmt_local(v['t'])} | {short_from(v['from'])} | {v['subj'][:80]}{tag}"

    stamp = time.strftime("%d/%m %H:%M", time.localtime(now))
    out = [f"[EMAIL SNAPSHOT] generated {stamp} ({TZ.key}); unread inbox: {len(unread_rows)}; new since previous snapshot: {len(new_rows)}"]
    out.append("Priority unread:" if priority else "Priority unread: none")
    out += [line(k, v) for k, v in priority[:8]]
    if new_rows:
        out.append("New since previous snapshot:")
        out += [line(k, v) for k, v in new_rows[:8]]
    rest = [(k, v) for k, v in unread_rows if (k, v) not in priority and (k, v) not in new_rows]
    if rest:
        out.append("Other unread:")
        out += [line(k, v) for k, v in rest[:6]]
    out.append("[/EMAIL SNAPSHOT]")

    atomic_write(MEMORY, json.dumps(mem, ensure_ascii=False))
    atomic_write(DIGEST_DIR / "email.json", json.dumps({"generated_at": int(now), "prev_generated_at": prev_at, "unread": len(unread_rows),
                 "new": [k for k, _ in new_rows], "priority": [k for k, _ in priority]}, indent=1))
    atomic_write(DIGEST_DIR / "email.txt", "\n".join(out) + "\n")
    log(f"ok fetched={fetched} memory={len(mem)} unread={len(unread_rows)} new={len(new_rows)} priority={len(priority)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
