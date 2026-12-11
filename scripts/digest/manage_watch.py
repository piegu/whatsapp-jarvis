# -*- coding: utf-8 -*-
"""Manage Jarvis web watches (point B2): proposal->finalization->delivery.

The whole workflow stays 0 LLM tokens: this script keeps a registry of
watches in system/digest/watches.json and can regenerate the simple
web_watch.json file consumed by scripts/digest/web_watch.py.

Lifecycle:
  proposed -> active (after user says a definitive "yes") -> cancelled
  (or still active with edited label/query/schedule/channels).

Commands:
  list                 List watches (--status proposed|active|cancelled|all)
  propose              Create a proposed watch
  edit                 Edit label/query/language/category of a watch
  set-schedule         Set frequency/time of a watch (daily|weekly|monthly)
  set-channel          Set delivery channel(s): whatsapp|email|both
  finalize             Accept a proposed watch: set status=active
  cancel               Cancel a watch (soft delete)
  sync-webwatch        Regenerate web_watch.json from active watches
  sync-cron            Print the exact OpenClaw automation command for a watch
  reinject             Print the compact context block for the root agent

Examples:
  python3 manage_watch.py propose --label "Flight price watch" --query "flight prices" --freq daily --time 06:30
  python3 manage_watch.py set-channel W-20261016-1 both
  python3 manage_watch.py finalize W-20261016-1
  python3 manage_watch.py sync-webwatch
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
DIGEST_DIR = WORKSPACE / "system" / "digest"
WATCHES = DIGEST_DIR / "watches.json"
WEBWATCH_CFG = DIGEST_DIR / "web_watch.json"
REPORTS_DIR = DIGEST_DIR / "reports"
TZ_NAME = "UTC"
VALID_STATUS = {"proposed", "active", "cancelled"}
VALID_FREQ = {"daily", "weekly", "monthly"}
VALID_CHANNELS = {"whatsapp", "email"}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_watches():
    if not WATCHES.exists():
        return {"watches": []}
    try:
        data = json.loads(WATCHES.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("watches"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"watches": []}


def save_watches(data):
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    if WATCHES.exists():
        bak = WATCHES.with_name(WATCHES.name + ".bak")
        shutil.copy2(WATCHES, bak)
    tmp = WATCHES.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(WATCHES)


def append_history(w, action, by="jarvis", note=None):
    w.setdefault("history", []).append({
        "date": now_iso(),
        "action": action,
        "by": by,
        "note": note,
    })


def next_id(watches):
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"W-{today}-"
    n = 0
    for w in watches:
        wid = w.get("id", "")
        if wid.startswith(prefix):
            try:
                n = max(n, int(wid.rsplit("-", 1)[1]))
            except ValueError:
                pass
    return f"{prefix}{n + 1}"


def find_watch(watches, wid):
    for w in watches:
        if w.get("id") == wid:
            return w
    return None


def watch_line(w, include_id=True):
    status = w.get("status", "?")
    sched = w.get("schedule", {})
    freq = sched.get("freq", "-")
    stime = sched.get("time", "-")
    chans = ",".join(w.get("channels", [])) or "-"
    hist = w.get("history") or []
    hist_summary = ""
    if hist:
        last = hist[-1]
        hist_summary = f" | last: {last.get('action','?')} {last.get('date','')[:10]}"
    if include_id:
        return f"{w.get('id','?')} [{status}] {w.get('label','')} | {w.get('query','')} | {freq} {stime} | {chans}{hist_summary}"
    return f"{w.get('label','')} [{status}] | {freq} {stime} | {chans}{hist_summary}"




def _shquote(v):
    """Minimal POSIX shell quoting for a single CLI arg value."""
    sv = str(v)
    if sv and re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", sv):
        return sv
    return "'" + sv.replace("'", "'\\''") + "'"


def _resolve_user_default_language():
    """Resolve the user's default language (0 tokens, deterministic)."""
    try:
        sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
        from resolve_user_language import resolve as _resolve
        out = _resolve()
        return out.get("user_default_language") or out.get("reply_language") or "en"
    except Exception:
        return "en"


def _registry_veille_model():
    """Return the dedicated web-watch LLM alias from config/models_registry.json.

    Falls back to text_default if text_veille is missing, then to the current
    default OpenRouter model id. This keeps the generated web_watch.json in
    sync with the actual veille LLM.
    """
    default = "openrouter/anthropic/claude-haiku-5.5"
    try:
        reg = json.loads((WORKSPACE / "config" / "models_registry.json").read_text(encoding="utf-8"))
        model = (reg.get("text_veille") or "").strip()
        if model:
            return model
        model = (reg.get("text_default") or "").strip()
        return model or default
    except Exception:
        return default


def _max_items_for_sections(w):
    """Return the display count X for a watch (per-section max_items, else top-level, else 4)."""
    secs = w.get("sections") or []
    for section in secs:
        try:
            val = int(section.get("max_items") or 0)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    try:
        val = int(w.get("max_items") or 0)
        if val > 0:
            return val
    except (TypeError, ValueError):
        pass
    return 4


def normalize_channels(raw):
    if not raw:
        return ["whatsapp"]
    if raw == "both":
        return ["whatsapp", "email"]
    if isinstance(raw, str):
        parts = [p.strip().lower() for p in raw.split(",") if p.strip().lower() in VALID_CHANNELS]
    else:
        parts = [p for p in raw if p in VALID_CHANNELS]
    return parts or ["whatsapp"]


def default_schedule(freq, stime):
    if not freq:
        freq = "daily"
    if freq not in VALID_FREQ:
        raise ValueError(f"invalid frequency: {freq}")
    if not stime:
        stime = "06:30"
    return {"freq": freq, "time": stime}


def command_propose(args):
    data = load_watches()
    watch = {
        "id": next_id(data["watches"]),
        "label": args.label,
        "query": args.query,
        "language": args.language or _resolve_user_default_language(),
        "category": args.category or "news",
        "status": "proposed",
        "schedule": default_schedule(args.freq, args.time),
        "channels": normalize_channels(args.channel),
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    if args.notes:
        watch["notes"] = args.notes
    watch["active"] = False
    watch["history"] = [{"date": now_iso(), "action": "created", "by": "jarvis", "note": None}]
    data["watches"].append(watch)
    save_watches(data)
    print(json.dumps(watch, ensure_ascii=False, indent=1))
    return 0


def command_list(args):
    data = load_watches()
    watches = data["watches"]
    if args.status and args.status != "all":
        watches = [w for w in watches if w.get("status") == args.status]
    if not watches:
        print("No watches.")
        return 0
    print("\n".join(watch_line(w) for w in watches))
    return 0


def _get(args):
    data = load_watches()
    w = find_watch(data["watches"], args.id)
    if w is None:
        print(f"error: no watch with id {args.id}", file=sys.stderr)
        sys.exit(2)
    return data, w


def command_edit(args):
    data, w = _get(args)
    changed = False
    if args.label is not None and args.label != w.get("label"):
        w["label"] = args.label
        changed = True
    if args.query is not None and args.query != w.get("query"):
        w["query"] = args.query
        changed = True
    if args.language is not None:
        w["language"] = args.language
        changed = True
    if args.category is not None:
        w["category"] = args.category
        changed = True
    if getattr(args, "add_vault_handle", None):
        handles = list(w.get("vault_handles") or [])
        if args.add_vault_handle not in handles:
            handles.append(args.add_vault_handle)
            w["vault_handles"] = handles
            changed = True
    if getattr(args, "remove_vault_handle", None):
        handles = [h for h in (w.get("vault_handles") or []) if h != args.remove_vault_handle]
        if handles != (w.get("vault_handles") or []):
            w["vault_handles"] = handles
            changed = True
    if changed:
        w["updated_at"] = now_iso()
        append_history(w, "edited", by="jarvis")
        save_watches(data)
    print(json.dumps(w, ensure_ascii=False, indent=1))
    return 0


def command_set_schedule(args):
    data, w = _get(args)
    w["schedule"] = default_schedule(args.freq, args.time)
    w["updated_at"] = now_iso()
    append_history(w, "edited", by="jarvis", note="schedule change")
    save_watches(data)
    print(json.dumps(w, ensure_ascii=False, indent=1))
    return 0


def command_set_channel(args):
    data, w = _get(args)
    w["channels"] = normalize_channels(args.channel)
    w["updated_at"] = now_iso()
    append_history(w, "edited", by="jarvis", note="channel change")
    save_watches(data)
    print(json.dumps(w, ensure_ascii=False, indent=1))
    # By default, an active watch is re-applied immediately so delivery changes
    # take effect on the real cron. The --no-apply-cron flag lets callers queue
    # the apply separately (used by the plugin to avoid a nested OpenClaw CLI
    # call inside a gateway tool execution, which can deadlock).
    if w.get("status") == "active" and not getattr(args, "no_apply_cron", False):
        from types import SimpleNamespace
        return command_apply_cron(SimpleNamespace(id=w.get("id")))
    return 0


def command_finalize(args):
    data, w = _get(args)
    if w.get("status") == "proposed":
        w["status"] = "active"
        w["active"] = True
        w["updated_at"] = now_iso()
        append_history(w, "activated", by="jarvis")
        save_watches(data)
    print(json.dumps(w, ensure_ascii=False, indent=1))
    return 0


def command_cancel(args):
    data, w = _get(args)
    if w.get("status") != "cancelled":
        w["status"] = "cancelled"
        w["active"] = False
        w["updated_at"] = now_iso()
        append_history(w, "cancelled", by="jarvis")
        save_watches(data)
    print(json.dumps(w, ensure_ascii=False, indent=1))
    return 0


def command_set_state(args):
    data, w = _get(args)
    new_state = args.state
    if new_state == w.get("status"):
        print(json.dumps(w, ensure_ascii=False, indent=1))
        return 0
    w["status"] = new_state
    w["active"] = new_state == "active"
    w["updated_at"] = now_iso()
    append_history(w, {"active": "reactivated", "suspended": "suspended", "cancelled": "cancelled"}[new_state],
                   by=args.by, note=args.note)
    save_watches(data)
    # Keep the real cron in sync: suspended/cancelled watches must not run,
    # reactivated watches must run again.
    if new_state == "active" and not getattr(args, "no_apply_cron", False):
        from types import SimpleNamespace
        return command_apply_cron(SimpleNamespace(id=w.get("id")))
    if new_state != "active" and not getattr(args, "no_apply_cron", False):
        # Re-apply cron from remaining active watches so the suspended one is removed.
        from types import SimpleNamespace
        return command_apply_cron(SimpleNamespace(id=None))
    print(json.dumps(w, ensure_ascii=False, indent=1))
    return 0


import shutil
import subprocess

NODE24 = os.environ.get("JARVIS_NODE24", shutil.which("node") or "node")
OPENCLAW_DIST = os.environ.get("OPENCLAW_DIST", "")
def _user_tel() -> str:
    """Owner WhatsApp number from instance.json (user_tel) — never hardcode."""
    import json as _json
    return str(_json.loads((WORKSPACE / "instance.json").read_text())["user_tel"]).strip()

WHATSAPP_TO = _user_tel()


def _openclaw(args, timeout=90, retries=2):
    """Run the host OpenClaw CLI (always with node24, never /usr/bin/node 22).

    The gateway can be briefly unreachable right after a restart (or while a
    heavy job is starting); retry once before surfacing an error so the
    automation list/edit path does not silently take the 'create' branch.
    """
    argv = [NODE24, OPENCLAW_DIST] + list(args)
    last = None
    for attempt in range(retries + 1):
        try:
            cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=str(WORKSPACE))
        except subprocess.TimeoutExpired as e:
            last = RuntimeError((getattr(e, "stderr", b"") or b"").decode(errors="replace").strip()[:1000] or f"openclaw timeout after {timeout}s")
            if attempt < retries:
                import time as _time
                _time.sleep(2)
                continue
            raise last
        if cp.returncode != 0:
            last = RuntimeError((cp.stderr or cp.stdout or "").strip()[:1000])
            if attempt < retries:
                import time as _time
                _time.sleep(2)
                continue
            raise last
        return cp.stdout
    raise last


def _automation_for_watch(watches, w):
    name = (w.get("id", "watch").lower() or "watch").replace(":", "-").replace("_", "-")
    expr_point = w.get("schedule", {}).get("time", "06:30")
    try:
        hh, mm = expr_point.split(":")
    except ValueError:
        hh, mm = "6", "30"
    freq = w.get("schedule", {}).get("freq", "daily")
    if freq == "daily":
        expr = f"{int(mm)} {int(hh)} * * *"
    elif freq == "weekly":
        expr = f"{int(mm)} {int(hh)} * * 6"  # Saturday by default (can be edited)
    else:
        expr = f"{int(mm)} {int(hh)} 1 * *"  # monthly, day 1
    channel_flag = ""
    chans = w.get("channels", [])
    if "email" in chans:
        channel_flag = " --email"
    label_opt = f" --watch-label {_shquote(w.get('label','Watch monitoring'))}"
    limit = _max_items_for_sections(w)
    freq = (w.get("schedule", {}) or {}).get("freq", "daily")
    window_hours = {"daily": 36, "weekly": 192, "monthly": 768}.get(freq, 36)
    window_opt = f" --window-hours {window_hours}"
    shell_cmd = (
        f"{WORKSPACE}/.venv/bin/python3 {WORKSPACE}/scripts/digest/web_watch.py --limit {limit}" + channel_flag + label_opt + window_opt
    )
    delivery_to = WHATSAPP_TO
    delivery_announce = "whatsapp" in chans
    if not delivery_announce:
        delivery_to = None
    return {
        "name": name,
        "display_name": w.get("label", "Watch monitoring"),
        "expr": expr,
        "tz": TZ_NAME,
        "shell_cmd": shell_cmd,
        "delivery_to": delivery_to,
        "delivery_announce": delivery_announce,
        "channels": chans,
    }


def command_apply_cron(args):
    """Create or update the OpenClaw automation for active watches (real, not print-only)."""
    data = load_watches()
    watches = data["watches"]
    if args.id:
        w = find_watch(watches, args.id)
        if w is None:
            print(f"error: no watch with id {args.id}", file=sys.stderr)
            return 2
        watches = [w]
    active = [w for w in watches if w.get("status") == "active"]
    if not active:
        print("No active watch to apply.", file=sys.stderr)
        return 1

    # Load existing automations once.
    existing = {}
    try:
        out = _openclaw(["automations", "list", "--json", "--all"])
        for job in out and json.loads(out).get("jobs", []) or []:
            existing[job.get("name")] = job
    except Exception as e:  # noqa: BLE001
        existing = {}

    for w in active:
        a = _automation_for_watch(watches, w)
        if "email" in a["channels"]:
            # Ensure user_email is configured for veille delivery.
            inst = load_json_instance()
            if not inst.get("user_email"):
                print(f"warning: no user_email in instance.json; {a['display_name']} e-mail delivery may fail", file=sys.stderr)
        common = [
            "--agent", "whatsapp",
            "--cron", a["expr"],
            "--tz", a["tz"],
            "--session", "isolated",
            "--timeout", "120000",
        ]
        if a["delivery_announce"]:
            common += ["--announce", "--channel", "whatsapp", "--to", a["delivery_to"]]
        else:
            common += ["--no-deliver"]
        if a["name"] in existing:
            job_id = existing[a["name"]]["id"]
            cmd = ["automations", "edit", job_id, "--command-argv", json.dumps(["sh", "-lc", a["shell_cmd"]])] + common + ["--enable"]
            out = _openclaw(cmd)
            print(f"updated {job_id} ({a['name']}) -> {a['display_name']}")
        else:
            # NOTE: openclaw automations add does NOT accept --enable; jobs are enabled by default.
            cmd = ["automations", "add", "--name", a["name"], "--display-name", a["display_name"], "--command-argv", json.dumps(["sh", "-lc", a["shell_cmd"]])] + common
            out = _openclaw(cmd)
            print(f"created {a['name']} -> {a['display_name']}")
    return 0


def load_json_instance():
    try:
        import json as _json
        return _json.loads((WORKSPACE / "instance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _watch_sections(w):
    """Return structured sections from a watch registry entry.

    Back-compatible: if the watch has `sections`, use them. Otherwise derive
    one section from the old `query`/`language` fields. No hard-coded search
    language: when a section has no language, fall back to the user's default
    language through the 0-token resolver.
    """
    default_lang = _resolve_user_default_language()
    vault_handles = w.get("vault_handles") or []
    sections = w.get("sections") or []
    if sections:
        out = []
        for sec in sections:
            out.append({
                "label": sec.get("label") or "",
                "country": sec.get("country") or "",
                "language": sec.get("language") or default_lang,
                "category": sec.get("category") or "news",
                "queries": sec.get("queries") or [],
                "max_items": sec.get("max_items") or 3,
                "vault_handles": sec.get("vault_handles") or vault_handles,
            })
        return out
    q = w.get("query", "")
    if not q:
        return []
    return [{
        "label": w.get("label", q),
        "country": "",
        "language": w.get("language") or default_lang,
        "category": w.get("category", "news") or "news",
        "queries": [q],
        "max_items": w.get("max_items") or 4,
        "vault_handles": vault_handles,
    }]


def command_sync_webwatch(_args):
    """Regenerate web_watch.json from active watches (back-compat pump config)."""
    data = load_watches()
    active = [w for w in data["watches"] if w.get("status") == "active"]
    sections = []
    for w in active:
        sections.extend(_watch_sections(w))
    payload = {
        "sections": sections,
        "generated_by": "manage_watch.py",
        "generated_at": now_iso(),
        "synthesis": {"enabled": True, "model": _registry_veille_model()},
    }
    if not sections:
        # Keep the previous default config if no active watches yet so the pump
        # never crashes on an empty file.
        prev = {}
        try:
            prev = json.loads(WEBWATCH_CFG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        payload["sections"] = prev.get("sections", [])
    WEBWATCH_CFG.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"[manage_watch] wrote {WEBWATCH_CFG} with {len(payload['sections'])} section(s)")
    return 0


def command_sync_cron(args):
    """Print the exact OpenClaw automation command(s) for a watch.

    We keep cron creation as an explicit printed command rather than silently
    invoking the CLI, so the user/Jarvis can review it. The existing single
    OpenClaw automation is the everyday pump; for extra schedules Jarvis can
    add/update automations with these exact commands.
    """
    data = load_watches()
    watches = data["watches"]
    if args.id:
        w = find_watch(watches, args.id)
        if w is None:
            print(f"error: no watch with id {args.id}", file=sys.stderr)
            return 2
        watches = [w]
    py = f"{WORKSPACE}/.venv/bin/python3"
    for w in watches:
        if w.get("status") != "active":
            continue
        name = w.get("id", "watch").lower()
        expr_point = w.get("schedule", {}).get("time", "06:30")
        # Convert HH:MM to cron minute/hour; daily by default.
        try:
            hh, mm = expr_point.split(":")
        except ValueError:
            hh, mm = "6", "30"
        freq = w.get("schedule", {}).get("freq", "daily")
        if freq == "daily":
            expr = f"{int(mm)} {int(hh)} * * *"
        elif freq == "weekly":
            expr = f"{int(mm)} {int(hh)} * * 6"  # Saturday by default (can be edited)
        else:
            expr = f"{int(mm)} {int(hh)} 1 * *"  # monthly, day 1
        channel_flag = ""
        chans = w.get("channels", [])
        if "email" in chans and "whatsapp" not in chans:
            channel_flag = " --email"
        label_opt = f" --watch-label {_shquote(w.get('label','Watch monitoring'))}"
        limit = _max_items_for_sections(w)
        freq = (w.get("schedule", {}) or {}).get("freq", "daily")
        window_hours = {"daily": 36, "weekly": 192, "monthly": 768}.get(freq, 36)
        window_opt = f" --window-hours {window_hours}"
        base_cmd = f"{py} {WORKSPACE}/scripts/digest/web_watch.py --limit {limit}" + channel_flag + label_opt + window_opt
        cmd = (
            f"openclaw automations add --name={name} --display-name=\"{w.get('label','')}\" "
            f"--cron '{expr}' --tz {TZ_NAME} --agent whatsapp --command "
            f"'{base_cmd}'"
        )
        if "email" in chans and "whatsapp" in chans:
            cmd += f" --email --announce --to {_user_tel()} --channel whatsapp"
        elif "email" in chans:
            cmd += " --no-deliver  # email-only run"
        else:
            cmd += f" --announce --to {_user_tel()} --channel whatsapp"
        print(cmd)
    return 0


def command_purge_reports(_args):
    """Delete report files older than the retention window under system/digest/reports/.

    Structure: reports/<watch-slug>/YYYY-MM-DD.md and reports/<watch-slug>/YYYY-MM-DD.txt
    or any direct files. Empty per-watch folders are removed when empty.
    """
    import time as _time
    retention_days = _args.days
    cutoff = _time.time() - retention_days * 86400
    if not REPORTS_DIR.exists():
        print("No reports dir yet.")
        return 0
    removed = 0
    for path in REPORTS_DIR.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    # Remove now-empty subdirs (bottom-up).
    for d in sorted((d for d in REPORTS_DIR.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass
    print(f"purged {removed} file(s) older than {retention_days} day(s) from {REPORTS_DIR}")
    return 0


def command_reinject(_args):
    data = load_watches()
    proposed = [w for w in data["watches"] if w.get("status") == "proposed"]
    active = [w for w in data["watches"] if w.get("status") == "active"]
    suspended = [w for w in data["watches"] if w.get("status") == "suspended"]
    cancelled = [w for w in data["watches"] if w.get("status") == "cancelled"]
    if not proposed and not active and not suspended and not cancelled:
        lines = ["[WEB WATCHES]"]
        lines.append("No watches exist in the registry. If the user asks, state with certainty: there are currently zero watches registered.")
        lines.append("[/WEB WATCHES]")
        return "\n".join(lines)
    lines = ["[WEB WATCHES]"]
    lines.append("This registry is the single source of truth for all watches. When the user asks what watches exist, answer with certainty from this list: state exactly which watches are active, suspended or cancelled. Never say you cannot verify — this list IS the verification.")
    if proposed:
        lines.append("Proposed watches waiting for the user's decision:")
        for w in proposed:
            sched = w.get("schedule", {})
            chans = ",".join(w.get("channels", []))
            lines.append(f"- {w.get('label')} | {w.get('query')} | {sched.get('freq','daily')} {sched.get('time','06:30')} | {chans}")
        lines.append("For each proposal, ask ONE minimal question. Refine the label/query/schedule/channel if the user wants changes; once the user says a definitive yes, record it active and apply the cron. Never show the internal watch id.")
    if active:
        lines.append("Active watches:")
        for w in active:
            sched = w.get("schedule", {})
            chans = ",".join(w.get("channels", []))
            lines.append(f"- {w.get('label')} | {sched.get('freq','daily')} {sched.get('time','06:30')} | {chans}")
        any_email = any("email" in (w.get("channels") or []) for w in active)
        if any_email:
            inst = load_json_instance()
            uemail = inst.get("user_email")
            if uemail:
                lines.append(f"Delivery e-mail: {uemail} (only repeat it if the user asks)")
        lines.append("The user can edit or cancel anytime; use the web_watch_* tools. Never show the internal watch id.")
    if suspended:
        lines.append("Suspended watches (NOT running, but exist in history and can be reactivated):")
        for w in suspended:
            sched = w.get("schedule", {})
            chans = ",".join(w.get("channels", []))
            lines.append(f"- {w.get('label')} | {sched.get('freq','daily')} {sched.get('time','06:30')} | {chans} | suspended")
    if cancelled:
        lines.append("Cancelled watches (permanently stopped, exist in history):")
        for w in cancelled:
            lines.append(f"- {w.get('label')} | cancelled")
    lines.append("[/WEB WATCHES] [IMPERATIVE] When the user expresses a recurring need to be kept informed of something, propose a short watch (label + query + schedule), iterate with the user, ask which channels (WhatsApp, e-mail, or both), and only after the final yes record it active and apply the cron. Front-office rule: never expose internal watch ids.")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Manage Jarvis web watches (B2).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_propose = sub.add_parser("propose", help="Propose a new web watch.")
    p_propose.add_argument("--label", required=True, help="Short user-facing label, e.g. 'Flight price watch'.")
    p_propose.add_argument("--query", required=True, help="Search query for SearXNG.")
    p_propose.add_argument("--language", default=None, help="Watch search + digest language (default: resolved user default).")
    p_propose.add_argument("--category", default="news")
    p_propose.add_argument("--freq", choices=sorted(VALID_FREQ), default=None, help="daily|weekly|monthly (default daily).")
    p_propose.add_argument("--time", default=None, help="HH:MM local time (default 06:30).")
    p_propose.add_argument("--channel", default=None, help="whatsapp|email|both (default whatsapp).")
    p_propose.add_argument("--notes", default=None, help="Optional internal notes.")

    p_list = sub.add_parser("list", help="List watches.")
    p_list.add_argument("--status", choices=["proposed", "active", "cancelled", "all"], default="all")

    p_edit = sub.add_parser("edit", help="Edit a watch.")
    p_edit.add_argument("id")
    p_edit.add_argument("--label", default=None)
    p_edit.add_argument("--query", default=None)
    p_edit.add_argument("--language", default=None)
    p_edit.add_argument("--category", default=None)
    p_edit.add_argument("--add-vault-handle", default=None, dest="add_vault_handle",
                        help="Add a vault handle to the watch's vault_handles list.")
    p_edit.add_argument("--remove-vault-handle", default=None, dest="remove_vault_handle",
                        help="Remove a vault handle from the watch's vault_handles list.")

    p_sched = sub.add_parser("set-schedule", help="Set frequency/time.")
    p_sched.add_argument("id")
    p_sched.add_argument("--freq", choices=sorted(VALID_FREQ), required=True)
    p_sched.add_argument("--time", required=True, help="HH:MM local time.")

    p_chan = sub.add_parser("set-channel", help="Set delivery channels.")
    p_chan.add_argument("id")
    p_chan.add_argument("channel", choices=["whatsapp", "email", "both"])
    p_chan.add_argument("--no-apply-cron", action="store_true", help="Only update the registry; do not re-apply the OpenClaw cron.")

    p_fin = sub.add_parser("finalize", help="Activate a proposed watch.")
    p_fin.add_argument("id")

    p_cancel = sub.add_parser("cancel", help="Cancel a watch.")
    p_cancel.add_argument("id")

    p_state = sub.add_parser("set-state", help="Set watch state: active|suspended|cancelled (with history).")
    p_state.add_argument("id")
    p_state.add_argument("state", choices=["active", "suspended", "cancelled"])
    p_state.add_argument("--by", default="jarvis", help="Who requested the change (jarvis|user).")
    p_state.add_argument("--note", default=None, help="Optional note stored in history.")
    p_state.add_argument("--no-apply-cron", action="store_true", help="Only update the registry; do not re-apply the OpenClaw cron.")

    sub.add_parser("sync-webwatch", help="Regenerate web_watch.json from active watches.")

    p_cron = sub.add_parser("sync-cron", help="Print OpenClaw automation command(s).")
    p_apply = sub.add_parser("apply-cron", help="Create/update OpenClaw automation(s) from active watches.")
    p_apply.add_argument("--id", default=None, help="Specific watch id (default all active).")
    p_cron.add_argument("--id", default=None, help="Specific watch id (default all active).")

    sub.add_parser("reinject", help="Print context block.")

    p_purge = sub.add_parser("purge-reports", help="Purge old digest reports under system/digest/reports/.")
    p_purge.add_argument("--days", type=int, default=30, help="Retention in days (default 30).")

    args = ap.parse_args()
    if args.cmd == "propose":
        return command_propose(args)
    if args.cmd == "list":
        return command_list(args)
    if args.cmd == "edit":
        return command_edit(args)
    if args.cmd == "set-schedule":
        return command_set_schedule(args)
    if args.cmd == "set-channel":
        return command_set_channel(args)
    if args.cmd == "finalize":
        return command_finalize(args)
    if args.cmd == "cancel":
        return command_cancel(args)
    if args.cmd == "set-state":
        return command_set_state(args)
    if args.cmd == "sync-webwatch":
        return command_sync_webwatch(args)
    if args.cmd == "sync-cron":
        return command_sync_cron(args)
    if args.cmd == "apply-cron":
        return command_apply_cron(args)
    if args.cmd == "purge-reports":
        return command_purge_reports(args)
    if args.cmd == "reinject":
        block = command_reinject(args)
        if block:
            print(block)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
