#!/usr/bin/env python3
"""Encrypted site-credentials vault for the Jarvis web agent.

Design goals (industry pattern: Muse / Dots / OpenInstinct):
  * The model NEVER sees the secrets. It only ever sees a handle + metadata.
  * Values are encrypted at rest (AES-256-GCM) with a local key file (0600).
  * Metadata (site, handle, origin, created/updated) stays in clear so the
    model can list what is available without touching any secret.
  * Injection happens server-side (see vault_fill.py), never in the model
    context.

Layout:
  <workspace>/credentials/sites/vault.json.enc   encrypted payload
  <workspace>/credentials/sites/.vault_key        local key (0600, gitignored)

CLI:
  vault.py init
  vault.py set <handle> --site <site> --origin <origin> --login <login> --password <password>
  vault.py get <handle>            # prints secret JSON (server-side use only)
  vault.py list                    # metadata only (safe for the model)
  vault.py set-metadata <handle> [--search-url <url>] [--home-url <url>]
  vault.py delete <handle>
"""

from __future__ import annotations

import argparse
import json
import re
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


CRED_DIR = Path(__file__).resolve().parent.parent.parent / "credentials" / "sites"
VAULT_FILE = CRED_DIR / "vault.json.enc"
KEY_FILE = CRED_DIR / ".vault_key"


def _key() -> bytes:
    if not KEY_FILE.exists():
        raise SystemExit(
            f"Vault key not found at {KEY_FILE}. Run `vault.py init` first."
        )
    return KEY_FILE.read_bytes()


def _load() -> dict:
    if not VAULT_FILE.exists():
        return {"version": 1, "entries": {}}
    raw = VAULT_FILE.read_bytes()
    if not raw:
        return {"version": 1, "entries": {}}
    nonce, ciphertext = raw[:12], raw[12:]
    key = _key()
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
    except Exception as exc:  # pragma: no cover - wrong key / corruption
        raise SystemExit(f"Failed to decrypt vault: {exc}")
    return json.loads(plaintext.decode("utf-8"))


def _save(data: dict) -> None:
    CRED_DIR.mkdir(parents=True, exist_ok=True)
    key = _key()
    nonce = secrets.token_bytes(12)
    plaintext = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, None)
    VAULT_FILE.write_bytes(nonce + ciphertext)
    os.chmod(VAULT_FILE, 0o600)


def _public(entry: dict) -> dict:
    """Metadata only — never includes login/password values."""
    return {
        "handle": entry.get("handle"),
        "site": entry.get("site"),
        "origin": entry.get("origin"),
        "login_url": entry.get("login_url"),
        "home_url": entry.get("home_url"),
        "search_url": entry.get("search_url"),
        "aliases": entry.get("aliases") or [],
        "created_at": entry.get("created_at"),
        "updated_at": entry.get("updated_at"),
    }


def _regen_sites() -> None:
    """Regenerate VAULT_SITES.md after any vault mutation (best-effort)."""
    try:
        script = Path(__file__).resolve().parent / "vault_sites.py"
        subprocess.run([sys.executable, str(script)], check=True,
                       capture_output=True, text=True, timeout=15)
    except Exception as exc:
        print(f"Warning: could not regenerate VAULT_SITES.md: {exc}",
              file=sys.stderr)

def _normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation for alias matching."""
    import unicodedata
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _default_aliases(entry: dict) -> list:
    """Mechanical alias candidates: handle, site name, domain derivatives."""
    out = []
    for value in (entry.get("handle"), entry.get("site")):
        if value:
            out.append(_normalize(value))
    origin = entry.get("origin") or ""
    host = origin.split("://", 1)[-1].split("/", 1)[0] if "://" in origin else origin.split("/", 1)[0]
    host = host.lower().removeprefix("www.")
    if host:
        out.append(host)
        base = host.split(".")[0]
        if base and base not in ("app", "secure", "www"):
            out.append(base)
    seen, uniq = set(), []
    for a in out:
        if a and a not in seen:
            seen.add(a)
            uniq.append(a)
    return uniq


def _ensure_aliases(entry: dict) -> None:
    """Merge mechanical aliases into an entry (never removes user aliases)."""
    merged = list(entry.get("aliases") or [])
    for a in _default_aliases(entry):
        if a not in merged:
            merged.append(a)
    entry["aliases"] = merged


def cmd_init() -> None:
    CRED_DIR.mkdir(parents=True, exist_ok=True)
    if KEY_FILE.exists():
        print(f"Key already exists: {KEY_FILE}")
        return
    key = secrets.token_bytes(32)
    KEY_FILE.write_bytes(key)
    os.chmod(KEY_FILE, 0o600)
    if not VAULT_FILE.exists():
        _save({"version": 1, "entries": {}})
    print(f"Vault initialised. Key: {KEY_FILE} (0600)")


def cmd_set(args) -> None:
    data = _load()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = {
        "handle": args.handle,
        "site": args.site,
        "origin": args.origin,
        "login": args.login,
        "password": args.password,
        "created_at": now,
        "updated_at": now,
    }
    login_url = getattr(args, "login_url", None)
    if not login_url:
        raise SystemExit(
            "login_url is OBLIGATORY: every vault entry must store the exact "
            "login-page URL (user-provided or discovered and validated)."
        )
    entry["login_url"] = login_url
    home_url = getattr(args, "home_url", None)
    if home_url:
        entry["home_url"] = home_url
    search_url = getattr(args, "search_url", None)
    if search_url:
        entry["search_url"] = search_url
    data["entries"][args.handle] = entry
    _ensure_aliases(entry)
    _save(data)
    _regen_sites()
    print(f"Stored handle '{args.handle}' for {args.site} (encrypted).")


def cmd_get(args) -> None:
    data = _load()
    entry = data["entries"].get(args.handle)
    if entry is None:
        raise SystemExit(f"No entry for handle '{args.handle}'.")
    print(json.dumps(entry, ensure_ascii=False))


def cmd_list(_args) -> None:
    data = _load()
    entries = [_public(e) for e in data["entries"].values()]
    print(json.dumps({"version": data.get("version", 1), "entries": entries},
                     ensure_ascii=False, indent=2))


def cmd_set_metadata(args) -> None:
    """Update public navigation metadata without replacing credentials."""
    data = _load()
    entry = data["entries"].get(args.handle)
    if entry is None:
        raise SystemExit(f"No entry for handle '{args.handle}'.")
    if args.search_url is not None:
        if "{query}" not in args.search_url:
            raise SystemExit("search_url must contain a {query} placeholder.")
        entry["search_url"] = args.search_url
    if args.home_url is not None:
        entry["home_url"] = args.home_url
    entry["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _ensure_aliases(entry)
    _save(data)
    _regen_sites()
    print(json.dumps(_public(entry), ensure_ascii=False))


def cmd_alias_add(args) -> None:
    """Add a user-supplied alias (normalized) to an entry."""
    data = _load()
    entry = data["entries"].get(args.handle)
    if entry is None:
        raise SystemExit(f"No entry for handle '{args.handle}'.")
    alias = _normalize(args.alias)
    if not alias:
        raise SystemExit("Alias must not be empty after normalization.")
    aliases = list(entry.get("aliases") or [])
    if alias not in aliases:
        aliases.append(alias)
    entry["aliases"] = aliases
    entry["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _save(data)
    _regen_sites()
    print(json.dumps(_public(entry), ensure_ascii=False))


def cmd_delete(args) -> None:
    data = _load()
    if args.handle not in data["entries"]:
        raise SystemExit(f"No entry for handle '{args.handle}'.")
    del data["entries"][args.handle]
    _save(data)
    _regen_sites()
    print(f"Deleted handle '{args.handle}'.")


def main() -> None:
    p = argparse.ArgumentParser(description="Encrypted site-credentials vault")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Create vault + local key")

    s = sub.add_parser("set", help="Store a credential (encrypted)")
    s.add_argument("handle")
    s.add_argument("--site", required=True)
    s.add_argument("--origin", required=True)
    s.add_argument("--home-url", dest="home_url", default=None)
    s.add_argument("--search-url", dest="search_url", default=None,
                   help="Site search-engine URL; use {query} placeholder for the search terms")
    s.add_argument("--login", required=True)
    s.add_argument("--password", required=True)
    s.add_argument("--login-url", dest="login_url", default=None)
    s.set_defaults(func=cmd_set)

    g = sub.add_parser("get", help="Print a secret (server-side only)")
    g.add_argument("handle")
    g.set_defaults(func=cmd_get)

    l = sub.add_parser("list", help="List metadata only (model-safe)")
    l.set_defaults(func=cmd_list)

    m = sub.add_parser("set-metadata", help="Update navigation metadata without credentials")
    m.add_argument("handle")
    m.add_argument("--search-url", dest="search_url", default=None)
    m.add_argument("--home-url", dest="home_url", default=None)
    m.set_defaults(func=cmd_set_metadata)

    a = sub.add_parser("alias-add", help="Add a user-supplied alias to an entry")
    a.add_argument("handle")
    a.add_argument("alias")
    a.set_defaults(func=cmd_alias_add)

    d = sub.add_parser("delete", help="Delete an entry")
    d.add_argument("handle")
    d.set_defaults(func=cmd_delete)

    args = p.parse_args()
    if args.cmd == "init":
        cmd_init()
    else:
        args.func(args)


if __name__ == "__main__":
    main()
