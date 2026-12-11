#!/usr/bin/env python3
"""Focused tests for long-task progress notifications; no real CLI calls."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "tools" / "run_watchdog.py"
SPEC = importlib.util.spec_from_file_location("run_watchdog", MODULE_PATH)
watchdog = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watchdog)

REQUESTER = "agent:whatsapp:whatsapp:direct:+15550001234"


class ProgressNotificationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.workspace = Path(self.tempdir.name)
        (self.workspace / "tmp").mkdir()
        self.log_dir = self.workspace / "logs" / "run_watchdog"
        self.workspace_patch = patch.object(watchdog, "WORKSPACE", self.workspace)
        self.log_patch = patch.object(watchdog, "LOG_DIR", self.log_dir)
        self.workspace_patch.start()
        self.log_patch.start()
        self.addCleanup(self.workspace_patch.stop)
        self.addCleanup(self.log_patch.stop)
        self.cfg = {
            "root_agent_id": "whatsapp",
            "progress_ping_enabled": True,
            "progress_ping_seconds": 120,
            "progress_ping_interval_seconds": 300,
        }
        self.task = {
            "taskId": "run-123",
            "runId": "run-123",
            "agentId": "whatsapp_web",
            "sessionKey": "agent:whatsapp_web:subagent:run-123",
            "createdAt": 800.0,
        }

    def test_first_threshold_and_repeat_interval(self):
        young = dict(self.task, taskId="young", runId="young", createdAt=900.0)
        due = dict(self.task, taskId="due", runId="due", createdAt=880.0)
        waiting = dict(self.task, taskId="waiting", runId="waiting", createdAt=100.0)
        repeatable = dict(self.task, taskId="repeatable", runId="repeatable", createdAt=100.0)
        state = {"waiting": 800.0, "repeatable": 700.0}
        notified = []
        with patch.object(watchdog.time, "time", return_value=1000.0), \
             patch.object(watchdog, "load_progress_state", return_value=state), \
             patch.object(watchdog, "list_running_tasks", side_effect=lambda cfg: [due, repeatable]), \
             patch.object(watchdog, "notify_root_progress", side_effect=lambda cfg, task, age: notified.append((task["taskId"], age)) or True), \
             patch.object(watchdog, "save_progress_state") as save:
            watchdog.maybe_progress_ping(self.cfg, [young, due, waiting, repeatable], False)
        self.assertEqual(notified, [("due", 120.0), ("repeatable", 900.0)])
        saved = save.call_args.args[0]
        self.assertEqual(saved["due"], 1000.0)
        self.assertEqual(saved["repeatable"], 1000.0)
        self.assertNotIn("young", saved)
        self.assertEqual(saved["waiting"], 800.0)

    def test_exact_requester_session_and_explicit_message_requirement(self):
        calls = []

        def fake_run(args, timeout):
            calls.append((list(args), timeout))
            return 0, "progress update accepted", ""

        with patch.object(watchdog, "requester_session_key", return_value=REQUESTER), \
             patch.object(watchdog, "run_cmd", side_effect=fake_run):
            self.assertTrue(watchdog.notify_root_progress(self.cfg, self.task, 200.0))
        self.assertEqual(len(calls), 1)
        args, timeout = calls[0]
        self.assertEqual(timeout, 240)
        self.assertEqual(args[:4], [watchdog.OPENCLAW_BIN, "agent", "--agent", "whatsapp"])
        self.assertEqual(args[args.index("--session-key") + 1], REQUESTER)
        self.assertNotIn("--deliver", args)
        message_file = Path(args[args.index("--message-file") + 1])
        self.assertTrue(message_file.is_relative_to(self.workspace / "tmp"))
        prompt = message_file.read_text(encoding="utf-8")
        self.assertIn('message(action="send")', prompt)
        self.assertIn("personalized", prompt)
        self.assertIn("remaining-time range", prompt)
        self.assertIn("estimate", prompt)
        self.assertIn("NO_REPLY", prompt)

    def test_stale_task_produces_no_notification_or_state(self):
        with patch.object(watchdog.time, "time", return_value=1000.0), \
             patch.object(watchdog, "load_progress_state", return_value={}), \
             patch.object(watchdog, "list_running_tasks", return_value=[]), \
             patch.object(watchdog, "notify_root_progress") as notify, \
             patch.object(watchdog, "save_progress_state") as save:
            watchdog.maybe_progress_ping(self.cfg, [self.task], False)
        notify.assert_not_called()
        save.assert_not_called()

    def test_empty_placeholder_and_failed_results_remain_retryable(self):
        outcomes = [
            (0, "", ""),
            (0, "NO_REPLY", ""),
            (0, "AUCUNE_RÉPONSE", ""),
            (1, "", "agent failed"),
        ]
        for outcome in outcomes:
            with self.subTest(outcome=outcome), \
                 patch.object(watchdog.time, "time", return_value=1000.0), \
                 patch.object(watchdog, "load_progress_state", return_value={}), \
                 patch.object(watchdog, "list_running_tasks", return_value=[self.task]), \
                 patch.object(watchdog, "requester_session_key", return_value=REQUESTER), \
                 patch.object(watchdog, "run_cmd", return_value=outcome) as run, \
                 patch.object(watchdog, "save_progress_state") as save:
                watchdog.maybe_progress_ping(self.cfg, [self.task], False)
                self.assertEqual(run.call_count, 1)
                save.assert_not_called()
                self.assertFalse((self.log_dir / "progress_state.json").exists())

    def test_state_is_saved_only_after_success_and_rate_limits_retry(self):
        with patch.object(watchdog.time, "time", return_value=1000.0), \
             patch.object(watchdog, "list_running_tasks", return_value=[self.task]), \
             patch.object(watchdog, "requester_session_key", return_value=REQUESTER), \
             patch.object(watchdog, "run_cmd", return_value=(0, "update accepted", "")) as run:
            watchdog.maybe_progress_ping(self.cfg, [self.task], False)
            self.assertEqual(run.call_count, 1)
            state_path = self.log_dir / "progress_state.json"
            self.assertEqual(json.loads(state_path.read_text(encoding="utf-8")), {"run-123": 1000.0, "run-123:count": 1})
            watchdog.maybe_progress_ping(self.cfg, [self.task], False)
            self.assertEqual(run.call_count, 1)

    def test_missing_requester_never_falls_back_to_main_or_deliver(self):
        with patch.object(watchdog, "requester_session_key", return_value=None), \
             patch.object(watchdog, "run_cmd") as run:
            self.assertFalse(watchdog.notify_root_progress(self.cfg, self.task, 200.0))
        run.assert_not_called()

    def test_dry_run_never_invokes_agent(self):
        with patch.object(watchdog.time, "time", return_value=1000.0), \
             patch.object(watchdog, "load_progress_state", return_value={}), \
             patch.object(watchdog, "run_cmd") as run, \
             patch.object(watchdog, "save_progress_state") as save:
            watchdog.maybe_progress_ping(self.cfg, [self.task], True)
        run.assert_not_called()
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
