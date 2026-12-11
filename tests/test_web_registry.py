#!/usr/bin/env python3
"""Focused tests for the append-only web/understanding registries."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "web" / "registry.py"
SPEC = importlib.util.spec_from_file_location("web_registry", SCRIPT)
registry = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(registry)


def understanding_payload(**overrides):
    payload = {
        "source_ref": 1,
        "language": "fr",
        "objective": "Synthetiser les articles sur l'IA",
        "delivery": {"channels": ["whatsapp"], "format": None},
        "status": "ok",
        "verification": {"items_in_source": 2, "items_processed": 2, "skipped": []},
        "key_points": ["point a", "point b"],
        "answer_draft": "Brouillon de reponse.",
        "gaps": [],
    }
    payload.update(overrides)
    return payload


class RegistryTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write_blocks(self, name, blocks, archive=None):
        path = registry.active_path(self.root, name)
        if archive:
            path = registry.archive_dir(self.root, name) / archive
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(block) + "\n" for block in blocks), encoding="utf-8")
        return path

    def web_block(self, block_id=1):
        return {
            "id": block_id,
            "created_at": "2026-11-16T12:00:00Z",
            "query": "intelligence artificielle",
            "site": "example",
            "status": "ok",
            "items": [],
        }


class GetTests(RegistryTestCase):
    def test_get_returns_active_block(self):
        self.write_blocks("web", [self.web_block(1), self.web_block(2)])
        block = registry.get_block(self.root, "web", 2)
        self.assertEqual(block["id"], 2)
        self.assertEqual(block["site"], "example")

    def test_get_falls_back_to_monthly_archive(self):
        self.write_blocks("web", [self.web_block(3)])
        self.write_blocks("web", [self.web_block(1)], archive="web_results-2026-09.jsonl")
        block = registry.get_block(self.root, "web", 1)
        self.assertEqual(block["id"], 1)

    def test_get_absent_block_is_not_found(self):
        self.write_blocks("web", [self.web_block(1)])
        with self.assertRaises(registry.RegistryError) as caught:
            registry.get_block(self.root, "web", 9)
        self.assertEqual(caught.exception.code, "not_found")

    def test_get_rejects_non_integer_id(self):
        with self.assertRaises(registry.RegistryError) as caught:
            registry.get_block(self.root, "web", "1")
        self.assertEqual(caught.exception.code, "invalid_input")

    def test_corrupt_line_is_reported(self):
        path = registry.active_path(self.root, "web")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"id": 1}\nnot json\n', encoding="utf-8")
        with self.assertRaises(registry.RegistryError) as caught:
            registry.read_blocks(path)
        self.assertEqual(caught.exception.code, "invalid_input")

    def test_cli_get_prints_indented_block(self):
        self.write_blocks("web", [self.web_block(1)])
        out = io.StringIO()
        with patch.object(registry, "ROOT", self.root), redirect_stdout(out):
            self.assertEqual(registry.main(["get", "--registry", "web", "--id", "1"]), 0)
        self.assertIn('\n  "id": 1,', out.getvalue())

    def test_cli_get_missing_block_exits_one(self):
        err = io.StringIO()
        with patch.object(registry, "ROOT", self.root), patch.object(sys, "stderr", err):
            self.assertEqual(registry.main(["get", "--registry", "web", "--id", "4"]), 1)
        self.assertEqual(json.loads(err.getvalue())["error_code"], "not_found")


class AppendUnderstandingTests(RegistryTestCase):
    def setUp(self):
        super().setUp()
        self.write_blocks("web", [self.web_block(1)])

    def test_append_assigns_next_id_and_ref(self):
        block = registry.validate_understanding(understanding_payload(), self.root)
        block_id = registry.append_block(self.root, "understanding", block)
        self.assertEqual(block_id, 1)
        stored = registry.get_block(self.root, "understanding", 1)
        self.assertEqual(stored["source_ref"], 1)
        self.assertEqual(stored["delivery"], {"channels": ["whatsapp"], "format": None})
        self.assertRegex(stored["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_created_at_is_generated_not_caller_supplied(self):
        payload = understanding_payload(created_at="1999-01-01T00:00:00Z", id=42)
        block = registry.validate_understanding(payload, self.root)
        self.assertNotEqual(block["created_at"], "1999-01-01T00:00:00Z")
        self.assertNotIn("id", block)

    def test_delivery_defaults_to_whatsapp(self):
        payload = understanding_payload()
        payload.pop("delivery")
        block = registry.validate_understanding(payload, self.root)
        self.assertEqual(block["delivery"], {"channels": ["whatsapp"], "format": None})

    def test_missing_source_ref_is_not_found(self):
        with self.assertRaises(registry.RegistryError) as caught:
            registry.validate_understanding(understanding_payload(source_ref=7), self.root)
        self.assertEqual(caught.exception.code, "not_found")

    def test_source_ref_must_be_an_integer(self):
        with self.assertRaises(registry.RegistryError) as caught:
            registry.validate_understanding(understanding_payload(source_ref="1"), self.root)
        self.assertEqual(caught.exception.code, "invalid_input")

    def test_language_must_be_iso_639_1(self):
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(understanding_payload(language="francais"), self.root)

    def test_unknown_status_is_rejected(self):
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(understanding_payload(status="done"), self.root)

    def test_ok_status_with_skipped_items_is_rejected(self):
        payload = understanding_payload(
            verification={"items_in_source": 2, "items_processed": 1,
                          "skipped": [{"index": 1, "reason": "paywall"}]}
        )
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(payload, self.root)

    def test_partial_status_accepts_skipped_items(self):
        payload = understanding_payload(
            status="partial",
            verification={"items_in_source": 2, "items_processed": 1,
                          "skipped": [{"index": 1, "reason": "paywall"}]},
            gaps=["Un article inaccessible"],
        )
        block = registry.validate_understanding(payload, self.root)
        self.assertEqual(block["status"], "partial")
        self.assertEqual(block["verification"]["skipped"], [{"index": 1, "reason": "paywall"}])

    def test_processed_above_source_is_rejected(self):
        payload = understanding_payload(
            verification={"items_in_source": 1, "items_processed": 2, "skipped": []}
        )
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(payload, self.root)

    def test_negative_counters_are_rejected(self):
        payload = understanding_payload(
            verification={"items_in_source": -1, "items_processed": 0, "skipped": []}
        )
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(payload, self.root)

    def test_unknown_channel_is_rejected(self):
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(
                understanding_payload(delivery={"channels": ["sms"], "format": None}), self.root
            )

    def test_format_must_be_null_or_string(self):
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(
                understanding_payload(delivery={"channels": ["doc"], "format": 3}), self.root
            )

    def test_key_points_must_be_strings(self):
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(understanding_payload(key_points=[1]), self.root)

    def test_non_object_payload_is_rejected(self):
        with self.assertRaises(registry.RegistryError):
            registry.validate_understanding(["not", "an", "object"], self.root)

    def test_cli_append_prints_registry_ref(self):
        out = io.StringIO()
        stdin = io.StringIO(json.dumps(understanding_payload()))
        with patch.object(registry, "ROOT", self.root), patch.object(sys, "stdin", stdin), redirect_stdout(out):
            self.assertEqual(registry.main(["append-understanding"]), 0)
        self.assertEqual(json.loads(out.getvalue()), {"registry_ref": "understanding_results[1]", "id": 1})

    def test_cli_append_rejects_invalid_json(self):
        err = io.StringIO()
        with patch.object(registry, "ROOT", self.root), patch.object(sys, "stdin", io.StringIO("nope")), \
                patch.object(sys, "stderr", err):
            self.assertEqual(registry.main(["append-understanding"]), 1)
        self.assertEqual(json.loads(err.getvalue())["error_code"], "invalid_input")


class IdAllocationTests(RegistryTestCase):
    def test_next_id_skips_archived_ids(self):
        self.write_blocks("web", [self.web_block(4)])
        self.write_blocks("web", [self.web_block(9)], archive="web_results-2026-09.jsonl")
        self.assertEqual(registry.next_id(self.root, "web"), 10)

    def test_concurrent_appends_get_unique_ids(self):
        self.write_blocks("web", [self.web_block(1)])
        results = []
        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            results.append(registry.append_block(self.root, "understanding", {"created_at": "x"}))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), list(range(1, 9)))
        self.assertEqual(len(registry.read_blocks(registry.active_path(self.root, "understanding"))), 8)


if __name__ == "__main__":
    unittest.main()
