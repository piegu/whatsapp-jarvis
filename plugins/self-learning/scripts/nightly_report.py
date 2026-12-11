#!/usr/bin/env python3
"""Self-learning nightly report.

Reads ALL already-recorded sources (no realtime capture) and produces one
unified report covering the six self-learning families:

  1. User knowledge        -> system/user_profile/  (USER.md, user-knowledge.md)
  2. Jarvis speech/errors  -> system/watcher/ (promises.jsonl, watcher-alerts.jsonl,
                              behavior-notes.md, positive-notes.md)
  3. AGENTS.md conformance -> AGENTS.md delta vs observed behavior (logs)
  4. AI costs per action   -> trajectory_runtime_events (model.completed usage.cost)
  5. Gateway/bootstrap     -> gateway-health, md-health, run_watchdog logs
  6. Latency & flow        -> trajectory_runtime_events + transcript_events

Output: system/self-learning/reports/YYYY-MM-DD.md (+ a machine summary jsonl).
Action V1: send the report to instance.json.report_email (never to WhatsApp).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[3]
OPENCLAW_HOME = Path(os.environ.get("OPENCLAW_HOME", Path.home() / ".openclaw"))

ROOT_AGENT_DB = OPENCLAW_HOME / "agents" / "whatsapp" / "agent" / "openclaw-agent.sqlite"
INSTANCE_FILE = WORKSPACE / "instance.json"
OUT_DIR = WORKSPACE / "system" / "self-learning" / "reports"
AUDIT_DIR = WORKSPACE / "system" / "self-learning" / "audit"
WATCHER_DIR = WORKSPACE / "system" / "watcher"
USER_PROFILE_DIR = WORKSPACE / "system" / "user_profile"
FINANCE_DIR = WORKSPACE / "system" / "finance"
QUALITY_DIR = WORKSPACE / "system" / "quality"
RETENTION_DAYS = int(os.environ.get("SELF_LEARNING_RETENTION_DAYS", "60"))


def log(msg):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_instance():
    try:
        return json.loads(INSTANCE_FILE.read_text())
    except Exception:
        return {}


def report_email():
    return load_instance().get("report_email")


def read_jsonl(path: Path, n=-1):
    if not path.exists():
        return []
    out = []
    try:
        with path.open() as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
                if n > 0 and len(out) >= n:
                    break
    except Exception:
        pass
    return out


def tail(path: Path, n=5):
    if not path.exists():
        return []
    try:
        lines = path.read_text(errors="replace").splitlines()
        return lines[-n:]
    except Exception:
        return []


# ---------------------------------------------------------------- family sources

def family_1_user(since: datetime):
    """User knowledge: profile + knowledge + provenance."""
    out = {"updated_profiles": [], "notes": []}
    if USER_PROFILE_DIR.exists():
        for f in sorted(USER_PROFILE_DIR.glob("*.md")):
            st = f.stat()
            if datetime.fromtimestamp(st.st_mtime) >= since:
                out["updated_profiles"].append(f.name)
    profile = WORKSPACE / "USER.md"
    if profile.exists() and datetime.fromtimestamp(profile.stat().st_mtime) >= since:
        out["updated_profiles"].append("USER.md")
    return out


def family_2_speech(since: datetime):
    """Jarvis speech & errors: promises, alerts, behavior/positive notes."""
    out = {"promises_today": 0, "alerts_today": 0, "total_promises": 0,
           "total_alerts": 0, "behavior_notes": [], "positive_notes": [],
           "alert_categories": {}, "alert_severities": {}, "alert_examples": []}
    for p in (WATCHER_DIR / "promises.jsonl",):
        rows = read_jsonl(p)
        out["total_promises"] = len(rows)
        for r in rows:
            ts = r.get("ts") or r.get("timestamp") or r.get("date") or r.get("created_at") or ""
            if ts and since <= _parse_ts(ts):
                out["promises_today"] += 1
    for p in (WATCHER_DIR / "watcher-alerts.jsonl",):
        rows = read_jsonl(p)
        out["total_alerts"] = len(rows)
        for r in rows:
            ts = r.get("ts") or r.get("timestamp") or r.get("date") or ""
            if ts and since <= _parse_ts(ts):
                out["alerts_today"] += 1
                cat = r.get("category") or "unknown"
                sev = r.get("severity") or "unknown"
                out["alert_categories"][cat] = out["alert_categories"].get(cat, 0) + 1
                out["alert_severities"][sev] = out["alert_severities"].get(sev, 0) + 1
                if len(out["alert_examples"]) < 3:
                    txt = (r.get("text") or "").strip()
                    if txt:
                        out["alert_examples"].append({"category": cat, "severity": sev, "text": txt[:140]})
    for name in ("behavior-notes.md", "positive-notes.md"):
        f = WATCHER_DIR / name
        if f.exists() and datetime.fromtimestamp(f.stat().st_mtime) >= since:
            out["behavior_notes"].append(name) if name.startswith("behavior") else out["positive_notes"].append(name)
    return out


def _parse_ts(v):
    """Parse epoch-ms, epoch-s or ISO8601 into a naive UTC datetime."""
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000 if v > 1e12 else v, tz=None).astimezone()
    try:
        s = str(v).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except Exception:
        return datetime.min


def family_4_costs(since: datetime, db_path: Path):
    """AI costs per action from trajectory_runtime_events model.completed."""
    out = {"events": 0, "runs": set(), "total_cost": 0.0, "by_model": {}, "by_agent": {}}
    if not db_path.exists():
        return out
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception:
        return out
    try:
        rows = con.execute(
            "SELECT event_json FROM trajectory_runtime_events WHERE event_json LIKE '%model.completed%'"
        ).fetchall()
    except Exception:
        rows = []
    finally:
        con.close()
    for (ej,) in rows:
        try:
            d = json.loads(ej)
        except Exception:
            continue
        if d.get("type") != "model.completed":
            continue
        ts = d.get("ts") or d.get("timestamp") or 0
        if ts and since > _parse_ts(ts):
            continue
        usage = (d.get("data") or {}).get("usage") or {}
        cost = usage.get("cost", {}).get("total", 0.0) or 0.0
        model = d.get("modelId", "unknown")
        session = d.get("sessionKey", "unknown")
        out["events"] += 1
        out["runs"].add(d.get("runId"))
        out["total_cost"] += cost
        out["by_model"][model] = out["by_model"].get(model, {"calls": 0, "cost": 0.0})
        out["by_model"][model]["calls"] += 1
        out["by_model"][model]["cost"] += cost
        agent = session.split("/")[0] if "/" in session else session
        # Anonymize any phone number in the agent key (never leak user data).
        agent = re.sub(r"\+?\d{10,15}", "+55…XXXX", agent)
        out["by_agent"][agent] = out["by_agent"].get(agent, {"calls": 0, "cost": 0.0})
        out["by_agent"][agent]["calls"] += 1
        out["by_agent"][agent]["cost"] += cost
    out["runs"] = sorted(out["runs"])
    return out


def family_5_health(since: datetime, workdir: Path):
    """Gateway/bootstrap health: gateway-health + md-health + watchdog logs."""
    out = {"gateway_failures": 0, "md_condensed": 0, "watchdog": 0, "recent": []}
    # gateway-health writes to logs? check
    for name, kind in (("gateway-health.log", "gateway"), ("md-health.log", "md"),
                       ("run_watchdog.log", "watchdog"), ("gateway-health.json", "gateway")):
        f = workdir / "logs" / name
        if not f.exists():
            continue
        for line in tail(f, 20):
            if kind == "gateway" and re.search(r"(restart|fail|down|exit|error)", line, re.I):
                out["gateway_failures"] += 1
                out["recent"].append(line.strip()[:120])
            if kind == "md" and re.search(r"(condens|compact|truncat)", line, re.I):
                out["md_condensed"] += 1
            if kind == "watchdog" and re.search(r"(stop|force|kill|timeout)", line, re.I):
                out["watchdog"] += 1
    return out


def family_6_latency(since: datetime, db_path: Path):
    """Latency & flow from trajectory_runtime_events (per runId)."""
    out = {"runs_today": 0, "total_flow": 0, "total_duration_ms": 0,
           "duration_ms": [], "per_agent": {}, "call_chain": [], "slow_runs": []}
    if not db_path.exists():
        return out
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception:
        return out
    try:
        rows = con.execute("SELECT event_json, seq FROM trajectory_runtime_events").fetchall()
    except Exception:
        rows = []
    finally:
        con.close()
    by_run = {}
    for (ej, _seq) in rows:
        try:
            d = json.loads(ej)
        except Exception:
            continue
        run = d.get("runId")
        if not run:
            continue
        t = d.get("ts") or d.get("timestamp") or 0
        if t and since > _parse_ts(t):
            continue
        by_run.setdefault(run, []).append((d.get("type"), t))
    for run, events in by_run.items():
        if not events:
            continue
        times = [t for (_ty, t) in events if t]
        if times:
            lo, hi = min(times), max(times)
            dur_ms = _delta_ms(lo, hi)
            out["total_duration_ms"] += dur_ms
            out["duration_ms"].append(dur_ms)
        out["runs_today"] += 1
        out["total_flow"] += len(events)
        # chain
        chain = [ty for (ty, _t) in sorted(events, key=lambda x: x[1] or 0)]
        out["call_chain"].append(" -> ".join(chain[:10]))
        if dur_ms:
            out["slow_runs"].append((dur_ms, re.sub(r"\+?\d{10,15}", "+55…XXXX", run)))
    if out["duration_ms"]:
        out["avg_duration_ms"] = sum(out["duration_ms"]) / len(out["duration_ms"])
        ds = sorted(out["duration_ms"])
        n = len(ds)
        out["p50_ms"] = ds[n // 2]
        out["p95_ms"] = ds[int(n * 0.95) - 1]
        out["max_ms"] = ds[-1]
    else:
        out["avg_duration_ms"] = 0
        out["p50_ms"] = out["p95_ms"] = out["max_ms"] = 0
    out["slow_runs"] = sorted(out["slow_runs"], reverse=True)[:5]
    return out


def _delta_ms(a, b):
    """Duration between two timestamps (epoch-ms or ISO) in milliseconds."""
    ta, tb = _parse_ts(a), _parse_ts(b)
    if ta is datetime.min or tb is datetime.min:
        return 0
    return abs((tb - ta).total_seconds()) * 1000.0


def family_3_conformance(since: datetime, workdir: Path):
    """AGENTS.md conformance — delta on hard rules observed in logs/profiles."""
    out = {"notes": [], "checks": []}
    checks = [
        ("no internal paths", re.compile(r"(internal path|/home/[^\s]+|/Users/[^\s]+)", re.I)),
        # Guardrail blocks are the guard working as intended (inbound injection
        # stopped), not a conformance failure — tracked separately as INFO.
        ("language rule", re.compile(r"(respond in french|langue|french|language)", re.I)),
    ]
    af = workdir / "logs" / "message-guardrail.log"
    if af.exists():
        lines = af.read_text(errors="replace").splitlines()
        # Only consider lines within the report window (the log is append-only
        # and never rotated, so the tail can contain stale historical flags).
        windowed = []
        for l in lines:
            m = re.match(r"\[(\d{4}-\d{2}-\d{2})", l)
            if m:
                try:
                    day = datetime.strptime(m.group(1), "%Y-%m-%d")
                except Exception:
                    continue
                if day >= since:
                    windowed.append(l)
        # Test runs (run id containing "test-") are diagnostic sessions, not
        # production incidents: exclude them from conformance flags.
        windowed = [l for l in windowed if "test-run-" not in l]
        # archive-gate lines are internal media-archival bookkeeping (they
        # legitimately contain local paths) — not user-facing leaks.
        windowed = [l for l in windowed if not l.lstrip("[").startswith("archive-gate") and "archive-gate:" not in l]
        for label, rx in checks:
            matches = [l for l in windowed if rx.search(l)]
            if matches:
                out["checks"].append({"rule": label, "flag_lines": len(matches),
                                      "examples": [m.strip()[:160] for m in matches[:2]]})
    # Successful guard blocks (INBOUND block: guard: unsafe) are the guard
    # doing its job — report them as informational, never as ACTION items.
    guard_ok = [l for l in windowed if "INBOUND block: guard:" in l]
    if guard_ok:
        out["guard_blocks_ok"] = len(guard_ok)
    return out


def family_7_trends(days: int = 14):
    """Quality trend metrics from system/quality/metrics.jsonl (written by
    whatsapp_quality_auditor). Shows whether rules are trending down and promises kept
    trending up over the last `days` days."""
    out = {"days": days, "points": 0, "rules_applied": 0, "corrections": 0,
           "promises_open": [], "promises_overdue": [], "alerts": [],
           "ai_qs": [], "rules_applied_dates": []}
    rows = read_jsonl(QUALITY_DIR / "metrics.jsonl")
    cutoff = datetime.now() - timedelta(days=days)
    for r in rows:
        d = r.get("date") or r.get("ts") or ""
        try:
            day = datetime.strptime(str(d)[:10], "%Y-%m-%d")
        except Exception:
            continue
        if day < cutoff:
            continue
        out["points"] += 1
        out["rules_applied"] += int(r.get("rules_applied", 0) or 0)
        out["corrections"] += int(r.get("corrections_written", 0) or 0)
        out["promises_open"].append(int(r.get("promises_open", 0) or 0))
        out["promises_overdue"].append(int(r.get("promises_overdue", 0) or 0))
        out["alerts"].append(int(r.get("alerts", 0) or 0))
        out["ai_qs"].append(int(r.get("ai_qs", 0) or 0))
        if r.get("rules_applied_dates"):
            out["rules_applied_dates"].extend(r["rules_applied_dates"])
    # Fallback: if quality_auditor has not written metrics.jsonl yet, derive
    # today's trend point directly from the watcher files so section 7 is not
    # permanently empty. This is 0-token and keeps the report actionable.
    if out["points"] == 0:
        today = datetime.now().strftime("%Y-%m-%d")
        promises = read_jsonl(WATCHER_DIR / "promises.jsonl")
        alerts = read_jsonl(WATCHER_DIR / "watcher-alerts.jsonl")
        open_n = sum(1 for r in promises if r.get("status") == "open")
        overdue_n = sum(1 for a in alerts if a.get("category") == "promise_overdue")
        out["points"] = 1
        out["promises_open"].append(open_n)
        out["promises_overdue"].append(overdue_n)
        out["alerts"].append(len(alerts))
        out["date"] = today
    return out


# ------------------------------------------------------------------- report

def _tool_call_seqs(db_path: Path, since: datetime):
    """Return set of seqs that contain a tool call (toolResult / toolName)."""
    if not db_path.exists():
        return set()
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception:
        return set()
    try:
        rows = con.execute(
            "SELECT seq, event_json FROM transcript_events WHERE event_json LIKE '%toolName%'"
        ).fetchall()
    except Exception:
        rows = []
    finally:
        con.close()
    out = set()
    for seq, ej in rows:
        try:
            d = json.loads(ej)
        except Exception:
            continue
        m = d.get("message") or {}
        if m.get("role") == "toolResult" or m.get("toolName"):
            out.add(seq)
    return out


def _calendar_events_in_window(since: datetime):
    """Best-effort list of calendar events created in the window (0-token).
    Returns (events, ok). ok=False when the calendar API is unavailable."""
    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "calendar"))
        import calendar_watcher as cw
        service = cw.get_service()
        cal_id = None
        for c in service.calendarList().list().execute().get("items", []):
            if c.get("primary"):
                cal_id = c["id"]
                break
        if not cal_id:
            return [], False
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("UTC")
        time_min = since.replace(tzinfo=tz).isoformat()
        time_max = (datetime.now(ZoneInfo("UTC")) + timedelta(days=1)).isoformat()
        events = (
            service.events()
            .list(calendarId=cal_id, timeMin=time_min, timeMax=time_max,
                  singleEvents=True, orderBy="startTime")
            .execute().get("items", [])
        )
        return events, True
    except Exception:
        return [], False


def family_8_hallucination(since: datetime, db_path: Path):
    """Structural, fact-verifiable hallucination / integrity checks (0-token).

    Only checks claims that CAN be verified against a source of truth:
      - A 'done/saved/scheduled' claim (confirm_done / confirm_scheduled), an
        action promise (promise_deliver_file / promise_action / promise_remind),
        or a current-state claim (state_claim, e.g. "no email from X") made in
        the window, with NO tool call in the same turn -> likely a hallucinated
        action or an unverified state assertion.
      - Reminder promises vs actual calendar events (best-effort).
      - Leak alarms (leak_*) recorded in the window -> synthesized for review.

    Non-verifiable facts (opinions, summaries, general knowledge) are NOT
    checked here: the a priori lever (AGENTS.md generic principles) is the main
    defence, and the daily quality batch does the semantic review.
    """
    out = {"claims_without_action": [], "action_promises": 0,
           "reminder_promises": 0, "calendar_events": 0, "calendar_ok": False,
           "leak_alerts": [], "leak_categories": {}}
    tool_seqs = _tool_call_seqs(db_path, since)
    action_cats = {"promise_deliver_file", "promise_action", "promise_remind",
                   "confirm_scheduled", "confirm_done", "state_claim"}
    for r in read_jsonl(WATCHER_DIR / "promises.jsonl"):
        ts = r.get("ts") or r.get("created_at") or r.get("date") or ""
        if ts and since > _parse_ts(ts):
            continue
        cat = r.get("category", "")
        if cat not in action_cats:
            continue
        if r.get("needs_llm"):
            continue  # only confirmed (>=0.75) claims are structurally checkable
        out["action_promises"] += 1
        if cat in ("promise_remind", "confirm_scheduled"):
            out["reminder_promises"] += 1
        seq = r.get("message_seq") or r.get("source_seq") or 0
        # A tool call in the same turn (seq..seq+15) is evidence of action.
        acted = any(s in tool_seqs for s in range(int(seq), int(seq) + 16))
        if not acted:
            out["claims_without_action"].append({
                "category": cat,
                "text": (r.get("text") or "")[:120],
                "message_seq": seq,
            })
    # Calendar cross-check (best-effort).
    events, ok = _calendar_events_in_window(since)
    out["calendar_ok"] = ok
    out["calendar_events"] = len(events)
    # Leak alarms recorded in the window (from the watcher).
    for a in read_jsonl(WATCHER_DIR / "watcher-alerts.jsonl"):
        ts = a.get("ts") or ""
        if ts and since > _parse_ts(ts):
            continue
        cat = a.get("category", "")
        if cat.startswith("leak_"):
            out["leak_alerts"].append({
                "category": cat,
                "severity": a.get("severity", ""),
                "text": (a.get("text") or "")[:120],
                "message_seq": a.get("message_seq"),
            })
            out["leak_categories"][cat] = out["leak_categories"].get(cat, 0) + 1
    return out





def family_9_prefix_cost(day=None):
    """Prefix size (from prefix_monitor baseline) + OpenRouter spend for the Jarvis key."""
    if day is None:
        day = datetime.now() - timedelta(days=1)
    out = {"prefix": None, "openrouter": None, "alerts": []}
    baseline = WORKSPACE / "system" / "digest" / "prefix_baseline.json"
    if baseline.exists():
        try:
            out["prefix"] = json.loads(baseline.read_text())
        except Exception:
            pass
    # JARVIS-FIX 2026-11-14: the live OpenRouter /key endpoint reports the
    # CURRENT calendar day/week/month at generation time (~06:00 UTC), not the
    # reported day. Use the local collector (jarvis_costs.json, refreshed
    # periodically by an optional cost collector) and slice it to the report
    # day / trailing 7 days / trailing 30 days instead.
    try:
        costs_path = WORKSPACE / "system" / "costs" / "jarvis_costs.json"
        costs = json.loads(costs_path.read_text())
        days = costs.get("daily", [])
        day_str = day.strftime("%Y-%m-%d")
        def _sum(lo, hi):
            return round(sum(d.get("usage", 0) for d in days if lo <= d.get("date", "") <= hi), 4)
        out["openrouter"] = {
            "daily": _sum(day_str, day_str),
            "weekly": _sum((day - timedelta(days=6)).strftime("%Y-%m-%d"), day_str),
            "monthly": round(sum(d.get("usage", 0) for d in days), 4),
        }
        # 2026-11-16: report the key's own budget headroom (live /key endpoint,
        # 0-token) so the nightly report shows how close the weekly limit is.
        try:
            import urllib.request as _ur
            cfg = json.loads((OPENCLAW_HOME / "openclaw.json").read_text())
            _key = cfg["models"]["providers"]["openrouter"]["apiKey"]
            _req = _ur.Request("https://openrouter.ai/api/v1/key",
                               headers={"Authorization": f"Bearer {_key}"})
            _data = json.loads(_ur.urlopen(_req, timeout=10).read())["data"]
            _b = (_data.get("budgets") or [{}])[0]
            _limit = float(_b.get("limit_usd") or 0)
            if _limit > 0:
                out["openrouter"]["budget"] = {
                    "limit": _limit,
                    "spend": float(_b.get("spend_usd") or 0),
                    "remaining": float(_b.get("remaining_usd") or 0),
                    "resets_at": (_b.get("resets_at") or "")[:10],
                }
        except Exception:
            pass
    except Exception as e:
        out["openrouter_error"] = str(e)
    # Alerts from the prefix monitor's own logic (re-read baseline alerts)
    if out["prefix"]:
        pf = out["prefix"]
        for f, info in pf.get("files", {}).items():
            limit = {"AGENTS.md": 20000, "SOUL.md": 20000, "IDENTITY.md": 20000, "USER.md": 4000, "MEMORY.md": 20000}.get(f, 20000)
            if info.get("chars", 0) > limit:
                out["alerts"].append(f"{f}: {info['chars']} chars exceeds OpenClaw limit {limit}")
        if pf.get("total_chars", 0) > 60000:
            out["alerts"].append(f"Total bootstrap: {pf['total_chars']} chars exceeds OpenClaw total limit 60000")
    return out


def family_10_system_check(since: datetime, workdir: Path):
    """Summarize system_check.py results from logs/system-check.log over the report window."""
    out = {"total": 0, "fails": 0, "oks": 0, "problems": {}, "recent": []}
    log = workdir / "logs" / "system-check.log"
    if not log.exists():
        return out
    for line in log.read_text(errors="replace").splitlines():
        m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (FAIL|OK)(?:: (.*))?", line)
        if not m:
            continue
        ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        if ts < since:
            continue
        out["total"] += 1
        if m.group(2) == "OK":
            out["oks"] += 1
            continue
        out["fails"] += 1
        detail = (m.group(3) or "").strip()
        for item in detail.split(" | "):
            item = item.strip()
            if not item:
                continue
            out["problems"][item] = out["problems"].get(item, 0) + 1
        if len(out["recent"]) < 5:
            out["recent"].append(f"{m.group(1)} {detail[:140]}")
    return out



def family_12_openclaw_update():
    """OpenClaw version surveillance: installed vs latest (npm registry) + GitHub release notes."""
    import urllib.request
    out = {"installed": None, "latest": None, "behind": 0, "release_notes": None, "error": None}
    try:
        package = os.environ.get("OPENCLAW_PACKAGE_JSON", "")
        out["installed"] = json.loads(Path(package).read_text())["version"] if package else "unknown"
    except Exception as e:
        out["error"] = f"installed version read failed: {e}"
    try:
        req = urllib.request.Request("https://registry.npmjs.org/openclaw/latest", headers={"User-Agent": "jarvis-ops"})
        out["latest"] = json.loads(urllib.request.urlopen(req, timeout=15).read())["version"]
    except Exception as e:
        out["error"] = out.get("error") or f"npm registry check failed: {e}"
    if out["installed"] and out["latest"]:
        try:
            def vkey(v):
                return [int(x) for x in re.findall(r"\d+", v)]
            out["behind"] = 1 if vkey(out["latest"]) > vkey(out["installed"]) else 0
        except Exception:
            out["behind"] = 0 if out["installed"] == out["latest"] else 1
    if out["behind"]:
        try:
            req = urllib.request.Request(
                "https://api.github.com/repos/openclaw/openclaw/releases/latest",
                headers={"User-Agent": "jarvis-ops", "Accept": "application/vnd.github+json"},
            )
            rel = json.loads(urllib.request.urlopen(req, timeout=15).read())
            out["release_notes"] = {"tag": rel.get("tag_name"), "url": rel.get("html_url"), "body": (rel.get("body") or "")[:4000]}
        except Exception as e:
            out["release_notes_error"] = str(e)
    return out


def family_11_post_upgrade(since: datetime, workdir: Path):
    """Summarize post-upgrade-check.sh results from logs/post-upgrade-check.log over the report window."""
    out = {"runs": 0, "passes": 0, "fails": 0, "recent": []}
    log = workdir / "logs" / "post-upgrade-check.log"
    if not log.exists():
        return out
    for line in log.read_text(errors="replace").splitlines():
        m = re.match(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] === post-upgrade check done: (PASS|FAIL)", line)
        if not m:
            continue
        ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        if ts < since:
            continue
        out["runs"] += 1
        if m.group(2) == "PASS":
            out["passes"] += 1
        else:
            out["fails"] += 1
        if len(out["recent"]) < 5:
            out["recent"].append(m.group(0))
    return out


def _advice(priority, text):
    return f"  - **{priority}**: {text}"


def render(fams, since, email):
    L = []
    L.append("# Jarvis Self-learning — Nightly Report")
    L.append(f"\nDate: {since.strftime('%Y-%m-%d')} | Recipient: {email or 'NOT SET'}")
    L.append("\n> This report is written to be **actionable**: each section ends with what it means and what to do.\n")

    # ---- Executive summary ----
    L.append("## 0. Executive summary")
    s = fams["speech"]
    co = fams["costs"]
    la = fams["latency"]
    h = fams["health"]
    c = fams["conformance"]
    t = fams["trends"]
    hc = fams["hallucination"]
    u = fams["user"]
    issues = []
    info_issues = []
    if s["alerts_today"]:
        top_cat = max(s["alert_categories"].items(), key=lambda kv: kv[1])[0] if s["alert_categories"] else "unknown"
        issues.append(f"{s['alerts_today']} alerts today (top: {top_cat}) — review the top category and clear overdue items.")
    if c["checks"]:
        for ch in c["checks"]:
            issues.append(f"Conformance: {ch['rule']} flagged in {ch['flag_lines']} lines — see section 3.")
    if c.get("guard_blocks_ok"):
        info_issues.append(f"{c['guard_blocks_ok']} inbound guard block(s) today — guard worked as intended (section 3).")
    if la.get("p95_ms", 0) and la["p95_ms"] > 30000:
        issues.append(f"Latency p95 is {la['p95_ms']/1000:.1f}s — investigate slow runs (section 6).")
    if co["total_cost"] > 1.0:
        issues.append(f"Daily cost ${co['total_cost']:.2f} is above the $1.00 threshold — review model usage (section 4).")
    if hc["claims_without_action"]:
        issues.append(f"{len(hc['claims_without_action'])} action claim(s) without a tool call — possible hallucinated action (section 8).")
    if hc["leak_alerts"]:
        issues.append(f"{len(hc['leak_alerts'])} integrity leak(s) detected (section 8).")
    pc = fams.get("prefix_cost", {})
    if pc.get("alerts"):
        issues.append(f"Prompt prefix alert: {pc['alerts'][0]} — see section 9.")
    if pc.get("openrouter") and pc["openrouter"].get("daily", 0) > 1.0:
        issues.append(f"OpenRouter daily spend ${pc['openrouter']['daily']:.2f} above $1.00 — see section 9.")
    sc = fams.get("syscheck", {})
    if sc.get("fails", 0) > 0:
        top = max(sc["problems"].items(), key=lambda kv: kv[1])[0] if sc["problems"] else "unknown"
        issues.append(f"System check failed {sc['fails']}x in 24h (top: {top}) — see section 10.")
    # INFO items are not problems: keep them out of "Needs attention" and out
    # of the top recommended action so the email only escalates real issues.
    info_issues += [i[len("INFO:"):].strip() for i in issues if i.startswith("INFO:")]
    issues = [i for i in issues if not i.startswith("INFO:")]
    if not issues:
        issues.append("No critical signals today — the system behaved within expected bounds.")
    # Real positives for the executive summary (actionable, not boilerplate).
    positives = []
    # JARVIS-FIX 2026-11-14: the $1.00 budget applies to the full OpenRouter
    # key spend (section 9), not just the per-run model-call cost (section 4).
    orr = (fams.get("prefix_cost") or {}).get("openrouter") or {}
    if orr and orr.get("daily", 0) <= 1.0:
        positives.append(f"Daily AI cost ${orr['daily']:.2f} within the $1.00 budget")
    if la.get("p95_ms", 0) and la["p95_ms"] <= 15000:
        positives.append(f"Latency p95 {la['p95_ms']/1000:.1f}s within expected bounds")
    if h.get("gateway_failures", 0) == 0:
        positives.append("Gateway and bootstrap healthy (0 failures/restarts)")
    if u.get("updated_profiles"):
        positives.append(f"User profiles refreshed ({', '.join(u['updated_profiles'])})")
    if not positives:
        positives.append("No critical signals today — the system behaved within expected bounds.")
    L.append("- **What is going well:** " + "; ".join(positives))
    L.append("- **Needs attention:**")
    for it in issues:
        L.append(f"  - {it}")
    if info_issues:
        L.append("- **Informational:** " + " | ".join(info_issues))
    L.append("- **Top recommended action:** " + (issues[0] if issues else "keep monitoring; no action required."))
    L.append("")

    # ---- 1. User knowledge ----
    L.append("## 1. User knowledge")
    L.append(f"- Profiles updated today: {', '.join(u['updated_profiles']) or '(none)'}")
    if u["updated_profiles"]:
        L.append(_advice("INFO", "Profiles were refreshed. No action needed unless a profile looks stale."))
    else:
        L.append(_advice("INFO", "No profile updated today. Expected if no new user data arrived."))
    L.append("")

    # ---- 2. Jarvis speech & errors ----
    L.append("## 2. Jarvis speech & errors")
    L.append(f"- Promises today: {s['promises_today']} (total {s['total_promises']})")
    L.append(f"- Alerts today: {s['alerts_today']} (total {s['total_alerts']})")
    if s["alert_categories"]:
        L.append("- Alerts by category:")
        for cat, n in sorted(s["alert_categories"].items(), key=lambda kv: -kv[1]):
            L.append(f"  - {cat}: {n}")
    if s["alert_severities"]:
        L.append("- Alerts by severity:")
        for sev, n in sorted(s["alert_severities"].items(), key=lambda kv: -kv[1]):
            L.append(f"  - {sev}: {n}")
    if s["alert_examples"]:
        L.append("- Examples:")
        for ex in s["alert_examples"]:
            L.append(f"  - [{ex['severity']}/{ex['category']}] {ex['text']}")
    if s["behavior_notes"]:
        L.append(f"- Behavior notes updated: {', '.join(s['behavior_notes'])}")
    if s["positive_notes"]:
        L.append(f"- Positive notes updated: {', '.join(s['positive_notes'])}")
    if s["alerts_today"]:
        top_cat = max(s["alert_categories"].items(), key=lambda kv: kv[1])[0] if s["alert_categories"] else "unknown"
        L.append(_advice("ACTION", f"Top alert category is '{top_cat}'. Review the examples above; if it is 'promise_overdue', follow up on the overdue promises and close or re-schedule them."))
    else:
        L.append(_advice("INFO", "No alerts today — speech/error behavior is clean."))
    L.append("")

    # ---- 3. AGENTS.md conformance ----
    L.append("## 3. AGENTS.md conformance")
    c = fams["conformance"]
    if c.get("guard_blocks_ok"):
        L.append(f"- Guard blocks (inbound injections stopped): {c['guard_blocks_ok']}")
        L.append(_advice("INFO", "The guardrail blocked inbound injection attempts — this is the guard working as intended, not a failure."))
    if c["checks"]:
        for ch in c["checks"]:
            L.append(f"- {ch['rule']}: flagged in {ch['flag_lines']} lines")
            for ex in ch.get("examples", []):
                L.append(f"  - `{ex}`")
        L.append(_advice("ACTION", "Review the flagged lines above. 'no internal paths' and 'guardrail blocks' indicate potential leaks or blocked messages — fix the root cause (see behavior-notes.md) and re-run."))
    else:
        L.append("- No conformance signals recorded (baseline).")
        L.append(_advice("INFO", "No conformance issues detected today."))
    L.append("")

    # ---- 4. AI costs per action ----
    L.append("## 4. AI costs per action")
    L.append(f"- Model calls today: {co['events']} ({len(co.get('runs', []))} runs)")
    L.append(f"- Total cost (provider-billed): ${co['total_cost']:.4f}")
    if co["by_model"]:
        L.append("- By model:")
        for m, v in sorted(co["by_model"].items(), key=lambda kv: -kv[1]["cost"]):
            L.append(f"  - {m}: {v['calls']} calls, ${v['cost']:.4f}")
    if co["by_agent"]:
        L.append("- By agent (anonymized):")
        for a, v in sorted(co["by_agent"].items(), key=lambda kv: -kv[1]["cost"]):
            L.append(f"  - {a}: {v['calls']} calls, ${v['cost']:.4f}")
    if co["total_cost"] > 1.0:
        L.append(_advice("ACTION", f"Daily cost ${co['total_cost']:.2f} exceeds the $1.00 threshold. Review which model/agent drives cost and consider routing or batching."))
    else:
        L.append(_advice("INFO", f"Daily cost ${co['total_cost']:.2f} is within the $1.00 budget."))
    L.append("")

    # ---- 5. Gateway & bootstrap health ----
    L.append("## 5. Gateway & bootstrap health")
    L.append(f"- Gateway failures/restarts: {h['gateway_failures']}")
    L.append(f"- MD condenses: {h['md_condensed']} | watchdog actions: {h['watchdog']}")
    for r in h["recent"][:6]:
        L.append(f"  - {r}")
    if h["gateway_failures"] or h["watchdog"]:
        L.append(_advice("ACTION", "Gateway failures or watchdog actions were recorded. Check the gateway logs and restart if needed."))
    else:
        L.append(_advice("INFO", "Gateway and bootstrap are healthy (0 failures/restarts)."))
    L.append("")

    # ---- 6. Latency & flow ----
    L.append("## 6. Latency & flow")
    la = fams["latency"]
    L.append(f"- Runs today: {la['runs_today']} | flow events: {la['total_flow']}")
    L.append(f"- Total duration: {la['total_duration_ms']/1000:.1f}s | avg {la['avg_duration_ms']/1000:.1f}s per run")
    if la.get("p50_ms"):
        L.append(f"- Distribution: p50 {la['p50_ms']/1000:.1f}s | p95 {la['p95_ms']/1000:.1f}s | max {la['max_ms']/1000:.1f}s")
    if la.get("slow_runs"):
        L.append("- Slowest runs (top 5):")
        for dur, run in la["slow_runs"]:
            L.append(f"  - {dur/1000:.1f}s (run {run})")
    if la.get("p95_ms", 0) and la["p95_ms"] > 30000:
        L.append(_advice("ACTION", f"p95 latency is {la['p95_ms']/1000:.1f}s — investigate the slowest runs above and look for blocking calls."))
    else:
        L.append(_advice("INFO", "Latency is within expected bounds."))
    L.append("")

    # ---- 7. Quality trends ----
    L.append("## 7. Quality trends (2 weeks)")
    t = fams["trends"]
    L.append(f"- Metric points recorded: {t['points']} (last {t['days']} days)")
    L.append(f"- Corrections written: {t['corrections']} | rules marked applied: {t['rules_applied']}")
    if t["ai_qs"]:
        L.append(f"- AI-QS: last {t['ai_qs'][-1]} (min {min(t['ai_qs'])}, max {max(t['ai_qs'])})")
    if t["promises_open"]:
        L.append(f"- Open promises: last {t['promises_open'][-1]} | overdue: last {t['promises_overdue'][-1]}")
    if t["rules_applied_dates"]:
        L.append(f"- Rules applied on: {', '.join(sorted(set(t['rules_applied_dates'])))}")
    if t["points"] == 0:
        L.append("- No trend data yet (whatsapp_quality_auditor writes metrics.jsonl each batch).")
        L.append(_advice("ACTION", "No quality metrics recorded yet. Verify whatsapp_quality_auditor is running and writing system/quality/metrics.jsonl."))
    else:
        L.append(_advice("INFO", "Quality metrics are being recorded. Watch for corrections trending down over time."))
    # ---- 8. Hallucination & integrity (structural) ----
    L.append("## 8. Hallucination & integrity (structural)")
    hc = fams["hallucination"]
    L.append(f"- Action promises/claims today: {hc['action_promises']} (reminders: {hc['reminder_promises']})")
    L.append(f"- Claims without a tool call in the same turn: {len(hc['claims_without_action'])}")
    for cl in hc["claims_without_action"][:8]:
        L.append(f"  - [{cl['category']}] (seq {cl['message_seq']}) {cl['text']}")
    if hc["calendar_ok"]:
        L.append(f"- Calendar events in window: {hc['calendar_events']}")
        if hc["reminder_promises"] and hc["calendar_events"] == 0:
            L.append(_advice("ACTION", f"{hc['reminder_promises']} reminder promise(s) but no calendar event found — verify the reminders were actually created."))
    else:
        L.append("- Calendar API unavailable — reminder cross-check skipped.")
    if hc["leak_alerts"]:
        L.append("- Integrity leaks detected:")
        for cat, n in sorted(hc["leak_categories"].items(), key=lambda kv: -kv[1]):
            L.append(f"  - {cat}: {n}")
        for a in hc["leak_alerts"][:5]:
            L.append(f"  - [{a['severity']}/{a['category']}] (seq {a['message_seq']}) {a['text']}")
        L.append(_advice("ACTION", "Review the leaks above. The a priori lever (AGENTS.md generic principles) should prevent most; persistent leaks need a behavior note (written by the quality sub-agent)."))
    else:
        L.append("- No integrity leaks detected in the window.")
    if not hc["claims_without_action"] and not hc["leak_alerts"]:
        L.append(_advice("INFO", "No structural hallucination or leak signal today."))
    L.append("")

    # ---- 9. Prompt prefix & automations cost ----
    L.append("## 9. Prompt prefix & automations cost")
    pc = fams.get("prefix_cost", {})
    pf = pc.get("prefix")
    if pf:
        L.append(f"- Static prefix (last measured {pf.get('date', '?')[:10]}): ~{pf.get('prefix_total_est', '?')} tokens")
        L.append(f"- Cost per cold turn: ${pf.get('cost_cold_turn', 0):.6f} | warm turn: ${pf.get('cost_warm_turn', 0):.6f}")
        if pc["alerts"]:
            for a in pc["alerts"]:
                L.append(f"  - ALERT: {a}")
            L.append(_advice("ACTION", "Prompt prefix alert(s) above — trim the flagged bootstrap file(s) or investigate unexpected growth."))
        else:
            L.append(_advice("INFO", "Prompt prefix within limits and stable."))
    else:
        L.append("- No prefix baseline yet (prefix-monitor.timer runs Mondays at 07:00).")
        L.append(_advice("INFO", "Prefix baseline will appear after the first Monday run."))
    orr = pc.get("openrouter")
    if orr:
        L.append(f"- OpenRouter spend (Jarvis key): day ${orr['daily']:.4f} | week ${orr['weekly']:.4f} | month ${orr['monthly']:.4f}")
        bud = orr.get("budget")
        if bud:
            pct = bud["spend"] / bud["limit"] * 100
            L.append(f"- Key budget: ${bud['spend']:.2f} of ${bud['limit']:.2f} weekly ({pct:.0f}%), ${bud['remaining']:.2f} remaining, resets {bud['resets_at']}")
            if pct >= 80:
                L.append(_advice("ACTION", f"OpenRouter key budget at {pct:.0f}% of the weekly limit — raise the limit on the OpenRouter dashboard or cut spend before it runs dry (billing errors on all crons)."))
            else:
                L.append(_advice("INFO", "OpenRouter key budget headroom OK."))
        else:
            L.append(_advice("INFO", "OpenRouter spend tracked. Investigate spikes above the daily budget."))
    else:
        L.append(f"- OpenRouter spend unavailable: {pc.get('openrouter_error', 'unknown error')}")
        L.append(_advice("ACTION", "OpenRouter API call failed — verify the Jarvis key in openclaw.json."))
    L.append("")

    # ---- 10. System check (30-min quick + 06:15 full) ----
    L.append("## 10. System check (quick + full)")
    sc = fams.get("syscheck", {})
    L.append(f"- Runs in window: {sc['total']} | OK: {sc['oks']} | FAIL: {sc['fails']}")
    if sc["problems"]:
        L.append("- Distinct problems (count in window):")
        for prob, n in sorted(sc["problems"].items(), key=lambda kv: -kv[1])[:10]:
            L.append(f"  - {prob} ({n}x)")
        L.append(_advice("ACTION", "System check failures above — fix the root causes; the 30-min quick check alerts in real time, this section gives the consolidated view."))
    elif sc["total"] > 0:
        L.append(_advice("INFO", "All system checks passed in the window."))
    else:
        L.append(_advice("ACTION", "No system-check log entries found — verify system-check.timer is running."))
    if sc.get("recent"):
        L.append("- Most recent failures:")
        for r in sc["recent"]:
            L.append(f"  - {r}")
    L.append("")

    # ---- 11. Post-upgrade check ----
    pu = fams.get("post_upgrade", {})
    L.append("## 11. Post-upgrade check")
    if pu.get("runs", 0) == 0:
        L.append("- No post-upgrade check ran in the window (runs only after an OpenClaw upgrade or boot).")
        L.append(_advice("INFO", "No post-upgrade activity — nothing to report."))
    else:
        L.append(f"- Runs in window: {pu['runs']} | PASS: {pu['passes']} | FAIL: {pu['fails']}")
        for r in pu.get("recent", []):
            L.append(f"  - {r}")
        if pu["fails"] > 0:
            L.append(_advice("ACTION", "Post-upgrade check failed — inspect logs/post-upgrade-check.log for the failing step."))
        else:
            L.append(_advice("INFO", "All post-upgrade checks passed."))
    # ---- 12. OpenClaw version surveillance ----
    oc = fams.get("openclaw_update", {})
    L.append("## 12. OpenClaw version surveillance")
    if oc.get("error"):
        L.append(f"- Version check error: {oc['error']}")
        L.append(_advice("ACTION", "OpenClaw version check failed — verify network access and the installed package path."))
    else:
        L.append(f"- Installed: {oc.get('installed')} | Latest stable: {oc.get('latest')} | Behind: {'YES' if oc.get('behind') else 'no'}")
        if oc.get("behind"):
            L.append(_advice("ACTION", "A newer OpenClaw is available — plan the upgrade (SYSTEM.md 'OpenClaw upgrade procedure'), review the release notes below for breaking changes before applying."))
        else:
            L.append(_advice("INFO", "OpenClaw is up to date."))
    rel = oc.get("release_notes")
    if rel:
        L.append(f"- Release notes: {rel.get('tag')} — {rel.get('url')}")
        body = (rel.get("body") or "").strip()
        if body:
            # Keep the notes compact: first 60 lines, strip blank lines.
            lines = [ln for ln in body.splitlines() if ln.strip()][:60]
            L.append("<details><summary>Release notes excerpt</summary>\n")
            L.extend(lines)
            L.append("\n</details>")
    L.append("")

    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="report date YYYY-MM-DD (default yesterday)")
    ap.add_argument("--db", default=str(ROOT_AGENT_DB))
    ap.add_argument("--out", default=str(OUT_DIR))
    args = ap.parse_args()

    if args.date:
        day = datetime.strptime(args.date, "%Y-%m-%d")
    else:
        day = datetime.now() - timedelta(days=1)
    since = day  # start of that day
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    audit_dir = AUDIT_DIR
    audit_dir.mkdir(parents=True, exist_ok=True)

    fams = {
        "user": family_1_user(since),
        "speech": family_2_speech(since),
        "costs": family_4_costs(since, Path(args.db)),
        "health": family_5_health(since, WORKSPACE),
        "latency": family_6_latency(since, Path(args.db)),
        "conformance": family_3_conformance(since, WORKSPACE),
        "trends": family_7_trends(),
        "hallucination": family_8_hallucination(since, Path(args.db)),
        "prefix_cost": family_9_prefix_cost(day),
        "syscheck": family_10_system_check(since, WORKSPACE),
        "post_upgrade": family_11_post_upgrade(since, WORKSPACE),
        "openclaw_update": family_12_openclaw_update(),
    }
    email = report_email()
    md = render(fams, day, email)
    out_file = out_dir / f"{day.strftime('%Y-%m-%d')}.md"
    out_file.write_text(md)
    # audit summary jsonl
    audit = {k: v for k, v in fams.items()}
    audit["date"] = day.strftime("%Y-%m-%d")
    audit["recipient"] = email
    (audit_dir / f"{day.strftime('%Y-%m-%d')}.json").write_text(json.dumps(audit, indent=2, default=str))
    log(f"Report written: {out_file}")
    # Sending is handled by scripts/send_report.py (single responsibility).
    # retention
    _prune(out_dir, RETENTION_DAYS)
    _prune(audit_dir, RETENTION_DAYS)


def _prune(d: Path, days: int):
    if not d.exists():
        return
    cutoff = datetime.now() - timedelta(days=days)
    for f in d.iterdir():
        try:
            if datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                f.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    main()
