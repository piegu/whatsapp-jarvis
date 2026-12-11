#!/usr/bin/env bash
# Commit automatique du depot + push vers origin (si configure). Aucun secret : .gitignore filtre.
cd "$(dirname "$0")/../.." || exit 1
GIT_NAME="${JARVIS_GIT_NAME:-Jarvis Automation}"
GIT_EMAIL="${JARVIS_GIT_EMAIL:-jarvis-automation@localhost}"
git add -A
if ! git diff --cached --quiet; then
  git -c "user.name=$GIT_NAME" -c "user.email=$GIT_EMAIL" commit -qm "auto: $(date -u +%Y-%m-%dT%H:%MZ) $(git diff --cached --name-only | head -3 | tr '\n' ' ')" || exit 1
fi
if [ "${JARVIS_GIT_PUSH:-0}" = 1 ] && git remote get-url origin >/dev/null 2>&1; then
  timeout 90 git push -q origin main || { echo "push KO"; exit 1; }
else
  echo "pas de remote origin : commit local seulement"
fi
