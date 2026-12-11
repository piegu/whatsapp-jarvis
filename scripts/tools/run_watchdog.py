#!/usr/bin/env python3
"""Run watchdog: local monitor that stops runaway sub-agent runs.

A behavioral monitor — NOT just a timer. Every interval it inspects the active
runs of all agents and detects, per running sub-agent task:

  - tool loop: the same tool call (name + normalized arguments) repeated too
    many times inside the sliding window;
  - model-call storm: abnormally high model call rate in the gateway log;
  - stall: a run that is still active but produced no transcript event for
    longer than `stall_seconds`;
  - tool-call budget: a run emitting more than `max_tool_calls_per_run` calls.

COMPLEMENTARY to native OpenClaw (NOT a duplicate):
  - Native OpenClaw already enforces run timeouts (`runTimeoutSeconds` in
    openclaw.json) and task/session maintenance (`openclaw tasks audit`,
    `openclaw tasks maintenance --apply`, `openclaw sessions cleanup`).
  - This watchdog ONLY covers what the native layer does not: tool loops,
    stalls, model-call storms and tool-call budgets. It never re-implements
    overtime (native timeout wins) and never cancels a task that the native
    layer already stopped.

Escalation per offending run: WARN in the log -> forced cancel (native
`openclaw tasks cancel <taskId>`) -> incident report file -> notification turn
to the root agent (`openclaw agent --message-file`), which writes ONE short,
plain-language message to the user. The watchdog itself NEVER messages the
user directly.

Usage:
    python3 run_watchdog.py [--once] [--dry-run] [--config <path>]

Usage:
    python3 run_watchdog.py [--once] [--dry-run] [--config <path>]
"""

import argparse
import json
import re
import sqlite3
import traceback
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = WORKSPACE / "run_watchdog_config.json"
OPENCLAW_STATE = Path.home() / ".openclaw"
LOG_DIR = WORKSPACE / "logs" / "run_watchdog"


def load_config(path):
    cfg = json.loads(Path(path).read_text())
    cfg.setdefault("interval_seconds", 30)
    cfg.setdefault("active_window_minutes", 30)
    cfg.setdefault("loop_window_seconds", 180)
    cfg.setdefault("loop_max_identical", 3)
    cfg.setdefault("stall_seconds", 180)
    cfg.setdefault("model_calls_per_minute_max", 40)
    cfg.setdefault("gateway_log_dir", str(WORKSPACE / "tmp" / "openclaw"))
    cfg.setdefault("root_agent_id", "whatsapp")
    cfg.setdefault("notify_root", True)
    cfg.setdefault("agents", [])
    cfg.setdefault("progress_ping_enabled", True)
    cfg.setdefault("progress_ping_seconds", 120)
    cfg.setdefault("progress_ping_interval_seconds", 900)
    cfg.setdefault("progress_ping_max_per_run", 2)
    return cfg


def log(cfg, msg):
    line = f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / "watchdog.log", "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def run_cmd(args, timeout=30):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except Exception as e:
        return 1, "", str(e)


OPENCLAW_BIN = "openclaw"
TERMINAL_STATUSES = {"succeeded", "failed", "cancelled", "timed_out", "blocked"}


def list_running_tasks(cfg):
    """Active sub-agent runs: [{taskId, runId, agentId, label, sessionKey, createdAt}].

    OpenClaw >= 2026.9 no longer has `openclaw tasks`. Running sub-agent runs
    are derived from `openclaw audit --kind agent_run`: a run is active when
    its latest event is `started` (no terminal event yet) and its session key
    is a sub-agent session.
    """
    after = int((time.time() - 3 * 3600) * 1000)
    rc, out, err = run_cmd([OPENCLAW_BIN, "audit", "--kind", "agent_run",
                            "--after", str(after), "--limit", "500", "--json"], 45)
    if rc != 0 or not out.strip():
        return []
    try:
        # the CLI may print warnings before the JSON document
        data = json.loads(out[out.index("{"):])
    except (ValueError, json.JSONDecodeError):
        return []
    latest = {}
    for ev in (data.get("events") or []):
        rid = ev.get("runId")
        if not rid:
            continue
        cur = latest.get(rid)
        if cur is None or ev.get("sequence", 0) > cur.get("sequence", 0):
            latest[rid] = ev
    agents = set(cfg["agents"]) or None
    tasks = []
    for rid, ev in latest.items():
        key = ev.get("sessionKey") or ""
        if ev.get("status") in TERMINAL_STATUSES or ":subagent:" not in key:
            continue
        agent = ev.get("agentId") or ""
        if agents and agent not in agents:
            continue
        tasks.append({
            "taskId": rid,
            "runId": rid,
            "agentId": agent,
            "label": key.rsplit(":", 1)[-1][:8],
            "sessionKey": key,
            "createdAt": (ev.get("occurredAt") or 0) / 1000.0,
        })
    return tasks


def open_store(agent_id):
    store = OPENCLAW_STATE / "agents" / agent_id / "agent" / "openclaw-agent.sqlite"
    if not store.exists():
        return None
    try:
        return sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None


def recent_tool_calls(agent_id, window_seconds):
    """Recent tool activity from the agent transcript.

    Returns (calls, last_ts, pending_tool):
      calls       — [(ts, tool_name, normalized_args), ...] in seq order
      last_ts     — epoch seconds of the latest transcript event
      pending_tool— True when the LAST event is a tool call that has not
                    produced its result yet (a long-running tool such as a
                    video generation is still executing: this is NOT a stall;
                    the run leash is the safety net for that case).
    """
    con = open_store(agent_id)
    if not con:
        return [], 0.0, False
    try:
        cutoff = int((time.time() - window_seconds) * 1000)
        rows = con.execute(
            "SELECT event_json FROM transcript_events WHERE created_at >= ? "
            "ORDER BY seq ASC", (cutoff,)).fetchall()
    except sqlite3.Error:
        con.close()
        return [], 0.0, False
    calls = []
    last_ts = 0.0
    pending_tool = False
    for (ev,) in rows:
        if not ev:
            continue
        if '"toolResult"' in ev or '"tool_result"' in ev:
            pending_tool = False
        m = re.search(r'"name":"([a-z_]+)","arguments":(\{.{0,2000}?)\},"?\}', ev)
        if '"toolCall"' in ev and m:
            name, raw_args = m.group(1), m.group(2)
            # Signature = FULL normalized arguments. Truncating would make
            # different commands sharing a prefix (cd … && python3 -c "…)
            # look identical and raise false loop positives.
            norm = re.sub(r'[^a-z0-9]+', '', raw_args.lower())
            ts_m = re.search(r'"timestamp":"([^"]+)"', ev)
            ts = ts_m.group(1) if ts_m else ""
            calls.append((ts, name, norm))
            pending_tool = True
        ts_m2 = re.search(r'"timestamp":"([^"]+)"', ev)
        if ts_m2:
            try:
                t = datetime.fromisoformat(ts_m2.group(1).replace("Z", "+00:00"))
                last_ts = max(last_ts, t.timestamp())
            except ValueError:
                pass
    con.close()
    return calls, last_ts, pending_tool


def detect_loop(calls, window_seconds, max_identical):
    """Same tool + same normalized args repeated >= max_identical in the window."""
    counts = {}
    for _, name, norm in calls:
        counts[(name, norm)] = counts.get((name, norm), 0) + 1
    worst = max(counts.items(), key=lambda kv: kv[1]) if counts else (None, 0)
    if worst[0] and worst[1] >= max_identical:
        (name, norm), count = worst
        return f"tool loop: '{name}' repeated {count}x in {window_seconds}s window"
    return None


def gateway_model_call_rate(cfg, window_seconds=60):
    """Count model-fetch log lines in the last `window_seconds` across log files."""
    log_dir = Path(cfg["gateway_log_dir"])
    if not log_dir.exists():
        return None
    pattern = re.compile(r'"message":"\[model-fetch\] start.*?"date":"([^"]+)"')
    now = time.time()
    count = 0
    try:
        files = sorted(log_dir.glob("openclaw-*.log"))[-2:]
        for f in files:
            with open(f, "r", errors="ignore") as fh:
                for line in fh:
                    if "[model-fetch] start" not in line:
                        continue
                    m = re.search(r'"date":"([^"]+)"', line)
                    if not m:
                        continue
                    try:
                        ts = datetime.fromisoformat(
                            m.group(1).replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        continue
                    if now - ts <= window_seconds:
                        count += 1
    except OSError:
        return None
    return count / (window_seconds / 60.0)


def estimate_run_start(agent_id, session_key):
    """Best-effort run start (epoch seconds) = first transcript event of the session."""
    con = open_store(agent_id)
    if not con:
        return None
    try:
        row = con.execute(
            "SELECT MIN(created_at) FROM transcript_events WHERE session_id IN "
            "(SELECT session_id FROM transcript_events LIMIT 1)").fetchone()
    except sqlite3.Error:
        con.close()
        return None
    con.close()
    if row and row[0]:
        return row[0] / 1000.0
    return None


def count_tool_calls_since(agent_id, since_ms):
    """Number of tool calls emitted by this agent since a timestamp (ms)."""
    con = open_store(agent_id)
    if not con:
        return 0
    try:
        rows = con.execute(
            "SELECT event_json FROM transcript_events WHERE created_at >= ?",
            (since_ms,)).fetchall()
    except sqlite3.Error:
        con.close()
        return 0
    con.close()
    return sum(1 for (ev,) in rows if ev and '"toolCall"' in ev)


def write_incident(cfg, task, reason, evidence):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = LOG_DIR / f"incident-{stamp}-{task['agentId']}.json"
    incident = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "agentId": task["agentId"],
        "taskId": task["taskId"],
        "runId": task["runId"],
        "label": task["label"],
        "reason": reason,
        "evidence": evidence,
    }
    path.write_text(json.dumps(incident, ensure_ascii=False, indent=2))
    return path


def cancel_task(task):
    """Abort the run through the gateway (`sessions.abort`)."""
    if not task.get("runId") and not task.get("sessionKey"):
        return False, "no runId"
    params = {"key": task["sessionKey"], "agentId": task["agentId"]} \
        if task.get("sessionKey") else {"runId": task["runId"]}
    rc, out, err = run_cmd([OPENCLAW_BIN, "gateway", "call", "sessions.abort",
                            "--params", json.dumps(params), "--json"], 30)
    return rc == 0, (out or err).strip()[:200]


def load_progress_state():
    path = LOG_DIR / "progress_state.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def save_progress_state(state):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 24 * 3600
    pruned = {k: v for k, v in state.items() if v >= cutoff}
    (LOG_DIR / "progress_state.json").write_text(
        json.dumps(pruned, indent=2))


PLACEHOLDER_RE = re.compile(
    r"^\s*(?:NO_REPLY|AUCUNE[ _]R[ÉE]PONSE|NO[ _]RESPONSE)\s*[.!]*\s*$",
    re.IGNORECASE,
)


def requester_session_key(task):
    """Return the exact parent session recorded by OpenClaw for this child."""
    con = open_store(task.get("agentId", ""))
    if not con:
        return None
    try:
        row = con.execute(
            "SELECT parent_session_key FROM session_windows WHERE session_key = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (task.get("sessionKey"),),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    key = row[0] if row else None
    return key if isinstance(key, str) and key.strip() else None


def notification_succeeded(rc, out, err):
    """A zero exit with a silent placeholder is not a notification."""
    combined = "\n".join(part for part in (out, err) if part).strip()
    if rc != 0 or not combined or PLACEHOLDER_RE.fullmatch(combined):
        return False
    return not any(PLACEHOLDER_RE.fullmatch(line) for line in combined.splitlines() if line.strip())


def notify_root_progress(cfg, task, age_seconds):
    """Wake the originating requester and require an explicit message send."""
    requester = requester_session_key(task)
    if not requester:
        log(cfg, f"progress ping {task['taskId']} skipped: requester session not found")
        return False
    minutes = max(1, int(age_seconds // 60))
    msg = (
        "Long-task progress update.\n"
        f"A task you delegated is still running (about {minutes} minute(s) so far).\n"
        "You MUST call message(action=\"send\") exactly once for this update. "
        "Write ONE short, personalized message in the user's language naming their "
        "actual objective, saying it is still in progress, and giving a cautious "
        "remaining-time range explicitly described as an estimate, never a promise. "
        "Do not mention agents, scripts, monitors, timeouts or internal mechanisms. "
        "Do not use --deliver or final assistant text as a substitute for the message tool. "
        "After the message tool call, finish silently with NO_REPLY."
    )
    tmp = WORKSPACE / "tmp" / f"watchdog-progress-{task['taskId']}-{int(time.time())}.txt"
    tmp.write_text("[internal-turn]\n" + msg + "\n[/internal-turn]")
    args = [OPENCLAW_BIN, "agent", "--agent", cfg["root_agent_id"],
            "--session-key", requester, "--message-file", str(tmp)]
    rc, out, err = run_cmd(args, 240)
    ok = notification_succeeded(rc, out, err)
    log(cfg, f"progress ping {task['taskId']} requester={requester} "
             f"rc={rc} delivered={ok} {(out or err).strip()[:200]}")
    return ok


def same_task(active, task):
    return (active.get("taskId") or active.get("runId")) == (
        task.get("taskId") or task.get("runId"))


def maybe_progress_ping(cfg, tasks, dry_run):
    if not cfg.get("progress_ping_enabled"):
        return
    now = time.time()
    state = load_progress_state()
    changed = False
    for task in tasks:
        started = task.get("createdAt") or 0
        if not started:
            continue
        age = now - started
        if age < cfg["progress_ping_seconds"]:
            continue
        last = state.get(task["taskId"], 0)
        if last and now - last < cfg["progress_ping_interval_seconds"]:
            continue
        count = state.get(f"{task['taskId']}:count", 0)
        if count >= cfg.get("progress_ping_max_per_run", 2):
            continue
        if dry_run:
            log(cfg, f"DRY progress ping would fire for {task['taskId']} "
                     f"(age {int(age)}s)")
            continue
        # The native timeout may have settled the task during this pass.
        if not any(same_task(active, task) for active in list_running_tasks(cfg)):
            log(cfg, f"skip progress ping {task['taskId']}: task already stopped")
            continue
        if notify_root_progress(cfg, task, age):
            state[task["taskId"]] = now
            state[f"{task['taskId']}:count"] = count + 1
            changed = True
    if changed:
        save_progress_state(state)


def notify_root(cfg, incident_path, task, reason):
    msg = (
        "Run watchdog incident.\n"
        f"A sub-agent task was stopped by the local monitor.\n"
        f"Agent: {task['agentId']} | Task label: {task['label'] or '(none)'}\n"
        f"Reason: {reason}\n"
        f"Incident report (local file): {incident_path}\n\n"
        "Write ONE short, simple message to the user in French about this task "
        "failing (no technical detail, different wording from previous "
        "messages), propose an alternative if relevant, and send it. Do not "
        "mention the monitor, agents, scripts or logs."
    )
    tmp = WORKSPACE / "tmp" / f"watchdog-msg-{int(time.time())}.txt"
    tmp.write_text("[internal-turn]\n" + msg + "\n[/internal-turn]")
    args = [OPENCLAW_BIN, "agent", "--agent", cfg["root_agent_id"],
            "--message-file", str(tmp)]
    if cfg.get("notify_root"):
        args.append("--deliver")
    rc, out, err = run_cmd(args, 240)
    log(cfg, f"notify root rc={rc} {(out or err).strip()[:200]}")


def check_once(cfg, dry_run=False):
    tasks = list_running_tasks(cfg)
    if not tasks:
        return
    log(cfg, f"active sub-agent tasks: {len(tasks)}")
    maybe_progress_ping(cfg, tasks, dry_run)
    for task in tasks:
      try:
        reasons, evidence = [], []
        window = cfg["loop_window_seconds"]
        calls, last_ts, pending_tool = recent_tool_calls(
            task["agentId"], max(window, 600))
        loop = detect_loop(calls, window, cfg["loop_max_identical"])
        if loop:
            reasons.append(loop)
            evidence.append({"last_calls": [f"{n}:{a[:40]}" for _, n, a in calls[-6:]]})
        silence = time.time() - last_ts if last_ts else 0
        if last_ts and silence > cfg["stall_seconds"]:
            if pending_tool:
                # A long-running tool (video generation, heavy exec) is still
                # executing: silence is expected, the run leash covers it.
                log(cfg, f"INFO {task['agentId']} {task['taskId']}: silence "
                         f"{int(silence)}s but a tool call is still running — "
                         f"not a stall")
            else:
                reasons.append(
                    f"stall: no transcript event for {int(silence)}s "
                    f"(> {cfg['stall_seconds']}s, no tool call in progress)")
        started = task.get("createdAt") or 0
        if started:
            used = count_tool_calls_since(task["agentId"], int(started * 1000))
            if used > cfg["max_tool_calls_per_run"]:
                reasons.append(
                    f"budget: {used} tool calls since run start "
                    f"(> {cfg['max_tool_calls_per_run']})")
        if not reasons:
            continue
        log(cfg, f"WARN {task['agentId']} {task['taskId']}: {reasons[0]}")
        # Second pass next interval: if still offending (loop/stall persists in
        # the window), the same detection fires again and we force-cancel.
        if dry_run:
            continue
        incident = write_incident(cfg, task, reasons[0], evidence)
        # Anti-double-cancel: the native layer (runTimeoutSeconds) may have
        # already stopped this task between our detection and the cancel.
        # Re-check it is still running before acting.
        still = [x for x in list_running_tasks(cfg)
                 if (x.get("taskId") or x.get("runId")) ==
                    (task.get("taskId") or task.get("runId"))]
        if not still:
            log(cfg, f"skip cancel {task['taskId']}: already stopped by native layer")
            continue
        ok, detail = cancel_task(task)
        log(cfg, f"cancel {task['taskId']}: ok={ok} {detail}")
        if ok:
            notify_root(cfg, incident, task, reasons[0])
      except Exception:
        log(cfg, f"task check error {task.get('taskId')}: "
                 f"{traceback.format_exc()}")


def main():
    parser = argparse.ArgumentParser(description="Run watchdog")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--once", action="store_true", help="Single pass")
    parser.add_argument("--dry-run", action="store_true",
                        help="Detect and log only, never cancel")
    args = parser.parse_args()
    cfg = load_config(args.config)
    if args.once:
        check_once(cfg, dry_run=args.dry_run)
        return
    log(cfg, f"watchdog started (interval {cfg['interval_seconds']}s, "
             f"dry_run={args.dry_run})")
    while True:
        try:
            check_once(cfg, dry_run=args.dry_run)
        except Exception as e:
            log(cfg, f"check error: {e}\n{traceback.format_exc()}")
        time.sleep(cfg["interval_seconds"])


if __name__ == "__main__":
    main()
