#!/usr/bin/env python3
"""Focused tests for the registry archive script."""

from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_SCRIPT = ROOT / "scripts" / "ops" / "archive-registries.py"
REGISTRY_SCRIPT = ROOT / "scripts" / "web" / "registry.py"

SPEC = importlib.util.spec_from_file_location("archive_registries", ARCHIVE_SCRIPT)
archive = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(archive)

REGISTRY_SPEC = importlib.util.spec_from_file_location("web_registry_archive", REGISTRY_SCRIPT)
registry = importlib.util.module_from_spec(REGISTRY_SPEC)
assert REGISTRY_SPEC.loader is not None
REGISTRY_SPEC.loader.exec_module(registry)

NOW = "2026-11-16T00:00:00Z"
CUTOFF = "2026-10-17T00:00:00Z"


def block(block_id, created_at, site="example"):
    return {
        "id": block_id,
        "created_at": created_at,
        "query": "intelligence artificielle",
        "site": site,
        "status": "ok",
        "items": [],
    }


class ArchiveTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write_active(self, name, blocks):
        path = registry.active_path(self.root, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(item) + "\n" for item in blocks), encoding="utf-8")
        return path

    def write_archive(self, name, filename, blocks):
        path = registry.archive_dir(self.root, name) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(item) + "\n" for item in blocks), encoding="utf-8")
        return path

    def run_archive(self, *extra):
        out = io.StringIO()
        with redirect_stdout(out):
            code = archive.main(["--workspace", str(self.root), "--now", NOW, *extra])
        return code, json.loads(out.getvalue())

    def log_path(self):
        return self.root / "logs" / "archive-registries.log"


class DryRunTests(ArchiveTestCase):
    def test_dry_run_changes_nothing(self):
        active = self.write_active("web", [block(1, "2026-09-01T10:00:00Z"), block(2, "2026-11-10T10:00:00Z")])
        before = active.read_text(encoding="utf-8")
        code, summary = self.run_archive()
        self.assertEqual(code, 0)
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["cutoff_at"], CUTOFF)
        self.assertEqual(summary["registries"]["web"]["moved"], 1)
        self.assertEqual(summary["registries"]["web"]["kept"], 1)
        self.assertEqual(active.read_text(encoding="utf-8"), before)
        self.assertFalse(registry.archive_dir(self.root, "web").exists())
        self.assertFalse(self.log_path().exists())

    def test_dry_run_reports_missing_registries(self):
        code, summary = self.run_archive()
        self.assertEqual(code, 0)
        self.assertEqual(summary["registries"]["web"]["status"], "missing")
        self.assertEqual(summary["registries"]["understanding"]["status"], "missing")
        self.assertFalse(registry.archive_dir(self.root, "web").exists())


class ApplyTests(ArchiveTestCase):
    def test_apply_moves_old_blocks_to_monthly_archive(self):
        active = self.write_active("web", [
            block(1, "2026-09-01T10:00:00Z"),
            block(2, "2026-10-02T10:00:00Z"),
            block(3, "2026-11-10T10:00:00Z"),
        ])
        code, summary = self.run_archive("--apply")
        self.assertEqual(code, 0)
        self.assertFalse(summary["dry_run"])
        self.assertEqual(summary["registries"]["web"]["moved"], 2)
        self.assertEqual(summary["registries"]["web"]["kept"], 1)
        self.assertEqual(summary["registries"]["web"]["archives"],
                         {"web_results-2026-09.jsonl": 1, "web_results-2026-10.jsonl": 1})
        remaining = registry.read_blocks(active)
        self.assertEqual([item["id"] for item in remaining], [3])
        september = registry.read_blocks(registry.archive_dir(self.root, "web") / "web_results-2026-09.jsonl")
        self.assertEqual([item["id"] for item in september], [1])
        self.assertTrue(self.log_path().exists())
        self.assertIn("ARCHIVED web", self.log_path().read_text(encoding="utf-8"))

    def test_cutoff_is_strict(self):
        active = self.write_active("web", [
            block(1, "2026-10-16T23:59:59Z"),
            block(2, CUTOFF),
            block(3, "2026-10-17T00:00:01Z"),
        ])
        code, summary = self.run_archive("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(summary["registries"]["web"]["moved"], 1)
        self.assertEqual([item["id"] for item in registry.read_blocks(active)], [2, 3])

    def test_invalid_timestamp_leaves_registry_untouched(self):
        active = self.write_active("web", [block(1, "2026-09-01T10:00:00Z"), block(2, "not-a-date")])
        before = active.read_text(encoding="utf-8")
        code, summary = self.run_archive("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(summary["registries"]["web"]["status"], "invalid_timestamp")
        self.assertEqual(summary["registries"]["web"]["moved"], 0)
        self.assertEqual(active.read_text(encoding="utf-8"), before)
        self.assertFalse(registry.archive_dir(self.root, "web").exists())

    def test_repeated_apply_is_idempotent(self):
        active = self.write_active("web", [block(1, "2026-09-01T10:00:00Z"), block(2, "2026-11-10T10:00:00Z")])
        self.run_archive("--apply")
        archive_file = registry.archive_dir(self.root, "web") / "web_results-2026-09.jsonl"
        first = archive_file.read_text(encoding="utf-8")
        active_after_first = active.read_text(encoding="utf-8")
        code, summary = self.run_archive("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(summary["registries"]["web"]["moved"], 0)
        self.assertEqual(archive_file.read_text(encoding="utf-8"), first)
        self.assertEqual(active.read_text(encoding="utf-8"), active_after_first)

    def test_archive_conflict_is_refused(self):
        active = self.write_active("web", [block(1, "2026-09-01T10:00:00Z")])
        before = active.read_text(encoding="utf-8")
        archive_file = self.write_archive("web", "web_results-2026-09.jsonl", [block(1, "2026-09-01T10:00:00Z", site="other")])
        archive_before = archive_file.read_text(encoding="utf-8")
        code, summary = self.run_archive("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(summary["registries"]["web"]["status"], "conflict")
        self.assertEqual(active.read_text(encoding="utf-8"), before)
        self.assertEqual(archive_file.read_text(encoding="utf-8"), archive_before)

    def test_already_archived_block_is_not_duplicated(self):
        active = self.write_active("web", [block(1, "2026-09-01T10:00:00Z")])
        archive_file = self.write_archive("web", "web_results-2026-09.jsonl", [block(1, "2026-09-01T10:00:00Z")])
        code, summary = self.run_archive("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(summary["registries"]["web"]["moved"], 0)
        self.assertEqual(summary["registries"]["web"]["already_archived"], 1)
        self.assertEqual(len(registry.read_blocks(archive_file)), 1)
        self.assertEqual(registry.read_blocks(active), [])

    def test_understanding_registry_is_archived_too(self):
        self.write_active("understanding", [block(1, "2026-08-05T10:00:00Z")])
        code, summary = self.run_archive("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(summary["registries"]["understanding"]["moved"], 1)
        path = registry.archive_dir(self.root, "understanding") / "understanding_results-2026-08.jsonl"
        self.assertEqual(len(registry.read_blocks(path)), 1)

    def test_days_option_moves_the_cutoff(self):
        self.write_active("web", [block(1, "2026-11-01T10:00:00Z")])
        code, summary = self.run_archive("--apply", "--days", "7")
        self.assertEqual(code, 0)
        self.assertEqual(summary["cutoff_at"], "2026-11-09T00:00:00Z")
        self.assertEqual(summary["registries"]["web"]["moved"], 1)


if __name__ == "__main__":
    unittest.main()
