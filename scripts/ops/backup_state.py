#!/usr/bin/env python3
"""Encrypted backup of Jarvis runtime state (0 token).

Contents: consistent copy of openclaw.sqlite, openclaw.json, agent configs (no
session transcripts), WhatsApp credentials, Google token, workspace sources
(no venv/models/logs), ops docs, systemd user units.
Encryption: AES-256-CBC + PBKDF2 with the key in ~/.config/jarvis-backup.key (0600).
Retention: 7 daily + 4 weekly (Sundays). Restore:
  openssl enc -d -aes-256-cbc -pbkdf2 -pass file:$HOME/.config/jarvis-backup.key -in X.tar.gz.enc | tar xz -C /restore/dir
"""
import datetime as dt
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

WS = Path(__file__).resolve().parent.parent.parent
HOME = Path.home()
OUT = WS / "backups" / "state"
KEY = HOME / ".config" / "jarvis-backup.key"
EXCLUDE_DIRS = {".venv", ".cache", "assets", "backups", "vendor", "logs", "node_modules", "__pycache__", ".git", "wiki-media", "models", "tmp"}


def ensure_key():
    if not KEY.exists():
        KEY.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(48))


def filt(ti):
    parts = set(Path(ti.name).parts)
    base = Path(ti.name).name
    # JARVIS-FIX 2026-11-19: skip stale agent-db snapshots (pre-vacuum /
    # pre-startup-migration / *.bak) and workspace scratch DBs that pushed the
    # nightly backup past the 500 MB guard.
    if base.startswith("openclaw-agent.sqlite.") or base == "tr.sqlite" or "tmpdb" in parts:
        return None
    if parts & EXCLUDE_DIRS or ti.name.endswith((".pyc", ".sqlite-wal", ".sqlite-shm")) or "/sessions/" in ti.name:
        return None
    return ti


def main():
    ensure_key()
    OUT.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now()
    name = f"jarvis-state-{now:%Y%m%d-%H%M}.tar.gz.enc"
    with tempfile.TemporaryDirectory(dir=str(OUT)) as tmp:
        tmp = Path(tmp)
        snap = tmp / "openclaw.sqlite"
        src = sqlite3.connect(f"file:{HOME}/.openclaw/state/openclaw.sqlite?mode=ro", uri=True)
        dst = sqlite3.connect(snap)
        src.backup(dst)
        dst.close()
        src.close()
        tar = tmp / "state.tar.gz"
        with tarfile.open(tar, "w:gz", compresslevel=6) as t:
            t.add(snap, arcname="openclaw.sqlite")
            for p, arc in (
                (HOME / ".openclaw" / "openclaw.json", "dot-openclaw/openclaw.json"),
                (HOME / ".openclaw" / "agents", "dot-openclaw/agents"),
                (HOME / ".openclaw" / "credentials", "dot-openclaw/credentials"),
                (HOME / ".config" / "google-calendar-mcp" / "tokens.json", "config/tokens.json"),
                (HOME / ".config" / "systemd" / "user", "systemd-user"),
                (WS / "system" / "docs", "system-docs"),
                (WS, "workspace"),
            ):
                if p.exists():
                    t.add(p, arcname=arc, filter=filt)
        out = OUT / name
        subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", f"file:{KEY}", "-in", str(tar), "-out", str(out)], check=True)
        out.chmod(0o600)
    (OUT / "LATEST").write_text(name)

    files = sorted(OUT.glob("jarvis-state-*.tar.gz.enc"))
    keep = set(files[-7:])
    weekly = [f for f in files if dt.datetime.strptime(f.name[13:21], "%Y%m%d").weekday() == 6]
    keep |= set(weekly[-4:])
    for f in files:
        if f not in keep:
            f.unlink()
    print(f"{now:%F %T} backup ok {name} {out.stat().st_size // 1024} KB; kept {len(keep)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
