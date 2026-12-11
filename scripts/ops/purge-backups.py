#!/usr/bin/env python3
"""Purge-backups.py - Jarvis/OpenClaw maintenance: remove stale backup/debug/log files.

Centralises the cleanup of files that accumulate in the Jarvis WhatsApp
agent / OpenClaw stack with no automatic retention. Pure stdlib, zero tokens,
no LLM.

Targets (dir, glob, max_age_days):
  - ~/.openclaw/*.bak*                            -> 30 days (openclaw.json snapshots)
  - ~/.openclaw/state/*.bak*                      -> 30 days (sqlite backups, keep latest)
  - ~/.openclaw/logs/stability/*.json             -> 7 days (gateway startup failures)
  - <workspace>/system/docs/*.bak-*          -> 30 days (RELEASES.md, SYSTEM.md snapshots)
  - <workspace>/*.bak-*                      -> 30 days (AGENTS.md, DREAMS.md, USER.md)
  - ~/tmp/wiki-backup/*.bak*                      -> 30 days
  - ~/.config/systemd/user/openclaw-gateway.service*  -> 30 days

Disk-maintenance layer (weekly coverage, integrated 2026-11-13):
  - ~/.openclaw/agents/*/agent/*.pre-startup-migration-*.bak, *.bak-haiku-cleanup-*, *.memory-reindex-*, *.pre-vacuum-*  -> 14 days
  - <workspace>/tmpdb/* and <workspace>/tr.sqlite (scratch DBs) -> 7 days
  - ~/.openclaw/tmp/* (incl. plugin-captures)  -> 14 days
  - ~/.codex/openrouter-guard/scrape_cap/*      -> 7 days (debug HTML)
  - ~/.codex/openrouter-guard/guard.log         -> truncate at 100 MB; guard.log.* -> 7 days
  - ~/.codex/sessions/YYYY/MM                   -> 45 days
  - ~/.codex/packages/app-server-daemon/releases -> keep newest only
  - ~/.abacusai/versions                        -> keep 2 newest
  - ~/.cache/ms-playwright/*, ~/.cache/uv/*     -> 30 days
  - ~/tmp/* and ~/tmp-restored-*  -> 14 days / 1 day
  - <workspace>/backups/state/jarvis-state-*  -> keep 7 newest, purge > 14 days
  - <workspace>/.cache/*, <workspace>/tmp/*  -> 14 days

Approval list (reported by e-mail, NEVER auto-deleted):
  - any file > 300 MB anywhere in $HOME (excluding known-good dirs)
  - any top-level dir > 2 GB
  - *pre-upgrade* archives older than 3 days

Safety:
  - --dry-run (default): print what would be removed, delete nothing.
  - --apply: actually delete/rotate.
  - openclaw.sqlite.bak: always keeps the newest backup, if any.
  - Never touches .venv / node_modules / the live openclaw.sqlite / config / credentials.
  - Logs every action to <workspace>/logs/purge-backups.log (UTC).

Usage:
  python3 purge-backups.py            # dry-run
  python3 purge-backups.py --apply    # execute
"""
import argparse
import glob
import json
import os
import shutil
import sys
import time
from pathlib import Path

HOME = Path.home()
WS = Path(__file__).resolve().parent.parent.parent
LOG_PATH = WS / "logs" / "purge-backups.log"

# (directory, glob, max_age_days)
TARGETS = [
    (HOME / ".openclaw", "*.bak*", 30),
    (HOME / ".openclaw" / "state", "*.bak*", 30),
    (HOME / ".openclaw" / "logs" / "stability", "*.json", 7),
    (WS / "system" / "docs", "*.bak-*", 30),
    (WS, "*.bak-*", 30),
    (HOME / "tmp" / "wiki-backup", "*.bak*", 30),
    (HOME / ".config" / "systemd" / "user", "openclaw-gateway.service*", 30),
]

EXCLUDE_DIRS = {".venv", "node_modules", "__pycache__"}

# Approval-list scan: skip these parts when looking for oversized files.
APPROVAL_EXCLUDE_PARTS = {
    ".venv", "node_modules", "__pycache__", "models", "media", "assets",
    "vendor", "backups", "tmp", ".cache", ".Trash", ".Trash-1000",
    "logs", "dist", "build",
}
APPROVAL_FILE_MIN = 300 * 2**20
APPROVAL_DIR_MIN = 2 * 2**30


def _log(msg):
    line = "%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), msg)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a") as f:
            f.write(line)
    except OSError:
        pass
    print(line.rstrip())


def _older_than(path, days):
    try:
        age = time.time() - path.stat().st_mtime
        return age > days * 86400
    except OSError:
        return False


def _keep_newest(directory, pattern):
    """Return the newest file matching pattern (to protect), or None."""
    if not directory.is_dir():
        return None
    files = [p for p in directory.glob(pattern) if p.is_file()]
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def _purge_dir(directory, pattern, days, apply, keep_newest=False):
    if not directory.is_dir():
        return 0, 0
    newest = _keep_newest(directory, pattern) if keep_newest else None
    removed = 0
    kept = 0
    for p in sorted(directory.glob(pattern)):
        if any(part in EXCLUDE_DIRS for part in p.parts):
            continue
        if not p.is_file():
            continue
        if newest is not None and p == newest:
            kept += 1
            continue
        if not _older_than(p, days):
            kept += 1
            continue
        if apply:
            try:
                p.unlink()
                _log("REMOVED %s" % p)
            except OSError as e:
                _log("ERROR %s: %s" % (p, e))
        else:
            _log("WOULD-REMOVE %s" % p)
        removed += 1
    return removed, kept


def _tree_size(path):
    total = 0
    for r, _, fs in os.walk(path, onerror=lambda e: None):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return total


def _rm_path(path, apply, removed):
    """Remove a file or directory (or simulate in dry-run), recording its size."""
    sz = _tree_size(path) if path.is_dir() else path.stat().st_size
    if apply:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                path.unlink()
            except OSError as e:
                _log("ERROR %s: %s" % (path, e))
                return 0
    removed.append((str(path), sz))
    label = ("REMOVED-DIR " if path.is_dir() else "REMOVED ") if apply else "WOULD-REMOVE "
    _log(label + str(path))
    return sz


def _disk_maintenance(apply):
    """VM-level cleanup: caches, sessions, releases, tmp, baks, oversized logs."""
    removed = []

    def purge_matching(patterns, days, keep_newest_n=0):
        files = []
        for pat in patterns:
            files.extend(glob.glob(pat))
        files = [Path(f) for f in files if os.path.lexists(f)]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        if keep_newest_n:
            files = files[keep_newest_n:]
        for p in files:
            if _older_than(p, days):
                _rm_path(p, apply, removed)

    def purge_children(parent, days):
        if not parent.is_dir():
            return
        for child in sorted(parent.iterdir()):
            if _older_than(child, days):
                _rm_path(child, apply, removed)

    # 1. openclaw sqlite baks / reindex leftovers (any agent)
    purge_matching([
        str(HOME / ".openclaw/agents/*/agent/*.pre-startup-migration-*.bak"),
        str(HOME / ".openclaw/agents/*/agent/*.bak-haiku-cleanup-*"),
        str(HOME / ".openclaw/agents/*/agent/*.memory-reindex-*"),
        str(HOME / ".openclaw/agents/*/agent/*.pre-vacuum-*"),
    ], days=14)
    # 1b. workspace scratch DBs (JARVIS-FIX 2026-11-19)
    purge_matching([str(WS / "tmpdb/*"), str(WS / "tr.sqlite")], days=7)
    # 2. openclaw tmp (incl. plugin-captures)
    purge_children(HOME / ".openclaw" / "tmp", days=14)
    # 3. Optional external-tool cleanup is disabled by default.
    if os.environ.get("JARVIS_CLEAN_EXTERNAL_TOOLS") != "1":
        return removed
    # 3. guard debug + log rotation
    purge_matching([str(HOME / ".codex/openrouter-guard/scrape_cap/*")], days=7)
    guard_log = HOME / ".codex/openrouter-guard/guard.log"
    if guard_log.exists() and guard_log.stat().st_size > 100 * 2**20:
        sz = guard_log.stat().st_size
        if apply:
            with open(guard_log, "w") as f:
                f.truncate(0)
            removed.append((str(guard_log), sz))
            _log("TRUNCATED %s (%.0f MB)" % (guard_log, sz / 2**20))
        else:
            _log("WOULD-TRUNCATE %s (%.0f MB)" % (guard_log, sz / 2**20))
    purge_matching([str(HOME / ".codex/openrouter-guard/guard.log.*")], days=7)
    # 4. codex sessions older than 45 days
    for d in glob.glob(str(HOME / ".codex/sessions/*/*")):
        if _older_than(Path(d), 45):
            _rm_path(Path(d), apply, removed)
    # 5. daemon releases: keep newest
    rel = sorted(glob.glob(str(HOME / ".codex/packages/app-server-daemon/releases/*")))
    for p in rel[:-1]:
        _rm_path(Path(p), apply, removed)
    # 6. abacusai versions: keep 2 newest
    ver = sorted(glob.glob(str(HOME / ".abacusai/versions/*")))
    for p in ver[:-2]:
        _rm_path(Path(p), apply, removed)
    # 7. playwright + uv caches
    purge_matching([
        str(HOME / ".cache/ms-playwright/*"),
        str(HOME / ".cache/uv/*"),
    ], days=30)
    # 8. ~/tmp + restore scratch
    for d in glob.glob(str(HOME / "tmp/*")) + glob.glob(str(HOME / "tmp-restored-*")):
        p = Path(d)
        if _older_than(p, 1 if "tmp-restored" in d else 14):
            _rm_path(p, apply, removed)
    # 9. jarvis state backups: keep 7 newest, purge > 14 days beyond that
    purge_matching([str(WS / "backups/state/jarvis-state-*.enc")], days=14, keep_newest_n=7)
    # 10. workspace caches
    for base in [WS / ".cache", WS / "tmp"]:
        purge_children(base, days=14)
    return removed


def _approval_list():
    """Oversized items that need the owner's decision. Never auto-deleted."""
    out = []
    for r, dirs, fs in os.walk(HOME, onerror=lambda e: None):
        dirs[:] = [d for d in dirs
                   if d not in APPROVAL_EXCLUDE_PARTS and not d.startswith(".cache")]
        for f in fs:
            p = os.path.join(r, f)
            try:
                sz = os.path.getsize(p)
            except OSError:
                continue
            if sz > APPROVAL_FILE_MIN:
                out.append((p, sz))
    for d in sorted(glob.glob(str(HOME / "*"))):
        p = Path(d)
        if p.is_dir() and p.name not in APPROVAL_EXCLUDE_PARTS:
            sz = _tree_size(p)
            # The workspace itself is expected to be large; only flag abnormal
            # growth (12 GB), not its normal size.
            threshold = 12 * 2**30 if p.resolve() == WS.resolve() else APPROVAL_DIR_MIN
            if sz > threshold:
                out.append((d + "/", sz))
    return out


STATE_PATH = WS / "logs" / "purge-last-run.json"
ACK_PATH = WS / "logs" / "purge-approval-ack.json"


def _load_ack():
    try:
        return {a["path"]: a["size_gb"] for a in json.loads(ACK_PATH.read_text())}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _ack_new_items(approval):
    """Record the current approval list as acknowledged (owner decision made)."""
    ACK_PATH.parent.mkdir(parents=True, exist_ok=True)
    ACK_PATH.write_text(json.dumps(
        [{"path": p, "size_gb": round(s / 2**30, 1)} for p, s in approval], indent=1))
    _log("approval acked: %d item(s)" % len(approval))


def _unacked(approval):
    """Keep only items never acked, or that grew >1 GB since the last ack
    (sizes fluctuate with cache churn; only real growth re-alerts)."""
    ack = _load_ack()
    return [(p, s) for p, s in approval
            if round(s / 2**30, 1) > ack.get(p, -1) + 1.0]


def _write_state(removed, approval, mode):
    """Write results to a state file consumed by system_check.py's daily
    back-office e-mail (no separate e-mail from this script)."""
    total = sum(s for _, s in removed)
    u = shutil.disk_usage(HOME)
    state = {
        "ts": time.time(),
        "mode": mode,
        "disk_used_pct": int(100 * u.used / u.total),
        "disk_free_gb": round(u.free / 2**30, 1),
        "freed_gb": round(total / 2**30, 2),
        "removed": [{"path": p, "size_mb": round(s / 2**20)} for p, s in sorted(removed, key=lambda x: -x[1])[:40]],
        "removed_more": max(0, len(removed) - 40),
        "approval": [{"path": p, "size_gb": round(s / 2**30, 1)} for p, s in sorted(approval, key=lambda x: -x[1])[:25]],
    }
    try:
        STATE_PATH.write_text(json.dumps(state, indent=1))
        _log("state written to %s" % STATE_PATH)
    except OSError as e:
        _log("state write failed: %s" % e)


def main():
    ap = argparse.ArgumentParser(description="Purge stale Jarvis/OpenClaw backup/debug/log files")
    ap.add_argument("--apply", action="store_true", help="actually delete (default: dry-run)")
    ap.add_argument("--ack", action="store_true",
                    help="acknowledge the current approval list (stops repeat alerts; "
                         "an item re-appears only if it grows)")
    args = ap.parse_args()

    mode = "APPLY" if args.apply else "DRY-RUN"
    _log("=== purge-backups (Jarvis) start [%s] ===" % mode)

    total_removed = 0
    for directory, pattern, days in TARGETS:
        keep_newest = (directory.name == "state" and pattern == "*.bak*")
        removed, kept = _purge_dir(directory, pattern, days, args.apply, keep_newest=keep_newest)
        total_removed += removed
        _log("  dir=%s pattern=%s days=%d removed=%d kept=%d" % (directory, pattern, days, removed, kept))

    removed_paths = _disk_maintenance(args.apply)
    approval = _approval_list()
    if args.ack:
        _ack_new_items(approval)
    if args.apply:
        _write_state(removed_paths, _unacked(approval), mode)

    _log("=== purge-backups (Jarvis) done [%s] total_actions=%d paths_freed=%.2f GB approval=%d ==="
         % (mode, total_removed, sum(s for _, s in removed_paths) / 2**30, len(approval)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
