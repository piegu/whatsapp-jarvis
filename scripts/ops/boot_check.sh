#!/usr/bin/env bash
# Verification automatique apres demarrage de la VM : attend la stabilisation, relance les timers, controle complet, rapport.
cd "$(dirname "$0")/../.." || exit 1
export PATH="${JARVIS_NODE24_BIN:-$(dirname "$(command -v node)")}:$PATH"
XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR
R=logs/boot-check.log
echo "=== boot-check $(date -Is) uptime: $(uptime -p) ===" >> "$R"
sleep 240
{
  echo "timers inactifs avant correction (user):"
  systemctl --user list-unit-files --type=timer --state=enabled --no-legend --plain | awk '{print $1}' | while read t; do systemctl --user is-active -q $t || echo "  $t"; done
  echo "timers inactifs avant correction (systeme):"
  systemctl list-unit-files --type=timer --state=enabled --no-legend --plain | awk '{print $1}' | while read t; do systemctl is-active -q $t || echo "  $t"; done
  echo "swap: $(swapon --noheadings --show=NAME,SIZE | tr '\n' ' ')"
  echo "services: gateway=$(systemctl --user is-active openclaw-gateway) intent=$(systemctl is-active intent-server) search-cache=$(systemctl --user is-active search-cache) searxng=$(systemctl is-active searxng 2>/dev/null)"
} >> "$R" 2>&1
sleep 60
.venv/bin/python3 scripts/ops/system_check.py --full --alert >> "$R" 2>&1
echo "failed units: $(systemctl --failed --no-legend | wc -l) systeme, $(systemctl --user --failed --no-legend | wc -l) user" >> "$R"
echo "--- fin ---" >> "$R"
