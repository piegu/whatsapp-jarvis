#!/usr/bin/env bash
# Re-applies the "quick" default for runtime SQLite integrity gates in the
# openclaw dist (full checks remain available via `openclaw doctor`).
# Idempotent; re-run after any openclaw update. Called from deploy/install.sh.
set -euo pipefail
# shellcheck disable=SC2016 # JavaScript snippets are literal patch patterns.
D="${OPENCLAW_DIST_DIR:?Set OPENCLAW_DIST_DIR to the OpenClaw dist directory}"
patch_file() { # path, old, new
  local f=$1 old=$2 new=$3
  [ -f "$f.bak-patch-quick" ] || cp -p "$f" "$f.bak-patch-quick"
  python3 - "$f" "$old" "$new" <<'PY'
import sys
path, old, new = sys.argv[1:4]
s = open(path).read()
if new in s:
    print('already patched:', path); sys.exit(0)
if s.count(old) != 1:
    print('PATTERN NOT FOUND (openclaw updated?):', path, file=sys.stderr); sys.exit(1)
open(path, 'w').write(s.replace(old, new))
print('patched:', path)
PY
}
patch_file "$D/openclaw-agent-db-DUXnWj9D.mjs" \
  'i?.integrityCheck ?? getOpenClawDatabaseMaintenanceScope()?.sqliteIntegrityCheck;' \
  'i?.integrityCheck ?? getOpenClawDatabaseMaintenanceScope()?.sqliteIntegrityCheck ?? "quick";'
patch_file "$D/state/openclaw-state-read-session-group-membership.read-MxQLTZEE.mjs" \
  'a?.integrityCheck??z()?.sqliteIntegrityCheck;' \
  'a?.integrityCheck??z()?.sqliteIntegrityCheck??`quick`;'
patch_file "$D/config/sessions/transcript-openclaw-agent-db-CQg8ZgID.mjs" \
  'o?.integrityCheck??z()?.sqliteIntegrityCheck;' \
  'o?.integrityCheck??z()?.sqliteIntegrityCheck??`quick`;'
