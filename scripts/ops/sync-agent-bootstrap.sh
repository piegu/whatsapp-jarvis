#!/usr/bin/env bash
# sync-agent-bootstrap.sh - single-source sync of sub-agent bootstrap docs.
#
# Rule: AGENTS.md / TOOLS.md / VAULT_SITES.md are edited ONLY in
# <workspace>/agents/<id>/. This script copies them into
# ~/.openclaw/agents/<id>/agent/ as REGULAR files (OpenClaw rejects symlinks:
# "path must be a regular file"). Run by the openclaw-agent-sync.timer every
# 5 minutes; safe to run manually at any time.
set -euo pipefail

WS="${JARVIS_WORKSPACE:-$(cd "$(dirname "$0")/../.." && pwd)}"
OC="${OPENCLAW_AGENTS_DIR:-${OPENCLAW_HOME:-$HOME/.openclaw}/agents}"
FILES=(AGENTS.md TOOLS.md VAULT_SITES.md)

shopt -s nullglob
for src_dir in "$WS"/agents/*/; do
  id="$(basename "$src_dir")"
  dst_dir="$OC/$id/agent"
  [ -d "$dst_dir" ] || continue
  for f in "${FILES[@]}"; do
    src="$src_dir$f"
    [ -f "$src" ] || continue
    dst="$dst_dir/$f"
    tmp="$(mktemp "$dst_dir/.sync-tmp.XXXXXX")"
    trap 'rm -f "$tmp"' EXIT
    cp "$src" "$tmp"
    chmod --reference="$dst" "$tmp" 2>/dev/null || chmod 644 "$tmp"
    mv -f "$tmp" "$dst"
    trap - EXIT
  done
done
