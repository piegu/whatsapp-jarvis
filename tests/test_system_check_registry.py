#!/usr/bin/env python3
"""Focused tests for the registry size check in system_check.py."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ops" / "system_check.py"
SPEC = importlib.util.spec_from_file_location("system_check", SCRIPT)
system_check = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
# Import must not touch the live workspace: plugins listing and instance.json
# are stubbed for the duration of the module execution only.
with (
    patch.object(Path, "iterdir", return_value=iter([])),
    patch.object(Path, "read_text", return_value='{"user_tel": "000"}'),
):
    SPEC.loader.exec_module(system_check)

LIMIT = system_check.REGISTRY_MAX_BYTES
WEB = Path("system") / "web" / "web_results.jsonl"
UNDERSTANDING = Path("system") / "understanding" / "understanding_results.jsonl"


class RegistrySizeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def make(self, relative, size):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as handle:
            handle.truncate(size)
        return path

    def check(self):
        fails = []
        system_check.check_registry_sizes(fails, root=self.root)
        return fails

    def test_missing_registries_are_ok(self):
        self.assertEqual(self.check(), [])

    def test_exact_threshold_is_ok(self):
        self.make(WEB, LIMIT)
        self.make(UNDERSTANDING, LIMIT)
        self.assertEqual(self.check(), [])

    def test_over_threshold_fails(self):
        self.make(WEB, LIMIT + 1)
        fails = self.check()
        self.assertEqual(len(fails), 1)
        self.assertIn("registry oversized", fails[0])
        self.assertIn("web_results.jsonl", fails[0])

    def test_each_registry_is_checked(self):
        self.make(UNDERSTANDING, LIMIT + 1)
        fails = self.check()
        self.assertEqual(len(fails), 1)
        self.assertIn("understanding_results.jsonl", fails[0])

    def test_archives_are_not_checked(self):
        self.make(Path("system") / "web" / "archive" / "web_results-2026-09.jsonl", LIMIT + 1)
        self.assertEqual(self.check(), [])

    def test_unreadable_registry_fails_explicitly(self):
        self.make(WEB, 10)
        with patch.object(Path, "stat", side_effect=PermissionError("denied")):
            fails = self.check()
        self.assertEqual(len(fails), 2)
        self.assertTrue(all("registry unreadable" in fail for fail in fails))
        self.assertTrue(all("PermissionError" in fail for fail in fails))


if __name__ == "__main__":
    unittest.main()
