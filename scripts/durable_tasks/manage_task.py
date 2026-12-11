# -*- coding: utf-8 -*-
"""Durable tasks with user approval and receipt (Jarvis point B1).

Every durable/proposed action (send email, create event, etc.) is recorded in
system/durable_tasks/tasks.jsonl with a lifecycle:
  proposed -> approved -> done  (or rejected at any of proposed/approved)

Jarvis proposes an action, waits for the user's "oui" on WhatsApp, then:
  - approves the task (after user says yes),
  - delegates execution to the existing specialist sub-agent,
  - after ACTUAL tool success, marks it done with a receipt line.

This is deterministic, stdlib-only, 0 LLM tokens, no network.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
TASKS_DIR = WORKSPACE / "system" / "durable_tasks"
TASKS = TASKS_DIR / "tasks.jsonl"
VALID_TYPES = {"email", "calendar_event", "payment", "purchase", "reservation", "document", "other"}
VALID_STATUS = {"proposed", "approved", "executing", "done", "rejected"}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_tasks():
    if not TASKS.exists():
        return []
    rows = []
    for line in TASKS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def write_tasks(rows):
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    TASKS.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def next_task_id(rows):
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"TASK-{today}-"
    n = 0
    for r in rows:
        rid = r.get("id", "")
        if rid.startswith(prefix):
            try:
                n = max(n, int(rid.rsplit("-", 1)[1]))
            except ValueError:
                pass
    return f"{prefix}{n + 1}"


def task_line(r):
    status = r.get("status", "?")
    receipt = r.get("receipt")
    line = f"{r.get('id','?')} [{status}] {r.get('action','')}"
    if receipt:
        line += f" | received: {receipt}"
    return line


def command_propose(args):
    rows = read_tasks()
    task = {
        "id": next_task_id(rows),
        "type": args.type,
        "action": args.action,
        "status": "proposed",
        "created_at": now_iso(),
        "receipt": None,
    }
    if args.notes:
        task["notes"] = args.notes
    rows.append(task)
    write_tasks(rows)
    print(json.dumps(task, ensure_ascii=False))
    return 0


def command_list(args):
    rows = read_tasks()
    if args.status:
        allowed = args.status.split(",") if "," in args.status else [args.status]
        rows = [r for r in rows if r.get("status") in allowed]
    elif args.pending:
        rows = [r for r in rows if r.get("status") in ("proposed", "approved", "executing")]
    if not rows:
        print("No durable tasks.")
        return 0
    print("\n".join(task_line(r) for r in rows))
    return 0


def find_task(rows, tid):
    for r in rows:
        if r.get("id") == tid:
            return r
    return None


def command_status(args):
    rows = read_tasks()
    task = find_task(rows, args.id)
    if task is None:
        print(f"error: no durable task with id {args.id}", file=sys.stderr)
        return 2
    prev = task.get("status")
    if prev == args.status:
        print(f"info: {args.id} already {args.status}; no change", file=sys.stderr)
        return 0
    allowed_transitions = {
        "proposed": {"approved", "rejected"},
        "approved": {"executing", "done", "rejected"},
        "executing": {"done", "rejected"},
        "done": set(),
        "rejected": set(),
    }
    if args.status not in allowed_transitions.get(prev, set()):
        print(f"error: cannot move {prev} -> {args.status}", file=sys.stderr)
        return 2
    task["status"] = args.status
    task[f"{args.status}_at"] = now_iso()
    if args.status == "done":
        if not args.receipt:
            # Receipt must be provided only after actual success (G1 rule: no invented outcome).
            print("error: done requires a receipt describing what was actually executed successfully", file=sys.stderr)
            return 2
        task["receipt"] = args.receipt
    write_tasks(rows)
    print(json.dumps(task, ensure_ascii=False))
    return 0


def command_reinject():
    """Return a compact context block for the root agent turn.

    Includes:
      - proposed tasks Jarvis must ask the user about (ONE minimal question),
      - approved/executing tasks Jarvis must actually execute/complete and then
        mark done with a receipt after real success.
    """
    rows = read_tasks()
    propose = [r for r in rows if r.get("status") == "proposed"]
    act = [r for r in rows if r.get("status") in ("approved", "executing")]
    if not propose and not act:
        return None
    lines = ["[DURABLE TASKS]"]
    if propose:
        lines.append("Pending user decisions:")
        for r in propose:
            lines.append(f"- {r.get('id')} — {r.get('action')}")
    if act:
        lines.append("Approved tasks to execute/complete:")
        for r in act:
            lines.append(f"- {r.get('id')} [{'approved' if r.get('status')=='approved' else 'executing'}] — {r.get('action')}")
    lines.append(
        "[/DURABLE TASKS] [IMPERATIVE] Before replying, ask the user ONE minimal "
        "question about each pending action and wait for their answer. On approval, "
        "record it with durable_task cmd=status id=<id> status=approved, delegate to "
        "the matching specialist sub-agent, and only after REAL tool success call "
        "durable_task cmd=status id=<id> status=done receipt=\"<short French confirmation>\". "
        "Never mark done without actual execution. Never invent a receipt."
    )
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Manage Jarvis durable tasks with approval and receipts.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_propose = sub.add_parser("propose", help="Propose a durable action.")
    p_propose.add_argument("type", choices=sorted(VALID_TYPES))
    p_propose.add_argument("action", help="Short user-facing action, e.g. 'send email to X confirming Y'.")
    p_propose.add_argument("--notes", default=None, help="Optional internal notes (not user-facing).")

    p_list = sub.add_parser("list", help="List durable tasks.")
    p_list.add_argument("--status", default=None, help="Filter by status or comma-separated statuses.")
    p_list.add_argument("--pending", action="store_true", help="Only proposed/approved/executing.")

    p_status = sub.add_parser("status", help="Transition a durable task.")
    p_status.add_argument("id")
    p_status.add_argument("status", choices=sorted(VALID_STATUS))
    p_status.add_argument("--receipt", default=None, help="Required when marking done (after real success).")

    sub.add_parser("reinject", help="Print the context block for root-agent turn.")

    args = ap.parse_args()
    if args.cmd == "propose":
        return command_propose(args)
    if args.cmd == "list":
        return command_list(args)
    if args.cmd == "status":
        return command_status(args)
    if args.cmd == "reinject":
        block = command_reinject()
        if block:
            print(block)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
