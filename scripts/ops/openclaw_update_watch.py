#!/usr/bin/env python3
"""
openclaw_update_watch.py -- OpenClaw version surveillance.

Checks the installed OpenClaw version against the npm registry 'latest' tag.
When a newer version is available, fetches the GitHub release notes so the
operator can review breaking changes BEFORE upgrading (see SYSTEM.md
'OpenClaw upgrade procedure'). Sends an e-mail alert on a new version or on
check failure; logs every run to logs/openclaw-update-watch.log.

Runs on a systemd user timer (every 6 hours). Read-only: never installs
anything.
"""
import datetime, json, os, re, sys, urllib.request
from pathlib import Path

WS = Path(__file__).resolve().parents[2]
LOG = WS / "logs" / "openclaw-update-watch.log"
STATE = WS / "system" / "ops" / "openclaw-update-state.json"
PKG = Path(os.environ.get("OPENCLAW_PKG", "/usr/local/lib/node_modules/openclaw/package.json"))
NPM_URL = "https://registry.npmjs.org/openclaw/latest"
GH_URL = "https://api.github.com/repos/openclaw/openclaw/releases/latest"
sys.path.insert(0, str(WS / "scripts" / "lib"))


def log(msg):
    line = f"[{datetime.datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def vkey(v):
    return [int(x) for x in re.findall(r"\d+", v)]


def fetch(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "jarvis-ops"})
    return json.loads(urllib.request.urlopen(req, timeout=20).read())


def main():
    installed = None
    try:
        installed = json.loads(PKG.read_text())["version"]
    except Exception as e:
        log(f"FAIL: cannot read installed version: {e}")
        return 1
    try:
        latest = fetch(NPM_URL)["version"]
    except Exception as e:
        log(f"FAIL: npm registry check failed: {e}")
        return 1
    behind = vkey(latest) > vkey(installed)
    log(f"installed={installed} latest={latest} behind={'YES' if behind else 'no'}")

    state = {}
    if STATE.exists():
        try:
            state = json.loads(STATE.read_text())
        except Exception:
            state = {}
    prev_latest = state.get("latest")
    already_alerted = state.get("alerted_for") == latest

    if behind and not already_alerted:
        notes = ""
        try:
            rel = fetch(GH_URL, headers={"User-Agent": "jarvis-ops", "Accept": "application/vnd.github+json"})
            notes = (
                f"Release: {rel.get('tag_name')}\nURL: {rel.get('html_url')}\n\n"
                + (rel.get("body") or "")[:6000]
            )
        except Exception as e:
            notes = f"(release notes fetch failed: {e})"
        body = (
            "<html><body style='font-family:sans-serif;max-width:760px;'>"
            "<h2 style='color:#b00020;'>OpenClaw update available</h2>"
            f"<p>Installed: <b>{installed}</b> &nbsp;|&nbsp; Latest stable: <b>{latest}</b></p>"
            "<p>Review the release notes below for breaking changes, then follow "
            "SYSTEM.md 'OpenClaw upgrade procedure' (backup &rarr; npm i -g with Node 24 "
            "&rarr; doctor --fix &rarr; patches &rarr; post-upgrade-check.sh &rarr; TESTS.md).</p>"
            "<pre style='white-space:pre-wrap;background:#f6f6f6;padding:12px;border-radius:6px;'>"
            + notes.replace("<", "<").replace(">", ">")
            + "</pre></body></html>"
        )
        try:
            from platform_email import html_to_text, send_instance_email
            send_instance_email(
                f"[Jarvis] OpenClaw update available: {installed} -> {latest}",
                body, field="support_email", html=True, text_body=html_to_text(body),
            )
            log(f"alert e-mail sent for {latest}")
        except Exception as e:
            log(f"FAIL: alert e-mail send failed: {e}")
        state["alerted_for"] = latest
    elif not behind:
        state.pop("alerted_for", None)

    state["installed"] = installed
    state["latest"] = latest
    state["checked_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
