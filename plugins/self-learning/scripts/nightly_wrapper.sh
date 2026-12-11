#!/usr/bin/env bash
# Self-learning nightly: generate report for yesterday, then email it.
set -euo pipefail
PY="$(cd "$(dirname "$0")/../../.." && pwd)/.venv/bin/python3"
BASE="$(cd "$(dirname "$0")" && pwd)"
"$PY" "$BASE/nightly_report.py" --date "$(date -d 'yesterday' +%F)"
"$PY" "$BASE/send_report.py" --date "$(date -d 'yesterday' +%F)"
