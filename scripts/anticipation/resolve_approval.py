# -*- coding: utf-8 -*-
"""Resolve an anticipation authorization (approval) and keep the state ledger.

The anticipation report is a STATE LEDGER, not a static snapshot. Each
high-risk action Jarvis must ask the user about gets an id (AUTH-YYYYMMDD-N)
and a status: pending -> asked -> resolved. The anticipation-inject plugin
only re-injects PENDING authorizations; once resolved, the plugin stops
re-injecting, so Jarvis never re-asks a question the user already answered.

Subcommands:
  list [--pending]          List authorizations (default: all).
  resolve <id> <outcome>    Mark an authorization resolved.
                            outcome: done | user_did_it | rejected | rescheduled
  reinject                  Print the pending authorizations block for context
                            injection (used by the anticipation-inject plugin).

This is a deterministic, 0-token, mechanical operation (no LLM, no network).
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
WORKSPACE = BASE.parent.parent
ANTICIPATION = WORKSPACE / "system" / "anticipation"
APPROVALS = ANTICIPATION / "approvals.jsonl"
FEEDBACK = ANTICIPATION / "feedback.jsonl"

VALID_OUTCOMES = {"done", "user_did_it", "rejected", "rescheduled"}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_approvals():
    if not APPROVALS.exists():
        return []
    rows = []
    for line in APPROVALS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def write_approvals(rows):
    APPROVALS.parent.mkdir(parents=True, exist_ok=True)
    APPROVALS.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def append_feedback(entry):
    FEEDBACK.parent.mkdir(parents=True, exist_ok=True)
    with FEEDBACK.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def list_approvals(pending_only):
    rows = read_approvals()
    if pending_only:
        rows = [r for r in rows if r.get("status") == "pending"]
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))


def resolve(auth_id, outcome):
    if outcome not in VALID_OUTCOMES:
        print(f"error: outcome must be one of {sorted(VALID_OUTCOMES)}", file=sys.stderr)
        return 2
    rows = read_approvals()
    target = None
    for r in rows:
        if r.get("id") == auth_id:
            target = r
            break
    if target is None:
        print(f"error: no authorization with id {auth_id}", file=sys.stderr)
        return 2
    if target.get("status") == "resolved":
        print(f"info: {auth_id} already resolved; no change", file=sys.stderr)
        return 0
    target["status"] = "resolved"
    target["outcome"] = outcome
    target["resolved_at"] = now_iso()
    write_approvals(rows)
    # Feedback entry so the next anticipation run won't re-propose it and can
    # calibrate its scoring (accepted/acted/rejected per candidate).
    append_feedback({
        "id": auth_id,
        "topic": target.get("topic", ""),
        "outcome": outcome,
        "resolved_at": target["resolved_at"],
    })
    print(json.dumps(target, ensure_ascii=False))
    return 0


def reinject_block():
    """Return the pending-authorizations context block, or None if none pending."""
    rows = [r for r in read_approvals() if r.get("status") == "pending"]
    if not rows:
        return None
    lines = ["[ANTICIPATION AUTHORIZATIONS]"]
    for i, r in enumerate(rows, 1):
        lines.append(f"{i}. {r.get('id','?')} — {r.get('topic','')}")
    lines.append(
        "[/ANTICIPATION AUTHORIZATIONS] "
        "[IMPERATIVE] Before replying to the user, ask them (by name from USER.md, "
        "never hardcoded) about each pending authorization above and wait for their "
        "answer. After the user answers, call anticipation_resolve <id> <outcome> "
        "for each one so it is not re-asked."
    )
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Resolve anticipation authorizations.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List authorizations.")
    p_list.add_argument("--pending", action="store_true", help="Only pending ones.")

    p_res = sub.add_parser("resolve", help="Mark an authorization resolved.")
    p_res.add_argument("id", help="Authorization id, e.g. AUTH-20261006-1")
    p_res.add_argument("outcome", choices=sorted(VALID_OUTCOMES))

    sub.add_parser("reinject", help="Print pending authorizations block.")

    args = ap.parse_args()
    if args.cmd == "list":
        list_approvals(args.pending)
    elif args.cmd == "resolve":
        return resolve(args.id, args.outcome)
    elif args.cmd == "reinject":
        block = reinject_block()
        if block:
            print(block)
    return 0


if __name__ == "__main__":
    sys.exit(main())
