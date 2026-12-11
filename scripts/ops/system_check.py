#!/usr/bin/env python3
"""Jarvis system check (0 token).

  system_check.py            quick checks, print report (exit 1 on failure)
  system_check.py --full     + plugins loaded, config validation, end-to-end probes
  system_check.py --alert    quick checks; on failure send ONE email alert to
                             support_email (rate-limited: same failure set at most
                             once per 12 h). Email only — never WhatsApp.

Run --full after every OpenClaw upgrade (openclaw-patch-reapply.service does it).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import pathlib
import sys
import time
import urllib.request
from pathlib import Path

WS = Path(__file__).resolve().parent.parent.parent
HOME = Path.home()
ENV = dict(os.environ)
if os.environ.get('JARVIS_NODE24_BIN'):
    ENV['PATH'] = os.environ['JARVIS_NODE24_BIN'] + os.pathsep + ENV.get('PATH', '')
OPENCLAW_HOME = Path(os.environ.get('OPENCLAW_HOME', HOME / '.openclaw'))
def _user_tel() -> str:
    """Owner WhatsApp number from instance.json (user_tel) — never hardcode."""
    import json as _json
    return str(_json.loads((WS / "instance.json").read_text())["user_tel"]).strip()

OWNER = _user_tel()
STATE = WS / "system" / "digest" / "system_check_state.json"
REGISTRY_MAX_BYTES = 10 * 1024 * 1024
EXPECTED_PLUGINS = [p.name for p in (WS / "plugins").iterdir() if (p / "openclaw.plugin.json").exists() and p.name != "message-guardrail-inbound"]


def sh(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=ENV)
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    return r.returncode, (r.stdout + r.stderr)


def http(url, data=None, timeout=5):
    req = urllib.request.Request(url, json.dumps(data).encode() if data else None, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode()


def age_min(path):
    try:
        return (time.time() - Path(path).stat().st_mtime) / 60
    except OSError:
        return None


def last_log_ts(path, token):
    try:
        for line in reversed(Path(path).read_text().splitlines()[-400:]):
            if token in line:
                m = re.match(r"\[(\d{4}-\d\d-\d\dT[\d:.]+Z)\]", line)
                if m:
                    return time.mktime(time.strptime(m.group(1)[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
    except OSError:
        pass
    return None


def heal_timers(fails):
    """Restart every 'enabled' but inactive timer (e.g. after reboot). Only a failure counts when the restart itself fails."""
    for scope, pre in (("--user", []), ("", ["sudo", "-n"])):
        cmd = ["systemctl"] + ([scope] if scope else []) + ["list-unit-files", "--type=timer", "--state=enabled", "--no-legend", "--plain"]
        for line in sh(cmd)[1].splitlines():
            if not line.strip():
                continue
            unit = line.split()[0]
            base = ["systemctl"] + ([scope] if scope else [])
            if sh(base + ["is-active", unit])[1].strip() == "active":
                continue
            sh(pre + base + ["start", unit])
            if sh(base + ["is-active", unit])[1].strip() != "active":
                fails.append(f"timer {unit} inactive (restart failed)")
            else:
                print(f"healed timer {unit}")


def check_swap(fails):
    """Swap must be active whenever /etc/fstab declares it (2026-11-19).

    A browser was OOM-killed because the 3 GiB swapfile existed in
    fstab but was not enabled after a reboot/image update. Self-heal: run
    swapon on every fstab swap entry that is currently off; fail only if the
    re-activation itself fails.
    """
    try:
        fstab_swap = []
        for line in pathlib.Path("/etc/fstab").read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 3 and parts[2] == "swap":
                fstab_swap.append(parts[0])
        if not fstab_swap:
            return
        active = sh(["swapon", "--show", "--noheadings"])[1]
        active_sources = {l.split()[0] for l in active.splitlines() if l.strip()}
        for src in fstab_swap:
            if src in active_sources:
                continue
            # swapon requires root: retry via sudo (passwordless on this VM).
            r = sh(["swapon", src])
            if r[0] != 0:
                r = sh(["sudo", "-n", "swapon", src])
            if r[0] != 0:
                fails.append(f"swap {src} inactive and swapon failed (rc={r[0]})")
            else:
                print(f"healed swap {src} (was inactive)")
    except Exception as e:
        fails.append(f"swap check error: {type(e).__name__}")




def check_agent_tool_contract(fails):
    """Tool-contract guard (2026-11-19): the root whatsapp agent must never
    carry a restrictive tools.allow (it is inherited parent->child by every
    sub-agent and silently strips their business tools — incident 2026-11-19,
    calendar). The prompt-level masking plugin is the only
    allowed restriction layer on the root. Everything is compared against the
    reference registry system/agent_tool_contract.json."""
    import sqlite3
    reg_path = WS / "system" / "agent_tool_contract.json"
    cfg_path = OPENCLAW_HOME / "openclaw.json"
    try:
        reg = json.loads(reg_path.read_text())
        cfg = json.loads(cfg_path.read_text())
    except Exception as e:
        fails.append(f"agent tool contract unreadable: {e}")
        return
    entries = cfg.get("agents", {}).get("entries", {})
    root = entries.get("whatsapp", {}).get("tools", {})
    # 1. Root allow must be absent.
    if root.get("allow"):
        fails.append(f"root whatsapp tools.allow present ({len(root['allow'])} tools) — inherited by sub-agents, remove it")
    # 2. Root deny: no business tools, count matches registry.
    deny = root.get("deny", [])
    leaked = sorted(set(reg["root_whatsapp"]["tools_deny_forbidden_business_tools"]) & set(deny))
    if leaked:
        fails.append(f"root tools.deny contains business tools: {', '.join(leaked)}")
    if len(deny) != reg["root_whatsapp"]["tools_deny_count"]:
        fails.append(f"root tools.deny count {len(deny)} != registry {reg['root_whatsapp']['tools_deny_count']}")
    # 3. Sub-agents: allow absent, deny_count unchanged.
    for name, spec in reg.get("subagents", {}).items():
        t = entries.get(name, {}).get("tools", {})
        if spec.get("allow_must_be_absent") and t.get("allow"):
            fails.append(f"{name} tools.allow present (must be absent)")
        if len(t.get("deny", [])) != spec.get("deny_count"):
            fails.append(f"{name} tools.deny count {len(t.get('deny', []))} != registry {spec.get('deny_count')}")
    # 4. Masking plugin log freshness is checked in check_quick; here verify
    #    the plugin dir still exists.
    if not (WS / "plugins" / "context-tool-masking" / "index.js").exists():
        fails.append("context-tool-masking plugin missing")
    # 5. Strong sqlite check: recent subagent session_nodes must not carry a
    #    non-empty inheritedToolAllow (only entries newer than the fix count).
    for agent, db in (("whatsapp_calendar", str(OPENCLAW_HOME / "agents/whatsapp_calendar/agent/openclaw-agent.sqlite")),):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            cur = con.cursor()
            rows = cur.execute("select entry_json, created_at from session_nodes order by created_at desc limit 50").fetchall()
            con.close()
            for j, ts in rows:
                d = json.loads(j)
                if d.get("inheritedToolAllow"):
                    age_h = (time.time() - ts / 1000) / 3600
                    if age_h < 0.5:
                        fails.append(f"{agent}: session_node {time.strftime('%Y-%m-%d %H:%M', time.gmtime(ts/1000))} still carries inheritedToolAllow ({len(d['inheritedToolAllow'])} tools)")
                    break  # only the most recent affected entry matters
        except Exception as e:
            fails.append(f"{agent} session_nodes check error: {e}")


def check_quick(fails):
    heal_timers(fails)
    check_swap(fails)
    check_agent_tool_contract(fails)
    check_bloat(fails)
    check_registry_sizes(fails)
    for unit, scope in (("openclaw-gateway", "--user"), ("intent-server", ""), ("run-watchdog", "--user"), ("webvault", "--user")):
        cmd = ["systemctl"] + ([scope] if scope else []) + ["is-active", unit]
        if sh(cmd)[1].strip() != "active":
            # Self-heal: try to start it (unit has Restart=always, so this only
            # triggers when the unit is stopped/failed, e.g. after manual stop
            # or a crash loop that exhausted the restart backoff).
            start = ["systemctl"] + ([scope] if scope else []) + ["start", unit]
            sh(start)
            if sh(cmd)[1].strip() != "active":
                fails.append(f"service {unit} inactive (restart failed)")
            else:
                print(f"healed service {unit}")
    for name, url in (("gateway", "http://127.0.0.1:18789/"), ("searxng", "http://127.0.0.1:8888/"), ("search-cache", "http://127.0.0.1:8889/"), ("webvault", "http://127.0.0.1:8787/healthz")):
        try:
            http(url)
        except Exception as e:
            fails.append(f"{name} unreachable ({type(e).__name__})")
    for scope in (["--user"], []):
        out = sh(["systemctl"] + scope + ["--failed", "--no-legend", "--plain"])[1].strip()
        for line in out.splitlines():
            if not line.strip():
                continue
            unit = line.split()[0]
            # A oneshot can linger in "failed" state after `reset-failed` or a
            # later successful run: `show -p Result` then reports "success" even
            # though the unit still lists as failed. Only `is-failed` reflects
            # the actual current failed state — use it as the source of truth.
            failed = sh(["systemctl"] + scope + ["is-failed", unit])[1].strip()
            if failed != "failed":
                continue
            # watchdog.service intentionally exits 1 while active alerts exist;
            # it is a health-signal, not a crash. systemd now treats exit 1 as
            # success via SuccessExitStatus=1, but keep this skip as safety.
            if unit in ("watchdog.service", "gateway-health.service"):
                continue
            # Transient systemd scope units (run-u*.service) are user-session
            # leftovers unrelated to Jarvis; they self-clear on reset-failed.
            if unit.startswith("run-u") and unit.endswith(".service"):
                continue
            # memory-promote.service: oneshot that exits 1 while the gateway
            # holds exclusive offline-state ownership (expected during gateway
            # uptime; the timer retries and succeeds after a gateway restart).
            if unit == "memory-promote.service":
                continue
            fails.append(f"failed unit: {unit}")
    for f, limit, label in (("email.txt", 130, "email digest"), ("calendar.txt", 15, "calendar snapshot")):
        a = age_min(WS / "system" / "digest" / f)
        if a is None or a > limit:
            fails.append(f"{label} stale ({'missing' if a is None else int(a)} min)")
    # Regression guard (2026-11-13): OpenClaw's tools.deny is inherited
    # parent->child. Business tools (browser, web_fetch, web_search, exec,
    # read, write, edit, process, apply_patch) must NEVER be in the root
    # whatsapp agent's deny list — doing so silently strips them from every
    # sub-agent (documented SYSTEM.md §20.1, incidents 2026-10-18/19 and
    # 2026-11-13). The orchestrator-isolation-guard plugin blocks these tools
    # on the root agent WITHOUT inheritance; that is the only correct layer.
    try:
        cfg = json.loads(OPENCLAW_HOME / "openclaw.json".read_text())
        deny = cfg["agents"]["entries"]["whatsapp"]["tools"]["deny"]
        forbidden = {"browser", "web_fetch", "web_search", "exec", "read", "write", "edit", "process", "apply_patch"}
        leaked = sorted(forbidden & set(deny))
        if leaked:
            fails.append(f"root tools.deny contains business tools (inherited by sub-agents): {', '.join(leaked)}")
    except Exception as e:
        fails.append(f"tools.deny regression check unreadable: {e}")
    for mount in ("/", str(HOME)):
        u = shutil.disk_usage(mount)
        if u.used / u.total > 0.93:
            fails.append(f"disk {mount} {int(100 * u.used / u.total)}%")
    mem = {l.split(":")[0]: int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines()}
    if (mem["MemAvailable"] + mem["SwapFree"]) / 1024 < 600:
        fails.append("memory+swap available < 600 MB")
    b = age_min(WS / "backups" / "state" / "LATEST")
    if b is None or b > 36 * 60:
        fails.append("no encrypted backup in the last 36 h")
    rc, out = sh(["openclaw", "audit", "--kind", "agent_run", "--after", str(int((time.time() - 12 * 3600) * 1000)), "--limit", "200", "--json"], 40)
    try:
        events = json.loads(out[out.index("{"):])["events"]
        roots = [e["occurredAt"] / 1000 for e in events if e.get("agentId") == "whatsapp" and ":cron:" not in e.get("sessionKey", "")]
        if roots:
            m = last_log_ts(WS / "logs" / "context-tool-masking.log", "MASKED")
            if m is None or m < min(roots) - 300:
                fails.append("context-tool-masking inactive while root agent ran")
    except (ValueError, KeyError):
        pass


def check_bloat(fails):
    """Detect oversized backup artifacts and stale restore dirs (JARVIS-FIX 2026-10-29).

    A nightly state backup should stay around 100 MB; anything far above means
    the backup swept in a large blob (models, caches, media). Old upgrade
    backups and restore scratch dirs under the user tmp directory must not linger.
    """
    # 1. Oversized encrypted state backups (> 500 MB).
    state_dir = WS / "backups" / "state"
    if state_dir.is_dir():
        for f in state_dir.glob("jarvis-state-*.enc"):
            try:
                gb = f.stat().st_size / 1e9
            except OSError:
                continue
            if gb > 0.5:
                fails.append(f"oversized state backup: {f.name} ({gb:.1f} GB)")
    # 2. Large directories under the user tmp directory (> 2 GB).
    tmp = HOME / "tmp"
    if tmp.is_dir():
        for d in tmp.iterdir():
            if not d.is_dir():
                continue
            try:
                total = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            except OSError:
                continue
            if total > 2e9:
                fails.append(f"large tmp dir: tmp/{d.name} ({total / 1e9:.1f} GB)")
    # 3. Stale restore scratch dirs (tmp-restored-*) older than 24 h.
    home = HOME
    for d in home.glob("tmp-restored-*"):
        a = age_min(d)
        if a is not None and a > 24 * 60:
            fails.append(f"stale restore dir: {d.name} ({int(a / 60)} h)")


def check_registry_sizes(fails, root=None):
    """Registry size guard (PLAN-web-understanding-registries.md §3 step 8).

    The active JSONL registries are append-only; archive-registries.py keeps
    them bounded. Only the two active files are checked, never the archives: a
    missing file is normal (created by the first result), an unreadable one is
    an explicit failure.
    """
    base = Path(root) if root is not None else WS
    for rel in ("system/web/web_results.jsonl", "system/understanding/understanding_results.jsonl"):
        path = base / rel
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            continue
        except OSError as e:
            fails.append(f"registry unreadable: {rel} ({type(e).__name__})")
            continue
        if size > REGISTRY_MAX_BYTES:
            fails.append(f"registry oversized: {rel} ({size / 2**20:.1f} MB > 10 MB)")


def check_model_cache(fails):
    """Persistent model cache + no-download-drift check (JARVIS-FIX 2026-10-28).

    Verifies that every expected local model is present in the persistent
    HF cache inside the workspace and that no model was downloaded into a
    volatile location (/tmp) in the last 24 h. Runs in the nightly report.
    """
    hf = WS / "models" / "hf"
    hf_hub = hf / "hub"
    expected = [
        "models--Systran--faster-whisper-small",
        "models--docling-project--docling-layout-heron",
        "models--docling-project--docling-models",
        "models--ggml-org--embeddinggemma-300m-qat-q8_0-GGUF",
        "models--hotchpotch--bekko-embedding-v1-a8m",
    ]
    for name in expected:
        # Models may live at models/hf/<name> or models/hf/hub/<name> (HF_HOME
        # layout changed when the cache was re-rooted); accept either.
        if not (hf / name).exists() and not (hf_hub / name).exists():
            fails.append(f"model cache missing: {name}")
    # Volatile-download drift: any local model/cache content under /tmp newer
    # than 24 h. The Jarvis system must never use /tmp for runtime data.
    TMPROOT = Path("/tmp")
    tmp_volatile_globs = [".cache/huggingface/**/*", ".cache/**/*", "openclaw*/**/*", "google-mcp-auth*/**/*", "pnpm-store*/**/*"]
    tmp_files = set()
    for pattern in tmp_volatile_globs:
        tmp_files.update(TMPROOT.glob(pattern))
    cutoff = time.time() - 24 * 3600
    seen = set()
    for f in tmp_files:
        try:
            if f.is_file() and f.stat().st_mtime > cutoff and f.name not in seen:
                # CACHEDIR.TAG is a marker, not a model artifact; only report real
                # volatile artifacts under /tmp.
                if f.name == "CACHEDIR.TAG":
                    continue
                # Skip files under any directory marked as a cache root
                # (CACHEDIR.TAG present in an ancestor, e.g. /tmp/.npm-cache).
                skip = False
                for anc in f.parents:
                    if (anc / "CACHEDIR.TAG").exists():
                        skip = True
                        break
                if skip:
                    continue
                seen.add(f.name)
                rel = f.relative_to(TMPROOT).parts[0]
                fails.append(f"volatile Jarvis runtime data under /tmp detected: /tmp/{rel} (e.g. {f.name})")
        except OSError:
            pass
    # Environment wiring: services must point HF_HOME inside the workspace.
    for unit in ("openclaw-gateway.service", "stt-parakeet.service", "intent-server.service"):
        try:
            cmd = ["systemctl", "--user", "show", unit.replace(".service", ""), "-p", "Environment", "--value"]
            if unit == "intent-server.service":
                cmd = ["systemctl", "show", "intent-server.service", "-p", "Environment", "--value"]
            out = sh(cmd, 20)
            if f"HF_HOME={WS / 'models' / 'hf'}" not in out[1]:
                fails.append(f"{unit}: HF_HOME not set to workspace cache")
        except Exception:
            pass



def check_model_residency(fails):
    """Local models must stay resident in RAM (JARVIS-FIX 2026-11-15).

    After the 2026-11-14 memory-pressure incident (ClamAV + prewarm-daemon
    filled RAM+swap and STT latency exploded to 1x audio duration), this
    check enforces two invariants:

    1. RESIDENT: Parakeet STT (stt-parakeet.service) and bekko intent
       embeddings (intent-server.service) are actually in RAM. OpenClaw's
       embeddinggemma memory model is on-demand with a one-hour idle stop;
       when running, it must not be mostly swapped out. A resident model that
       has been swapped out or whose service died means slow answers.
    2. NO BLOAT: the two services disabled on 2026-11-14 (clamav-daemon,
       prewarm-models) must stay disabled — they alone can re-fill RAM+swap.

    Also alerts when RAM+swap available drops below 1 GB (early warning
    before the STT stalls again).
    """
    import glob
    # --- 1. Resident models -------------------------------------------------
    def rss_and_swap_kb(pid):
        try:
            rss = swap = 0
            with open(f"/proc/{pid}/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        rss = int(line.split()[1])
                    elif line.startswith("VmSwap:"):
                        swap = int(line.split()[1])
            return rss, swap
        except OSError:
            return None, None

    # stt-parakeet: user unit, model loaded flag from /health
    try:
        st, body = http("http://127.0.0.1:8765/health", timeout=5)
        h = json.loads(body)
        if not h.get("model_loaded"):
            fails.append("STT parakeet model NOT loaded in RAM (health endpoint)")
    except Exception as e:
        fails.append(f"STT parakeet health unreachable ({type(e).__name__})")

    # intent-server: system unit, bekko model resident (RSS > 300 MB)
    try:
        out = sh(["systemctl", "show", "intent-server.service", "-p", "MainPID", "--value"], 10)[1].strip()
        pid = int(out) if out.isdigit() else 0
        rss, _ = rss_and_swap_kb(pid) if pid else (None, None)
        if not pid or rss is None:
            fails.append("intent-server not running (bekko embeddings not resident)")
        elif rss < 300_000:
            fails.append(f"intent-server RSS only {rss//1024} MB — bekko model may not be resident")
        elif rss and rss < 400_000:
            pass  # loaded but small; acceptable
    except Exception as e:
        fails.append(f"intent-server residency check failed ({type(e).__name__})")

    # memory embeddings: llama-server --embeddings is launched ON-DEMAND by the
    # OpenClaw llama-cpp plugin (idleStopMs: 3600000) and stopped after 1 h of
    # inactivity — its absence is normal, not a failure. Only check residency
    # (not swapped out) when a process is actually running.
    llama_pids = []
    for statm in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(statm, "rb") as f:
                cmd = f.read().decode(errors="replace")
            if "llama-server" in cmd and "--embeddings" in cmd:
                llama_pids.append(int(statm.split("/")[2]))
        except OSError:
            continue
    for pid in llama_pids:
        rss, swap = rss_and_swap_kb(pid)
        if rss is None:
            fails.append(f"llama-server pid {pid} unreadable")
        elif swap > rss:
            fails.append(f"memory embeddings mostly swapped out (RSS {rss//1024} MB, swap {swap//1024} MB)")

    # stt-parakeet swap check: model must not be swapped out
    try:
        out = sh(["systemctl", "--user", "show", "stt-parakeet", "-p", "MainPID", "--value"], 10)[1].strip()
        pid = int(out) if out.isdigit() else 0
        if pid:
            rss, swap = rss_and_swap_kb(pid)
            if rss is not None and swap > rss // 2:
                fails.append(f"STT parakeet mostly swapped out (RSS {rss//1024} MB, swap {swap//1024} MB)")
    except Exception:
        pass

    # --- 2. Bloat guards ----------------------------------------------------
    for unit, scope in (("clamav-daemon", []), ("clamav-freshclam", []), ("prewarm-models", ["--user"])):
        out = sh(["systemctl"] + scope + ["is-active", unit], 10)[1].strip()
        if out == "active":
            fails.append(f"bloat service {unit} is active again (must stay disabled — 2026-11-14 incident)")

    # --- 3. Memory pressure early warning ----------------------------------
    mem = {l.split(":")[0]: int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines()}
    avail_mb = (mem["MemAvailable"] + mem["SwapFree"]) / 1024
    if avail_mb < 1000:
        fails.append(f"RAM+swap available {int(avail_mb)} MB < 1 GB (STT stall risk)")


def check_full(fails):
    rc, out = sh(["openclaw", "config", "validate"], 60)
    if rc != 0 or "valid" not in out.lower():
        fails.append("openclaw config invalid")
    rc, out = sh(["openclaw", "plugins", "list", "--json"], 90)
    try:
        blob = out[out.index("{"):out.rindex("}") + 1]
        loaded = {p["id"] for p in json.loads(blob)["plugins"] if p["status"] == "loaded"}
        missing = [p for p in EXPECTED_PLUGINS if p not in loaded]
        if missing:
            fails.append("plugins not loaded: " + ", ".join(missing))
    except (ValueError, KeyError):
        fails.append("cannot read plugin list")
    try:
        d = json.loads(http("http://127.0.0.1:8766/detect", {"text": "réponds en anglais"})[1])
        if d.get("intent") != "one_shot":
            fails.append("intent server returned unexpected intent")
        n = len(json.loads(http("http://127.0.0.1:8766/embed", {"text": "test"})[1])["vec"])
        if n != 384:
            fails.append("intent server embed size unexpected")
    except Exception as e:
        fails.append(f"intent server probe failed ({type(e).__name__})")
    try:
        body = http("http://127.0.0.1:8889/search?q=openclaw&format=json", timeout=40)[1]
        if not json.loads(body).get("results"):
            fails.append("search proxy returned no results")
    except Exception as e:
        fails.append(f"search probe failed ({type(e).__name__})")


def check_crons(fails):
    """Enabled OpenClaw cron jobs must not be > 30 min past nextRunAtMs."""
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{HOME / '.openclaw' / 'state' / 'openclaw.sqlite'}?mode=ro", uri=True)
        rows = con.execute("SELECT name, state_json FROM cron_jobs").fetchall()
        con.close()
    except Exception as e:
        fails.append(f"cron DB error: {e}")
        return
    now_ms = int(time.time() * 1000)
    jobs = {}
    for name, sj in rows:
        try:
            st = json.loads(sj)
        except Exception:
            continue
        jobs[name] = st
        nxt = st.get("nextRunAtMs")
        if nxt and now_ms > nxt + 30 * 60 * 1000:
            fails.append(f"cron '{name}' missed run")
    # Recipe processes registered as cron-created must have an enabled cron job.
    try:
        procs = json.loads((WS / "system" / "processes" / "processes.json").read_text())
    except Exception:
        return
    for proc in procs if isinstance(procs, list) else procs.get("processes", []):
        if proc.get("progress", {}).get("cron_created") != "done":
            continue
        jname = proc.get("cron", {}).get("job_name")
        if not jname or jname not in jobs:
            fails.append(f"process {proc.get('id')} cron '{jname}' missing")
        elif not jobs[jname].get("enabled", True):
            fails.append(f"process {proc.get('id')} cron '{jname}' disabled")



def check_cron_errors(fails):
    """Enabled cron jobs must not be failing, and heartbeat jobs must have scratch rows.

    Added 2026-10-29 after the OpenClaw 2026.10.8 upgrade: 9 heartbeat jobs
    silently failed for days because the upgrade migration did not create
    their cron_job_scratch rows. This check catches both error loops and
    missing scratch state so the next upgrade cannot repeat it.
    """
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{HOME / '.openclaw' / 'state' / 'openclaw.sqlite'}?mode=ro", uri=True)
        rows = con.execute("SELECT job_id, name, job_json, state_json FROM cron_jobs").fetchall()
        scratch = {r[0] for r in con.execute("SELECT job_id FROM cron_job_scratch")}
        con.close()
    except Exception as e:
        fails.append(f"cron error-check DB error: {e}")
        return
    for jid, name, jj, sj in rows:
        try:
            job = json.loads(jj)
            st = json.loads(sj)
        except Exception:
            continue
        if not job.get("enabled", False):
            continue
        if st.get("lastRunStatus") == "error" and st.get("consecutiveErrors", 0) > 0:
            fails.append(f"cron '{name}' failing ({st.get('consecutiveErrors')} consecutive errors: {(st.get('lastError') or '')[:80]})")
        if "heartbeat" in name and jid not in scratch:
            fails.append(f"cron '{name}' missing heartbeat scratch row (upgrade migration gap)")

def check_veille(fails):
    """Watch registry consistency + report freshness."""
    watches_path = WS / "system" / "digest" / "watches.json"
    try:
        watches = json.loads(watches_path.read_text())
    except Exception:
        return  # no registry -> nothing to check
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{HOME / '.openclaw' / 'state' / 'openclaw.sqlite'}?mode=ro", uri=True)
        rows = con.execute("SELECT name, enabled FROM cron_jobs").fetchall()
        con.close()
    except Exception as e:
        fails.append(f"cron DB error: {e}")
        return
    jobs = {name: bool(en) for name, en in rows}
    for w in watches.get("watches", []):
        wid = w.get("id", "")
        cron_name = f"w-{wid.lower().lstrip('w-')}"
        if cron_name not in jobs:
            fails.append(f"watch '{wid}' has no cron job '{cron_name}'")
        elif not jobs[cron_name]:
            fails.append(f"watch '{wid}' cron '{cron_name}' disabled")
    reports = []
    for d in sorted((WS / "system" / "digest" / "reports").glob("veille-*")):
        reports.extend(d.glob("*.md"))
    reports.sort(key=lambda f: f.stat().st_mtime)
    if not reports:
        fails.append("no watch report found")
    elif (time.time() - reports[-1].stat().st_mtime) / 3600 > 26:
        fails.append(f"latest watch report {reports[-1].name} is > 26h old")


def check_personal_data(fails):
    """Warn when local identity files are accidentally placed in public docs."""
    public_docs = [WS / "README.md", WS / "system" / "docs"]
    for base in public_docs:
        files = [base] if base.is_file() else list(base.rglob("*.md")) if base.is_dir() else []
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            if "BEGIN PRIVATE PERSONAL DATA" in text:
                fails.append(f"private-data marker in public documentation: {path.relative_to(WS)}")

def check_guardrail_incidents(fails):
    """Guardrail incidents in last 24h must be <= 3.

    2026-11-05: only OUTBOUND incidents count as a system-health failure.
    Inbound blocks are the guardrail working as intended (attack or
    fail-closed protection), not a malfunction; the 2026-11-04 burst was
    diagnosed as false positives (system context scanned instead of the raw
    user message, fixed in commit ca88aec) and archived under
    logs/security/archive/.
    """
    incident_dir = WS / "logs" / "security"
    if not incident_dir.exists():
        return
    cutoff = time.time() - 24 * 3600
    n = 0
    for f in incident_dir.glob("incident-*.json"):
        if f.stat().st_mtime < cutoff:
            continue
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("kind") == "outbound":
                n += 1
        except (ValueError, OSError):
            n += 1
    if n > 3:
        fails.append(f"{n} guardrail incidents in 24h")


MAIL_TEXT = {
    "en": {"subject": "[Jarvis] System alert", "title": "Jarvis alert (automatic)", "host": "Host", "date": "Date", "items": "Problems detected by the automatic system check"},
    "fr": {"subject": "[Jarvis] Alerte systeme", "title": "Alerte Jarvis (automatique)", "host": "Hote", "date": "Date", "items": "Problèmes détectés par la vérification automatique"},
}


def _html_escape(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


PURGE_STATE = WS / "logs" / "purge-last-run.json"


def _purge_summary():
    """Read the last purge-backups run (state file) and build a summary block
    for the daily back-office e-mail. Returns (html, text) fragments, or
    ("", "") when there is nothing recent (older than 26 h)."""
    try:
        st = json.loads(PURGE_STATE.read_text())
    except (OSError, ValueError):
        return "", ""
    if time.time() - st.get("ts", 0) > 26 * 3600:
        return "", ""
    stamp = time.strftime("%Y-%m-%d %H:%M", time.gmtime(st["ts"]))
    lines = ["Purge-backups %s at %s — %.2f GB freed, disk %d%% used (%.1f GB free)"
             % (st.get("mode", "?"), stamp, st.get("freed_gb", 0), st.get("disk_used_pct", 0), st.get("disk_free_gb", 0))]
    for item in st.get("removed", [])[:10]:
        lines.append("  %6d MB  %s" % (item["size_mb"], item["path"]))
    if st.get("removed_more"):
        lines.append("  ... and %d more" % st["removed_more"])
    if st.get("approval"):
        lines.append("  Approval requested (NOT deleted):")
        for item in st["approval"][:10]:
            lines.append("  %6.1f GB  %s" % (item["size_gb"], item["path"]))
    text = "\n".join(lines)
    html = "<h3>Disk maintenance (purge-backups)</h3><pre style='font-size:12px'>" + _html_escape(text) + "</pre>"
    return html, text


def _build_alert_body(title, fails, lang_key):
    """Build a structured HTML alert plus the matching plain text."""
    t = MAIL_TEXT.get(lang_key, MAIL_TEXT["en"])
    text_items = "\n".join("- " + f for f in fails[:10])
    host = _html_escape(os.uname().nodename)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    html = (
        "<html><body style='font-family: sans-serif; max-width: 720px;'>"
        f"<h2>{_html_escape(t['title'])}</h2>"
        f"<p>{_html_escape(t['items'])}</p>"
        "<ul>"
    )
    for f in fails[:10]:
        html += f"<li>{_html_escape(f)}</li>"
    html += (
        "</ul>"
        f"<p>{_html_escape(t['host'])}: {host} &nbsp; {_html_escape(t['date'])}: {_html_escape(stamp)}</p>"
        "</body></html>"
    )
    purge_html, purge_text = _purge_summary()
    if purge_html:
        html = html.replace("</body></html>", purge_html + "<p>" + _html_escape(t['host']) + ": " + host + " &nbsp; " + _html_escape(t['date']) + ": " + stamp + "</p></body></html>")
        # remove the original footer (now duplicated)
        html = html.replace("<p>" + _html_escape(t['host']) + ": " + host + " &nbsp; " + _html_escape(t['date']) + ": " + stamp + "</p></body></html>", "</body></html>", 1)
    text = f"{t['title']}\n\n{t['items']}\n\n{text_items}\n\n{purge_text}\n\n{t['host']}: {os.uname().nodename}  {t['date']}: {stamp}\n"
    return html, text


def system_language():
    """Default system language (instance.json: system_default_language), 'en' if absent."""
    try:
        return str(json.loads((WS / "instance.json").read_text()).get("system_default_language", "en")).lower()[:2]
    except (OSError, ValueError):
        return "en"


def send_support_email(subject, body, field="support_email", *, html=False, text_body=None):
    """E-mail, never WhatsApp. field=support_email (alerts) or report_email (reports/watch), read from instance.json. Returns 0 when sent.

    Delegates to the shared platform transport (scripts/lib/platform_email.py):
    the sender is always the VM account's platform e-mail. html=True delivers a
    multipart/alternative body with a plain-text fallback (text_body)."""
    try:
        sys.path.insert(0, str(WS / "scripts" / "lib"))
        from platform_email import send_instance_email
        return send_instance_email(subject, body, field=field, html=html, text_body=text_body)
    except Exception:
        return 1


def alert(fails):
    key = hashlib.sha1("|".join(sorted(fails)).encode()).hexdigest()
    try:
        st = json.loads(STATE.read_text())
    except (OSError, ValueError):
        st = {}
    if st.get("key") != key:
        STATE.write_text(json.dumps({"key": key, "ts": 0, "seen": time.time(), "sent": False}))
        return
    if st.get("sent") and time.time() - st.get("ts", 0) < 12 * 3600:
        return
    lang = system_language()
    t = MAIL_TEXT.get(lang, MAIL_TEXT["en"])
    html_body, text_body = _build_alert_body(t["title"], fails, lang)
    rc = send_support_email(t["subject"], html_body, html=True, text_body=text_body)
    STATE.write_text(json.dumps({"key": key, "ts": time.time(), "sent": rc == 0}))


# ---------------------------------------------------------------------------
# Cron watchdog (2026-11-03): self-healing consistency + freshness checks for
# the four critical automation jobs. Email-only escalation — this code must
# NEVER send a WhatsApp message to the user (SYSTEM.md golden rule).
# ---------------------------------------------------------------------------

CRON_WATCHDOG_JOBS = {
    # name: max age (hours) of state_json.lastRunAtMs before "stale"
    "anticipation-batch": 26,
    "email-qualify-batch": 26,
    "user-profile-batch": 26,
}
# anticipation-wake must stay DISABLED (SYSTEM.md §6.5sexies): anticipation
# delivery is by the anticipation-inject plugin only. A silent re-enable made
# Jarvis deliver run-report system messages to the user (2026-10-13/14); it
# drifted enabled again around 2026-11-01/03. The watchdog re-disables it on
# drift instead of checking freshness.
CRON_WATCHDOG_DISABLED_JOBS = {
    "anticipation-wake": "f09dcba7-063d-45ab-9982-62d18e6e79a4",
}
CRON_WATCHDOG_LOG = WS / "system" / "logs" / "cron_watchdog.log"
CRON_WATCHDOG_STATE = WS / "system" / "digest" / "cron_watchdog_state.json"


def _wd_log(event, detail=""):
    """Append one parseable line to the watchdog incident log."""
    CRON_WATCHDOG_LOG.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    line = f"[{stamp}] {event}" + (f" | {detail}" if detail else "")
    with CRON_WATCHDOG_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _wd_alert(incidents):
    """Email the configured alert address about new incidents (max 1 re-alert
    per 24 h while unresolved). Email only — never WhatsApp."""
    if not incidents:
        return
    try:
        st = json.loads(CRON_WATCHDOG_STATE.read_text())
    except (OSError, ValueError):
        st = {}
    key = hashlib.sha1("|".join(sorted(incidents)).encode()).hexdigest()
    now = time.time()
    if st.get("key") == key and now - st.get("ts", 0) < 24 * 3600:
        return
    body = "Cron watchdog incidents (auto-heal attempted):\n\n" + "\n".join(
        f"- {i}" for i in incidents
    ) + f"\n\nHost: {os.uname().nodename}  Date: {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n"
    rc = send_support_email("[Jarvis] Cron watchdog alert", body)
    CRON_WATCHDOG_STATE.write_text(json.dumps({"key": key, "ts": now, "sent": rc == 0}))
    _wd_log("ALERT_SENT", f"rc={rc} incidents={len(incidents)}")


def check_openrouter_budget(fails):
    """OpenRouter key budget guard (2026-11-16).

    The Jarvis key has a weekly USD limit on OpenRouter. When it is exhausted,
    every model call fails with a billing error and the batch crons enter an
    error loop (2026-11-15 incident: 141 system-check failures in one day).
    This check reads the live /key endpoint (0-token) and alerts at >=80% of
    the limit so the limit can be raised BEFORE the key runs dry.
    """
    import urllib.request
    try:
        cfg = json.loads((HOME / ".openclaw" / "openclaw.json").read_text())
        key = cfg["models"]["providers"]["openrouter"]["apiKey"]
        req = urllib.request.Request("https://openrouter.ai/api/v1/key",
                                     headers={"Authorization": f"Bearer {key}"})
        data = json.loads(urllib.request.urlopen(req, timeout=15).read())["data"]
        budgets = data.get("budgets") or []
        if not budgets:
            return
        b = budgets[0]
        limit = float(b.get("limit_usd") or 0)
        spend = float(b.get("spend_usd") or 0)
        reset = (b.get("resets_at") or "")[:10]
        if limit <= 0:
            return
        pct = spend / limit * 100
        if pct >= 80:
            fails.append(
                f"openrouter key budget at {pct:.0f}% (${spend:.2f} of ${limit:.2f} weekly, resets {reset}) — raise the limit or cut spend before it runs dry")
    except Exception as e:
        fails.append(f"openrouter budget check failed: {e}")


def check_cron_watchdog(fails):
    """Consistency (SQL enabled vs job_json.enabled), freshness of
    lastRunAtMs, and profile-file readability for the critical jobs.
    Auto-fixes what it can; logs every action; escalates by email only."""
    import sqlite3
    db = HOME / ".openclaw" / "state" / "openclaw.sqlite"
    try:
        con = sqlite3.connect(db)  # read-write: needed for the auto-fix
        rows = con.execute(
            "SELECT name, enabled, job_json, state_json FROM cron_jobs"
        ).fetchall()
    except Exception as e:
        fails.append(f"cron watchdog DB error: {e}")
        return
    now_ms = int(time.time() * 1000)
    incidents = []
    fixed = []
    for name, col_enabled, jj, sj in rows:
        if name not in CRON_WATCHDOG_JOBS:
            continue
        try:
            job = json.loads(jj)
            st = json.loads(sj)
        except Exception:
            incidents.append(f"{name}: unreadable job/state JSON")
            continue
        # 1. Consistency: SQL column is the source of truth.
        if bool(col_enabled) != bool(job.get("enabled", False)):
            if bool(col_enabled):
                job["enabled"] = True
                con.execute(
                    "UPDATE cron_jobs SET job_json=? WHERE name=?",
                    (json.dumps(job, ensure_ascii=False), name),
                )
                con.commit()
                fixed.append(f"{name}: job_json.enabled false -> true (SQL column was enabled)")
                _wd_log("FIXED", fixed[-1])
            else:
                incidents.append(f"{name}: SQL disabled but job_json enabled (not auto-fixed)")
        # 1b. Must-stay-disabled jobs: re-disable on drift via the OpenClaw
        #     CLI (Node 24), then re-read the row to confirm.
        if name in CRON_WATCHDOG_DISABLED_JOBS:
            if bool(col_enabled) or bool(job.get("enabled", False)):
                env = dict(os.environ)
                env["PATH"] = (os.environ.get("JARVIS_NODE24_BIN", os.path.dirname(sys.executable))
                               + os.pathsep
                               + os.environ.get("JARVIS_NPM_BIN", "/usr/local/bin") + os.pathsep
                               + env.get("PATH", ""))
                r = subprocess.run(
                    ["openclaw", "cron", "disable",
                     CRON_WATCHDOG_DISABLED_JOBS[name]],
                    capture_output=True, text=True, timeout=120, env=env,
                )
                row2 = con.execute(
                    "SELECT enabled, job_json FROM cron_jobs WHERE name=?",
                    (name,),
                ).fetchone()
                ok = bool(r.returncode == 0 and row2 and not row2[0]
                          and not json.loads(row2[1]).get("enabled", False))
                if ok:
                    fixed.append(
                        f"{name}: re-disabled (must stay disabled per SYSTEM.md §6.5sexies)")
                    _wd_log("FIXED", fixed[-1])
                else:
                    incidents.append(
                        f"{name}: must stay disabled but re-disable failed "
                        f"(rc={r.returncode})")
                    _wd_log("DISABLE_FAILED", f"{name} rc={r.returncode}")
            continue
        # 2. Freshness of the last run.
        max_age_h = CRON_WATCHDOG_JOBS[name]
        last = st.get("lastRunAtMs")
        if last and now_ms - last > max_age_h * 3600 * 1000:
            age_h = (now_ms - last) / 3600_000
            incidents.append(f"{name}: stale lastRun {age_h:.1f} h ago (threshold {max_age_h} h)")
            _wd_log("STALE", f"{name} age_h={age_h:.1f}")
    con.close()
    # 3. Profile files readable and non-empty.
    for rel in ("USER.md", "system/user_profile/user-knowledge.md"):
        p = WS / rel
        try:
            if not p.read_text(encoding="utf-8").strip():
                incidents.append(f"profile file empty: {rel}")
                _wd_log("EMPTY", rel)
        except OSError:
            incidents.append(f"profile file unreadable: {rel}")
            _wd_log("UNREADABLE", rel)
    # 4. Restart the gateway once if anything was fixed or is stale, then
    #    re-verify freshness after a short grace period.
    if fixed or incidents:
        rc, out = sh(["systemctl", "--user", "restart", "openclaw-gateway"], 60)
        _wd_log("GATEWAY_RESTART", f"rc={rc}")
        if rc != 0:
            fails.append("cron watchdog: gateway restart failed")
    if fixed:
        fails.extend(f"cron watchdog fixed: {f}" for f in fixed)
    if incidents:
        fails.extend(f"cron watchdog: {i}" for i in incidents)
        _wd_alert(incidents)
    if not fixed and not incidents:
        _wd_log("OK")


def check_memory_index(fails):
    """Semantic memory index must stay healthy (JARVIS-FIX 2026-11-04).

    OpenClaw pauses vector search when the index scope changes or the store
    goes dirty; the internal watcher does NOT auto-rebuild in that state, so
    Jarvis silently loses semantic recall. This check detects it, attempts one
    auto-rebuild (rate-limited to once per 6 h), and alerts if still broken.
    """
    rc, out = sh(["openclaw", "memory", "status", "--agent", "whatsapp"], 90)
    if rc != 0 or "exclusive offline state ownership" in out:
        # OpenClaw >= 2026.11 refuses offline CLI memory commands while the
        # gateway holds the state root. The gateway itself owns the index
        # watcher, so treat "gateway running" as healthy-by-delegation and
        # only alert when the gateway is down too.
        grc, gout = sh(["systemctl", "--user", "is-active", "openclaw-gateway"], 10)
        if grc == 0 and gout.strip() == "active":
            return
        fails.append("memory index status command failed")
        return
    problems = []
    if re.search(r"Dirty:\s*yes", out):
        problems.append("dirty")
    if "Vector search: paused" in out:
        problems.append("vector search paused")
    if "index scope changed" in out:
        problems.append("index scope changed")
    m = re.search(r"Indexed:\s*(\d+)/(\d+) files", out)
    if m and m.group(1) != m.group(2):
        problems.append(f"indexed {m.group(1)}/{m.group(2)} files")
    if not problems:
        return
    # Auto-heal: full rebuild, rate-limited via state file.
    state_p = WS / "system" / "digest" / "memory_index_state.json"
    try:
        st = json.loads(state_p.read_text())
    except (OSError, ValueError):
        st = {}
    now = time.time()
    if now - st.get("last_rebuild", 0) > 6 * 3600:
        rc2, out2 = sh(["openclaw", "memory", "status", "--index", "--agent", "whatsapp"], 300)
        st["last_rebuild"] = now
        state_p.write_text(json.dumps(st))
        rc, out = sh(["openclaw", "memory", "status", "--agent", "whatsapp"], 90)
        m = re.search(r"Indexed:\s*(\d+)/(\d+) files", out)
        healed = (rc == 0 and not re.search(r"Dirty:\s*yes", out)
                  and "Vector search: paused" not in out
                  and (not m or m.group(1) == m.group(2)))
        if healed:
            print("healed memory index (rebuild ok)")
            return
        problems.append("auto-rebuild attempted but index still unhealthy")
    else:
        problems.append("auto-rebuild skipped (rate-limited)")
    fails.append("memory index unhealthy: " + ", ".join(problems))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--alert", action="store_true")
    a = ap.parse_args()
    fails = []
    check_quick(fails)
    check_crons(fails)
    check_cron_errors(fails)
    check_cron_watchdog(fails)
    check_openrouter_budget(fails)
    check_veille(fails)
    check_guardrail_incidents(fails)
    check_personal_data(fails)
    check_model_cache(fails)
    check_model_residency(fails)
    check_memory_index(fails)
    if a.full:
        check_full(fails)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"{stamp} {'FAIL: ' + ' | '.join(fails) if fails else 'OK'}")
    if a.alert:
        if fails:
            alert(fails)
        # Keep the alert state on OK: if the same failure reappears within the
        # 12 h suppression window, no duplicate e-mail is sent. The state is
        # replaced only when a different failure set appears (alert()).
    return 1 if fails and not a.alert else 0


if __name__ == "__main__":
    sys.exit(main())
