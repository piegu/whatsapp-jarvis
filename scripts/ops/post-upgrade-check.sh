#!/usr/bin/env bash
# Post-OpenClaw-upgrade verification (2026-10-29).
# Run after every `npm i -g openclaw` upgrade. Checks the failure modes seen
# with the 2026.10.8 upgrade: broken dist patches, missing heartbeat scratch
# rows, cron error loops, gateway version alignment, and the full system check.
set -u
WS="$(cd "$(dirname "$0")/../.." && pwd)"
OPENCLAW_PACKAGE_DIR="${OPENCLAW_PACKAGE_DIR:?Set OPENCLAW_PACKAGE_DIR to the installed OpenClaw package}"
DIST="$OPENCLAW_PACKAGE_DIR/dist"
LOG="$WS/logs/post-upgrade-check.log"
stamp() { date '+%Y-%m-%d %H:%M:%S'; }
fail=0
{
echo "[$(stamp)] === post-upgrade check start ==="

# 1. Dist patches applied and syntactically valid.
if bash "$WS/scripts/ops/reapply-openclaw-patches.sh" >>"$LOG" 2>&1; then
  echo "[$(stamp)] patches: reapply OK"
else
  echo "[$(stamp)] FAIL: patch reapply exited non-zero"; fail=1
fi
# Syntax-check only the patched files (full-dist check takes minutes).
for f in $(grep -l "JARVIS-PATCH" "$DIST"/*.mjs 2>/dev/null); do
  if ! node --check "$f" >/dev/null 2>&1; then
    echo "[$(stamp)] FAIL: syntax error in $(basename "$f")"; fail=1
  fi
done

# 1b. Patch-8 import hash integrity (2026-11-12 lesson, automated 2026-11-13).
# Every `model-ref-shared-<HASH>.mjs` referenced from dist/model-*.mjs must
# exist as a file; a stale hash = gateway crash loop (ERR_MODULE_NOT_FOUND).
missing=0
for h in $(grep -ho 'model-ref-shared-[A-Za-z0-9_-]*\.mjs' "$DIST"/model-*.mjs 2>/dev/null | sort -u); do
  if [ ! -f "$DIST/$h" ]; then
    echo "[$(stamp)] FAIL: patch-8 import hash missing from dist: $h"; fail=1; missing=1
  fi
done
[ "$missing" = 0 ] && echo "[$(stamp)] patch-8 import hashes: OK"

# 2. Gateway version alignment (unit Description vs installed package).
installed=$(python3 -c "import json, os; print(json.load(open(os.environ['OPENCLAW_PACKAGE_DIR'] + '/package.json'))['version'])")
desc=$(systemctl --user show openclaw-gateway.service -p Description --value)
if echo "$desc" | grep -q "$installed"; then
  echo "[$(stamp)] gateway version aligned: $installed"
else
  echo "[$(stamp)] FAIL: gateway unit '$desc' does not match installed $installed — update OPENCLAW_SERVICE_VERSION + Description, then daemon-reload + restart"
  fail=1
fi

# 3. Gateway healthy.
sleep 5
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18789/ || true)
if [ "$code" = "200" ]; then
  echo "[$(stamp)] gateway: HTTP 200"
else
  echo "[$(stamp)] FAIL: gateway HTTP $code"; fail=1
fi

# 4. Cron jobs healthy (error loops + heartbeat scratch completeness).
if python3 "$WS/scripts/ops/system_check.py" >>"$LOG" 2>&1; then
  echo "[$(stamp)] system_check: OK"
else
  echo "[$(stamp)] FAIL: system_check reported failures (see $LOG)"; fail=1
fi

echo "[$(stamp)] === post-upgrade check done: $([ $fail -eq 0 ] && echo PASS || echo FAIL) ==="
} >>"$LOG" 2>&1

# Immediate e-mail alert on FAIL (daily report section 11 also covers this log).
if [ "$fail" -ne 0 ]; then
  python3 - "$LOG" <<'PY' >/dev/null 2>&1 || true
import html, pathlib, re, sys
sys.path.insert(0, str(pathlib.Path(sys.argv[1]).resolve().parents[1] / "scripts/lib"))
from platform_email import html_to_text, send_instance_email
log = pathlib.Path(sys.argv[1]).read_text()
lines = log.splitlines()
# Only report the CURRENT run: everything since the last "start" marker.
# Without this, every new FAIL re-sends the whole historical log (stale
# failures already fixed kept reappearing in every alert e-mail).
start_idx = 0
for i, l in enumerate(lines):
    if "=== post-upgrade check start ===" in l:
        start_idx = i + 1
lines = lines[start_idx:]
fails = [l for l in lines if "FAIL" in l or "FAIL:" in l]
oks = [l for l in lines if l.startswith("[ok]")]
other = [l for l in lines if l not in fails and not l.startswith("[ok]")][-15:]
def esc(t):
    return html.escape(t)
items = ""
for l in fails:
    items += f"<li style='color:#b00020;font-weight:bold;'>{esc(l)}</li>"
for l in oks:
    items += f"<li style='color:#555;'>{esc(l)}</li>"
for l in other:
    items += f"<li>{esc(l)}</li>"
html_body = (
    "<html><body style='font-family: sans-serif; max-width: 720px;'>"
    "<h2 style='color:#b00020;'>Post-upgrade check FAILED</h2>"
    f"<p>{len(fails)} failure(s) detected. Failures first, then routine checks.</p>"
    "<ul>" + items + "</ul>"
    "<p>Full log: <workspace>/logs/post-upgrade-check.log</p>"
    "</body></html>"
)
send_instance_email(
    "[Jarvis] Post-upgrade check FAILED",
    html_body,
    field="support_email", html=True,
    text_body=html_to_text(html_body),
)
PY
fi
exit $fail
