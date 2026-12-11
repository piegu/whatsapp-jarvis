#!/usr/bin/env bash
# Vérifie le dernier run de wiki-maintenance et consigne le résultat (usage, modèle, durée).
# Utilisé par le timer user check-wiki-run.timer (chaque jour ~04:20, après le run de 04:00).
set -uo pipefail
: "${HOME:?HOME not set}"
OC="${JARVIS_OPENCLAW:-$(command -v openclaw)}"
JOB="${JARVIS_WIKI_AUTOMATION_ID:?Set JARVIS_WIKI_AUTOMATION_ID to the automation to inspect}"
OUT="$(cd "$(dirname "$0")" && pwd)/logs/run-check-$(date +%Y-%m-%d).md"
mkdir -p "$(dirname "$OUT")"
{
  echo "# Vérification run wiki-maintenance — $(date '+%Y-%m-%d %H:%M %Z')"
  echo
  "$OC" automations runs --id "$JOB" 2>&1 | python3 -c "
import sys, json
try:
    d=json.load(sys.stdin)
except Exception as e:
    print('ERREUR lecture JSON:', e); sys.exit(0)
for e in d.get('entries', [])[:2]:
    print('---')
    print('runAt:', e.get('runAtIso'), '| status:', e.get('status'), '| dur_ms:', e.get('durationMs'))
    print('model:', e.get('model'), '| provider:', e.get('provider'))
    print('usage:', e.get('usage'))
    print('summary:', (e.get('summary') or '')[:200])
" || echo "ERREUR commande openclaw"
} > "$OUT"
