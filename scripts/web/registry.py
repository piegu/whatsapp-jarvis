#!/usr/bin/env python3
"""Append-only JSONL registries for web results and understanding syntheses.

Layout (PLAN-web-understanding-registries.md §2.1, §6):

  system/web/web_results.jsonl
  system/web/archive/web_results-YYYY-MM.jsonl
  system/understanding/understanding_results.jsonl
  system/understanding/archive/understanding_results-YYYY-MM.jsonl

One line = one JSON object. Appends are append-only and ids increase. The next
id is the highest id found in the active file AND in the monthly archives, so an
archived block can never have its id reused. Every write takes a per-registry
fcntl lock (never two registries locked at once).

CLI:
  registry.py get --registry web|understanding --id N   # block as JSON (indent=2)
  registry.py append-understanding < block.json         # stdin JSON, prints the ref

Pure stdlib, zero tokens, no LLM.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

# registry name -> (directory under system/, file stem)
REGISTRIES = {
    "web": ("web", "web_results"),
    "understanding": ("understanding", "understanding_results"),
}

CHANNELS = ("whatsapp", "email", "doc", "audio")
STATUSES = ("ok", "partial", "error")


class RegistryError(Exception):
    """Explicit registry failure carrying a machine-readable error code."""

    def __init__(self, message: str, code: str = "invalid_input"):
        super().__init__(message)
        self.code = code


def utc_now() -> str:
    """RFC3339 UTC timestamp with a Z suffix (golden rule G19)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _spec(registry: str) -> tuple[str, str]:
    try:
        return REGISTRIES[registry]
    except KeyError:
        raise RegistryError(f"unknown registry: {registry}", "invalid_input") from None


def active_path(root, registry: str) -> Path:
    directory, name = _spec(registry)
    return Path(root) / "system" / directory / f"{name}.jsonl"


def archive_dir(root, registry: str) -> Path:
    directory, name = _spec(registry)
    return Path(root) / "system" / directory / "archive"


def archive_paths(root, registry: str) -> list[Path]:
    """Monthly archive files, newest month first."""
    directory, name = _spec(registry)
    folder = archive_dir(root, registry)
    if not folder.is_dir():
        return []
    return sorted(folder.glob(f"{name}-*.jsonl"), reverse=True)


def read_records(path) -> list[tuple[dict, str]]:
    """Strictly parse a registry file into (block, raw line) pairs."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegistryError(f"cannot read {path.name}: {exc}", "file_missing") from None
    records: list[tuple[dict, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            block = json.loads(line)
        except ValueError as exc:
            raise RegistryError(f"{path.name} line {number}: invalid JSON ({exc})", "invalid_input") from None
        if not isinstance(block, dict) or not isinstance(block.get("id"), int) or isinstance(block.get("id"), bool):
            raise RegistryError(f"{path.name} line {number}: block without an integer id", "invalid_input")
        records.append((block, line))
    return records


def read_blocks(path) -> list[dict]:
    return [block for block, _ in read_records(path)]


@contextlib.contextmanager
def registry_lock(root, registry: str):
    """Exclusive per-registry lock (one registry at a time, never two)."""
    path = active_path(root, registry)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with open(lock_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _next_id_locked(root, registry: str) -> int:
    highest = 0
    for path in [active_path(root, registry), *archive_paths(root, registry)]:
        for block in read_blocks(path):
            highest = max(highest, block["id"])
    return highest + 1


def next_id(root, registry: str) -> int:
    with registry_lock(root, registry):
        return _next_id_locked(root, registry)


def append_block(root, registry: str, block: dict) -> int:
    """Append one block under the registry lock and return its assigned id."""
    if not isinstance(block, dict):
        raise RegistryError("block must be a JSON object", "invalid_input")
    with registry_lock(root, registry):
        path = active_path(root, registry)
        block_id = _next_id_locked(root, registry)
        record = {"id": block_id}
        record.update({key: value for key, value in block.items() if key != "id"})
        line = json.dumps(record, ensure_ascii=False) + "\n"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise RegistryError(f"cannot append to {path.name}: {exc}", "file_missing") from None
    return block_id


def get_block(root, registry: str, block_id: int) -> dict:
    """Return a block from the active file, then from the monthly archives."""
    if not isinstance(block_id, int) or isinstance(block_id, bool):
        raise RegistryError("id must be an integer", "invalid_input")
    for path in [active_path(root, registry), *archive_paths(root, registry)]:
        for block in read_blocks(path):
            if block["id"] == block_id:
                return block
    raise RegistryError(f"{registry} block {block_id} not found", "not_found")


def _require_str(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise RegistryError(f"{key} must be a non-empty string", "invalid_input")
    return value


def _require_int(payload: dict, key: str, minimum: int = 0) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise RegistryError(f"{key} must be an integer >= {minimum}", "invalid_input")
    return value


def _string_list(payload: dict, key: str) -> list[str]:
    value = payload.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RegistryError(f"{key} must be a list of strings", "invalid_input")
    return list(value)


def validate_understanding(payload, root) -> dict:
    """Validate an understanding block (§6.2) and return the canonical record.

    created_at is always generated here; the id is assigned by append_block.
    """
    if not isinstance(payload, dict):
        raise RegistryError("understanding block must be a JSON object", "invalid_input")
    source_ref = _require_int(payload, "source_ref")
    get_block(root, "web", source_ref)  # raises not_found when the source is absent
    language = _require_str(payload, "language").strip()
    if not re.fullmatch(r"[A-Za-z]{2}", language):
        raise RegistryError("language must be an ISO 639-1 code (two letters)", "invalid_input")
    objective = _require_str(payload, "objective")
    status = _require_str(payload, "status")
    if status not in STATUSES:
        raise RegistryError(f"status must be one of {', '.join(STATUSES)}", "invalid_input")
    delivery = payload.get("delivery")
    if delivery is None:
        delivery = {}
    if not isinstance(delivery, dict):
        raise RegistryError("delivery must be an object", "invalid_input")
    channels = delivery.get("channels", ["whatsapp"])
    if (
        not isinstance(channels, list)
        or not channels
        or not all(isinstance(channel, str) and channel in CHANNELS for channel in channels)
    ):
        raise RegistryError(f"delivery.channels must be a non-empty list of {', '.join(CHANNELS)}", "invalid_input")
    output_format = delivery.get("format")
    if output_format is not None and not isinstance(output_format, str):
        raise RegistryError("delivery.format must be null or a string", "invalid_input")
    verification = payload.get("verification")
    if not isinstance(verification, dict):
        raise RegistryError("verification must be an object", "invalid_input")
    items_in_source = _require_int(verification, "items_in_source")
    items_processed = _require_int(verification, "items_processed")
    if items_processed > items_in_source:
        raise RegistryError("verification.items_processed exceeds items_in_source", "invalid_input")
    skipped_raw = verification.get("skipped", [])
    if not isinstance(skipped_raw, list):
        raise RegistryError("verification.skipped must be a list", "invalid_input")
    skipped: list[dict] = []
    for entry in skipped_raw:
        if not isinstance(entry, dict):
            raise RegistryError("verification.skipped entries must be objects", "invalid_input")
        index = entry.get("index")
        reason = entry.get("reason")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise RegistryError("verification.skipped[].index must be an integer >= 0", "invalid_input")
        if not isinstance(reason, str) or not reason.strip():
            raise RegistryError("verification.skipped[].reason must be a non-empty string", "invalid_input")
        skipped.append({"index": index, "reason": reason})
    key_points = _string_list(payload, "key_points")
    gaps = _string_list(payload, "gaps")
    answer_draft = payload.get("answer_draft")
    if not isinstance(answer_draft, str):
        raise RegistryError("answer_draft must be a string", "invalid_input")
    if status != "error" and not answer_draft.strip():
        raise RegistryError("answer_draft must not be empty when status is not error", "invalid_input")
    if status == "ok" and (skipped or gaps):
        raise RegistryError("status ok is inconsistent with skipped items or gaps; use partial", "invalid_input")
    return {
        "created_at": utc_now(),
        "source_ref": source_ref,
        "language": language.lower(),
        "objective": objective,
        "delivery": {"channels": list(channels), "format": output_format},
        "status": status,
        "verification": {
            "items_in_source": items_in_source,
            "items_processed": items_processed,
            "skipped": skipped,
        },
        "key_points": key_points,
        "answer_draft": answer_draft,
        "gaps": gaps,
    }


def _fail(message: str, code: str) -> int:
    print(json.dumps({"error": message, "error_code": code}, ensure_ascii=False), file=sys.stderr)
    return 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Append-only web/understanding registries")
    sub = parser.add_subparsers(dest="command", required=True)
    get_parser = sub.add_parser("get", help="print one block as JSON")
    get_parser.add_argument("--registry", required=True, choices=sorted(REGISTRIES))
    get_parser.add_argument("--id", required=True, type=int)
    sub.add_parser("append-understanding", help="read a block on stdin and append it")
    args = parser.parse_args(argv)
    try:
        if args.command == "get":
            block = get_block(ROOT, args.registry, args.id)
            print(json.dumps(block, indent=2, ensure_ascii=False))
            return 0
        try:
            payload = json.load(sys.stdin)
        except ValueError as exc:
            raise RegistryError(f"stdin is not valid JSON ({exc})", "invalid_input") from None
        block = validate_understanding(payload, ROOT)
        block_id = append_block(ROOT, "understanding", block)
        print(json.dumps({"registry_ref": f"understanding_results[{block_id}]", "id": block_id}, ensure_ascii=False))
        return 0
    except RegistryError as exc:
        return _fail(str(exc), exc.code)


if __name__ == "__main__":
    sys.exit(main())
