#!/usr/bin/env bash
# Render Jarvis systemd units and optional nginx virtual hosts.
# Nothing is enabled or started automatically.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
NODE_BIN="$(dirname "$(command -v node)")"
PYTHON_BIN="$(command -v python3)"
RENDER_DIR="${RENDER_DIR:-}"
if [ -n "$RENDER_DIR" ]; then
  DEST_USER="$RENDER_DIR/user"
  DEST_SYSTEM="$RENDER_DIR/system"
  DEST_NGINX="$RENDER_DIR/nginx"
  mkdir -p "$DEST_USER" "$DEST_SYSTEM" "$DEST_NGINX"
else
  DEST_USER="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  DEST_SYSTEM=/etc/systemd/system
  DEST_NGINX=/etc/nginx/conf.d
  mkdir -p "$DEST_USER"
fi

write_rendered() {
  local src="$1" dest="$2"
  shift 2
  local -a replacements=("$@")
  if [ -w "$(dirname "$dest")" ] || { [ ! -e "$dest" ] && [ -w "$(dirname "$dest")" ]; }; then
    python3 - "$src" "$dest" "${replacements[@]}" <<'PY'
from pathlib import Path
import sys
source, destination, *replacements = sys.argv[1:]
text = Path(source).read_text()
for item in replacements:
    key, value = item.split("=", 1)
    text = text.replace(key, value)
path = Path(destination)
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(text)
PY
  else
    sudo python3 - "$src" "$dest" "${replacements[@]}" <<'PY'
from pathlib import Path
import sys
source, destination, *replacements = sys.argv[1:]
text = Path(source).read_text()
for item in replacements:
    key, value = item.split("=", 1)
    text = text.replace(key, value)
path = Path(destination)
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(text)
PY
  fi
  echo "rendered $(basename "$src") -> $dest"
}

render_unit() {
  local src="$1" dest_dir="$2" name
  name="$(basename "$src")"
  if [ -L "$dest_dir/$name" ]; then
    if [ -w "$dest_dir" ]; then rm "$dest_dir/$name"; else sudo rm "$dest_dir/$name"; fi
  fi
  write_rendered "$REPO/$src" "$dest_dir/$name" \
    "__REPO__=$REPO" "__HOME__=$HOME" "__USER__=$(id -un)" \
    "__NODE_BIN__=$NODE_BIN" "__PYTHON__=$PYTHON_BIN"
}

user_units=(
  deploy/backup-state.service deploy/backup-state.timer
  deploy/boot-check.service
  deploy/check-wiki-run.service deploy/check-wiki-run.timer
  deploy/email-digest.service deploy/email-digest.timer
  deploy/email-queue-flush.service deploy/email-queue-flush.timer
  deploy/gateway-health.service deploy/gateway-health.timer
  deploy/git-autocommit.service deploy/git-autocommit.timer
  deploy/jarvis-vault-sites.service deploy/jarvis-vault-sites.timer
  deploy/language-state-purge.service deploy/language-state-purge.timer
  deploy/md-health.service deploy/md-health.timer
  deploy/native-maintenance.service deploy/native-maintenance.timer
  deploy/nightly-compact-check.service deploy/nightly-compact-check.timer
  deploy/openclaw-agent-sync.service deploy/openclaw-agent-sync.timer
  deploy/openclaw-gateway-daily-restart.service deploy/openclaw-gateway-daily-restart.timer
  deploy/openclaw-patch-reapply.service deploy/openclaw-patch-reapply.timer
  deploy/openclaw-update-watch.service deploy/openclaw-update-watch.timer
  deploy/outbound-guardrail-watch.service deploy/outbound-guardrail-watch.timer
  deploy/quality-watcher.service deploy/quality-watcher.timer
  deploy/run-watchdog.service
  deploy/search-cache.service deploy/search-cache.timer
  deploy/self-learning-report.service deploy/self-learning-report.timer
  deploy/stt-parakeet.service
  deploy/system-check-full.service deploy/system-check-full.timer
  deploy/system-check.service deploy/system-check.timer
)
system_units=(
  deploy/archive-registries.service deploy/archive-registries.timer
  deploy/intent-server.service
  deploy/purge-backups-jarvis.service deploy/purge-backups-jarvis.timer
  deploy/verify-anticipation-report.service deploy/verify-anticipation-report.timer
  deploy/webvault.service
)
for unit in "${user_units[@]}"; do [ -f "$unit" ] && render_unit "$unit" "$DEST_USER"; done
for unit in "${system_units[@]}"; do [ -f "$unit" ] && render_unit "$unit" "$DEST_SYSTEM"; done

render_vhost() {
  local src="$1" name="$2" server_name="$3"
  write_rendered "$REPO/$src" "$DEST_NGINX/$name" \
    "__REPO__=$REPO" "__SERVER_NAME__=$server_name"
}
if [ -n "${VAULT_SERVER_NAME:-}" ]; then
  render_vhost deploy/webvault.conf.template jarvis-webvault.conf "$VAULT_SERVER_NAME"
fi

if [ -z "$RENDER_DIR" ]; then
  systemctl --user daemon-reload
  sudo systemctl daemon-reload
  if [ -n "${VAULT_SERVER_NAME:-}" ]; then
    sudo nginx -t
    sudo systemctl reload nginx
  fi
fi

echo "Done. Review the rendered units, then explicitly enable only the services and timers you need."
