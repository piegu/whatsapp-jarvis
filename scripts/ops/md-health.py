#!/usr/bin/env python3
"""
md-health.py — Monitor + auto-condense OpenClaw workspace bootstrap markdown
files that exceed OpenClaw's native bootstrap size limits.

Verified against OpenClaw 2026.8.2 source (dist/*.js):
  - bootstrap files (workspace-CAteGiRq.js WORKSPACE_BOOTSTRAP_FILENAMES):
      AGENTS.md, SOUL.md, IDENTITY.md, USER.md, BOOTSTRAP.md, MEMORY.md
  - per-file limit : 20,000 chars (DEFAULT_BOOTSTRAP_MAX_CHARS=2e4)
  - USER.md limit  :  4,000 chars (USER_BOOTSTRAP_MAX_CHARS=4e3) via
                      isUserBootstrapFile()
  - total limit    : 60,000 chars (DEFAULT_BOOTSTRAP_TOTAL_MAX_CHARS=6e4)
  - overridable via agents.defaults.bootstrapMaxChars / bootstrapTotalMaxChars
    (NOT set in this config -> use native defaults)

OpenClaw truncates over-limit files in the injected context (AGENTS.md gets a
head/tail 75/25 trim + marker; others head+tail + marker). That silently drops
part of Jarvis's instructions on every turn. This script rewrites over-limit
bootstrap files under their limit so they are injected whole, keeping a
timestamped backup. memory/*.md and DREAMS.md are NOT bootstrap files and are
never touched by this script.

Safe / idempotent / non-destructive. Runs on a systemd user timer.
"""
import os, sys, datetime, json, shutil
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
BACKUP_SUFFIX = ".bak-mdhealth"

# Bootstrap filenames + their native char limits (see header).
# Only files that actually exist in the workspace are considered.
NATIVE_LIMITS = {
    "AGENTS.md": 20000,
    "SOUL.md": 20000,
    "IDENTITY.md": 20000,
    "USER.md": 4000,          # USER_BOOTSTRAP_MAX_CHARS
    "BOOTSTRAP.md": 20000,
    "MEMORY.md": 20000,       # DEFAULT_MEMORY_FILENAME
}
TOTAL_LIMIT = 60000
# Condense to a safety margin below the native limit, not right at it: an
# over-limit file rewritten to exactly `limit` chars would immediately exceed
# again on the next edit. Keep ~15% headroom so future appends don't re-trigger.
SAFE_FRACTION = 0.85

# We never auto-rewrite these, even if over-limit (curated by OpenClaw/user).
# MEMORY.md is managed by OpenClaw's memory runtime; if it ever exceeds the
# bootstrap limit, that is an OpenClaw-internal matter — flag it, don't rewrite.
NEVER_TOUCH = {"MEMORY.md"}


def log(msg):
    print(f"[{datetime.datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def collect_files():
    """Return [(abs_path, filename, limit), ...] for existing bootstrap files."""
    out = []
    for name, limit in NATIVE_LIMITS.items():
        p = os.path.join(WORKSPACE, name)
        if os.path.isfile(p):
            out.append((p, name, limit))
    return out


def condense_text(text, limit, filename):
    """Reduce text to <= limit chars preserving structure.

    Strategy (lossy but structure-preserving), ordered:
      1. Normalize whitespace: strip trailing spaces, collapse 3+ blank lines.
      2. If still over, drop whole trailing markdown sections (from the last
         header) until under limit, keeping a marker so the model knows content
         was condensed.
      3. Hard truncate at a safe boundary as last resort.
    """
    lines = text.split("\n")
    out = []
    blank = 0
    for ln in lines:
        s = ln.rstrip()
        if s.strip() == "":
            blank += 1
            if blank <= 2:
                out.append("")
            continue
        blank = 0
        out.append(s)
    text = "\n".join(out).strip("\n") + "\n"

    if len(text) <= limit:
        return text, False

    lines = text.split("\n")
    header_idx = [i for i, l in enumerate(lines) if l.startswith("#")]
    while len(text) > limit and header_idx:
        cut = header_idx[-1]
        marker = f"\n\n<!-- md-health: condensed from tail to fit limit {limit} chars -->\n"
        head = "\n".join(lines[:cut]).rstrip() + "\n"
        candidate = head + marker
        if len(candidate) <= limit:
            text = candidate
            break
        lines = lines[:cut]
        header_idx = header_idx[:-1]
        text = "\n".join(lines).rstrip() + "\n"

    if len(text) > limit:
        text = text[:limit]
        nl = text.rfind("\n")
        text = text[:nl] + "\n<!-- md-health: hard-truncated to limit -->\n"
    return text, True


def main():
    dry = "--dry-run" in sys.argv
    report = []
    total = 0
    changed = False

    files = collect_files()
    if not files:
        log("no bootstrap files found")
        return 0

    for path, name, limit in files:
        size = os.path.getsize(path)
        total += size
        entry = {"path": path, "size": size, "limit": limit, "status": "ok"}
        if size > limit and name in NEVER_TOUCH:
            entry["status"] = "over-limit-skipped"
            log(f"OVER-LIMIT (skipped, OpenClaw-curated): {name} = {size} chars (limit {limit})")
        elif size > limit:
            text = open(path, encoding="utf-8").read()
            safe_limit = max(1, int(limit * SAFE_FRACTION))
            new_text, truncated = condense_text(text, safe_limit, name)
            if truncated:
                if not dry:
                    bak = path + BACKUP_SUFFIX + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
                    shutil.copy2(path, bak)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(new_text)
                    changed = True
                    log(f"CONDENSED: {name} {size} -> {len(new_text)} chars (limit {limit}, safe target {safe_limit}); backup {bak}")
                else:
                    log(f"WOULD CONDENSE: {name} {size} -> {len(new_text)} chars (limit {limit}, safe target {safe_limit})")
                entry["status"] = "condensed"
                entry["new_size"] = len(new_text)
        report.append(entry)

    if total > TOTAL_LIMIT:
        log(f"WARNING: total bootstrap size {total} > {TOTAL_LIMIT} (native total limit)")

    if dry:
        print("REPORT:")
        for e in report:
            print(f"  {e['status']:20s} {e['size']:6d}/{e['limit']:<6d} {e['path']}")
        print(f"TOTAL: {total} chars (native total limit {TOTAL_LIMIT})")
    else:
        log(f"done. files={len(report)} changed={changed}")
    return 0 if not changed else 2


if __name__ == "__main__":
    sys.exit(main())
