#!/usr/bin/env python3
"""Archive old web/understanding registry blocks into monthly files.

  archive-registries.py            dry-run (default): report, change nothing
  archive-registries.py --apply    move blocks and rewrite the active files

A block moves when its created_at is strictly older than now - 30 days. Blocks
sitting exactly on the cutoff stay active. Targets:

  system/web/web_results.jsonl              -> system/web/archive/web_results-YYYY-MM.jsonl
  system/understanding/understanding_results.jsonl
                                            -> system/understanding/archive/understanding_results-YYYY-MM.jsonl

Safety:
  - the active file is rewritten atomically (temp file + os.replace);
  - archive appends are idempotent by id and refuse an id whose content differs;
  - archives are never deleted;
  - a block with an invalid created_at is reported and its registry is left
    untouched;
  - every action is logged to logs/archive-registries.log (UTC), apply only.

Pure stdlib, zero tokens, no LLM.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))
import registry as web_registry  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
LOG_RELATIVE = Path("logs") / "archive-registries.log"
DEFAULT_DAYS = 30


def _parse_ts(value) -> datetime:
    """Parse an RFC3339 timestamp into an aware UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing timestamp")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("timestamp without timezone")
    return parsed.astimezone(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _display(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def plan_registry(root: Path, registry: str, cutoff: datetime) -> tuple[dict, dict | None]:
    """Compute the move plan for one registry without touching any file."""
    active = web_registry.active_path(root, registry)
    result = {
        "active": _display(root, active),
        "status": "ok",
        "moved": 0,
        "kept": 0,
        "archives": {},
    }
    if not active.exists():
        result["status"] = "missing"
        return result, None
    try:
        records = web_registry.read_records(active)
    except web_registry.RegistryError as exc:
        result.update(status="error", error=str(exc))
        return result, None
    _, stem = web_registry.REGISTRIES[registry]
    moves: dict[str, list[dict]] = {}
    kept_records: list[tuple[dict, str]] = []
    for block, raw in records:
        try:
            created = _parse_ts(block.get("created_at"))
        except (TypeError, ValueError) as exc:
            result.update(
                status="invalid_timestamp",
                error=f"block {block['id']} has an invalid created_at ({exc})",
                kept=len(records),
            )
            return result, None
        if created < cutoff:
            moves.setdefault(f"{stem}-{created:%Y-%m}.jsonl", []).append(block)
        else:
            kept_records.append((block, raw))
    result["kept"] = len(kept_records)
    skipped = 0
    for name, blocks in sorted(moves.items()):
        existing = {}
        try:
            for block in web_registry.read_blocks(web_registry.archive_dir(root, registry) / name):
                existing[block["id"]] = block
        except web_registry.RegistryError as exc:
            result.update(status="error", error=str(exc))
            return result, None
        pending = []
        for block in blocks:
            previous = existing.get(block["id"])
            if previous is None:
                pending.append(block)
            elif previous != block:
                result.update(
                    status="conflict",
                    error=f"{name} already holds id {block['id']} with different content",
                )
                return result, None
            else:
                skipped += 1
        if pending:
            moves[name] = pending
        else:
            moves.pop(name)
    result["moved"] = sum(len(blocks) for blocks in moves.values())
    result["archives"] = {name: len(blocks) for name, blocks in sorted(moves.items())}
    if skipped:
        result["already_archived"] = skipped
    return result, {"moves": moves, "kept_records": kept_records}


def apply_registry(root: Path, registry: str, plan: dict, log) -> None:
    """Append to the monthly archives, then rewrite the active file atomically."""
    folder = web_registry.archive_dir(root, registry)
    for name, blocks in sorted(plan["moves"].items()):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            for block in blocks:
                handle.write(json.dumps(block, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        log(f"ARCHIVED {registry} {len(blocks)} block(s) -> {_display(root, path)}")
    active = web_registry.active_path(root, registry)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=active.parent, prefix=f".{active.name}.", suffix=".tmp", delete=False
    )
    try:
        for _, raw in plan["kept_records"]:
            handle.write(raw + "\n")
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.chmod(handle.name, active.stat().st_mode & 0o777)
        os.replace(handle.name, active)
    except BaseException:
        handle.close()
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise
    log(f"REWROTE {registry} active={_display(root, active)} kept={len(plan['kept_records'])}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Archive old registry blocks into monthly files")
    parser.add_argument("--apply", action="store_true", help="actually move blocks (default: dry-run)")
    parser.add_argument("--workspace", default=str(ROOT), help="workspace root (default: the repo)")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help="active window in days (default: 30)")
    parser.add_argument("--now", default=None, help="reference UTC timestamp (tests only)")
    args = parser.parse_args(argv)
    root = Path(args.workspace)
    now = _parse_ts(args.now) if args.now else datetime.now(timezone.utc)
    cutoff = now - timedelta(days=args.days)
    log_path = root / LOG_RELATIVE

    def log(message: str) -> None:
        if not args.apply:
            return
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(f"{_stamp(datetime.now(timezone.utc))} {message}\n")
        except OSError:
            pass

    results: dict[str, dict] = {}
    for registry in ("web", "understanding"):
        active = web_registry.active_path(root, registry)
        if args.apply and active.exists():
            with web_registry.registry_lock(root, registry):
                plan, work = plan_registry(root, registry, cutoff)
                if work is not None and (plan["moved"] or plan.get("already_archived")):
                    apply_registry(root, registry, work, log)
        else:
            plan, work = plan_registry(root, registry, cutoff)
        results[registry] = plan
        log(
            f"{registry} status={plan['status']} moved={plan['moved']} kept={plan['kept']}"
        )

    summary = {
        "dry_run": not args.apply,
        "cutoff_at": _stamp(cutoff),
        "days": args.days,
        "registries": results,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 1 if any(plan["status"] in ("conflict", "invalid_timestamp", "error") for plan in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
