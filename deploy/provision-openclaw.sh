#!/usr/bin/env bash
# Post-clone provisioning for OpenClaw integration.
# Rewrites ~/.openclaw/openclaw.json workspace + plugin load paths to point
# at this clone.
# Usage: bash deploy/provision-openclaw.sh [--dry-run]
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

# OpenClaw owns the main gateway unit and may rewrite it during upgrades.
# Keep the Xvfb sandbox exception in a stable drop-in instead. PrivateTmp
# gives Xvfb a writable location for server-<display>.xkm without exposing
# the host /tmp or weakening the existing filesystem confinement.
GATEWAY_DROPIN_DIR="${HOME}/.config/systemd/user/openclaw-gateway.service.d"
GATEWAY_DROPIN="${GATEWAY_DROPIN_DIR}/60-private-tmp.conf"
if [ "$DRY" = 1 ]; then
  echo "dry-run: would install $GATEWAY_DROPIN"
else
  mkdir -p "$GATEWAY_DROPIN_DIR"
  cat > "$GATEWAY_DROPIN" <<'UNIT'
[Service]
# Xvfb writes its compiled XKB keymap directly under /tmp, ignoring TMPDIR.
PrivateTmp=yes
UNIT
  systemctl --user daemon-reload
  echo "installed $GATEWAY_DROPIN (restart openclaw-gateway to apply)"
fi


OPENCLAW_JSON="${HOME}/.openclaw/openclaw.json"
[ -f "$OPENCLAW_JSON" ] || { echo "ERROR: $OPENCLAW_JSON not found. Install OpenClaw first."; exit 1; }

python3 - "$REPO" "$OPENCLAW_JSON" "$DRY" <<'PY'
import json, sys, os
repo, cfg_path, dry = sys.argv[1], sys.argv[2], sys.argv[3] == '1'
cfg = json.load(open(cfg_path))
changed = 0
def set_ws(o):
    global changed
    if isinstance(o, dict):
        for k, v in o.items():
            if k == 'workspace' and isinstance(v, str) and v != repo:
                o[k] = repo; changed += 1
            else:
                set_ws(v)
    elif isinstance(o, list):
        for i in o: set_ws(i)
set_ws(cfg)
# plugins.load.paths live under cfg['plugins']['load']['paths']
load = cfg.get('plugins', {}).get('load', {})
if isinstance(load, dict) and isinstance(load.get('paths'), list):
    load['paths'] = [repo + '/plugins/' + str(p).split('/plugins/', 1)[1] if '/plugins/' in str(p) else str(p) for p in load['paths']]
    changed += len(load['paths'])
if dry:
    print(f'dry-run: would update {changed} path references')
else:
    json.dump(cfg, open(cfg_path, 'w'), indent=2, ensure_ascii=False)
    print(f'updated {changed} path references in {cfg_path}')
PY


# Sub-agent instruction files: the repo is the single source of truth
# (agents/<id>/AGENTS.md, agents/<id>/TOOLS.md). OpenClaw rejects symlinks
# ("path must be a regular file"), so the runtime copies are REGULAR files,
# kept in sync by scripts/ops/sync-agent-bootstrap.sh (timer every 5 min).
# On a fresh clone, seed the runtime copies from the repo; on the live VM the
# sync timer maintains them and this is a no-op.
AGENTS_SRC="$REPO/agents"
AGENTS_DST="$HOME/.openclaw/agents"
if [ -d "$AGENTS_SRC" ]; then
  for agent_dir in "$AGENTS_SRC"/*/; do
    agent_id="$(basename "$agent_dir")"
    runtime_dir="$AGENTS_DST/$agent_id/agent"
    mkdir -p "$runtime_dir"
    for f in AGENTS.md TOOLS.md; do
      if [ -f "$agent_dir/$f" ]; then
        cp -f "$agent_dir/$f" "$runtime_dir/$f"
      fi
    done
  done
  echo 'sub-agent instruction copies provisioned (repo -> runtime)'
fi

echo 'provision-openclaw done'
