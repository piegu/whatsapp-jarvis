import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


MODULE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "digest" / "run_digest.py"
SPEC = importlib.util.spec_from_file_location("run_digest", MODULE_PATH)
run_digest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_digest)


class FakeCommands:
    def __init__(self, workspace):
        self.workspace = Path(workspace)
        self.calls = []
        self.send_results = []
        self.collector_result = SimpleNamespace(returncode=0, stdout="", stderr="")
        self.tts_result = SimpleNamespace(returncode=0, stdout="", stderr="")

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if any(part.endswith("/digest.py") for part in cmd):
            if self.collector_result.returncode == 0:
                output = Path(cmd[cmd.index("--output") + 1])
                date = cmd[cmd.index("--date") + 1]
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(
                    f"DATE_TODAY={date}\nUSER_LANGUAGE_DEFAULT=fr\nWrite the summary.\n",
                    encoding="utf-8",
                )
            return self.collector_result
        if any(part.endswith("/tts.py") for part in cmd):
            if self.tts_result.returncode == 0:
                Path(cmd[-1]).write_bytes(b"OGG-AUDIO")
            return self.tts_result
        if cmd[2:4] == ["message", "send"]:
            if self.send_results:
                result = self.send_results.pop(0)
                if isinstance(result, BaseException):
                    raise result
                return result
            return SimpleNamespace(returncode=0, stdout='{"status":"sent via gateway"}', stderr="")
        raise AssertionError(f"unexpected command: {cmd}")

    @property
    def sends(self):
        return [call for call in self.calls if call[2:4] == ["message", "send"]]


class DigestRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tempdir.name)
        digest_dir = self.workspace / "system" / "digest"
        digest_dir.mkdir(parents=True)
        self.task = {
            "id": 1,
            "audio": True,
            "schedule": {"tz": "UTC"},
            "delivery": {"channel": "whatsapp", "to": "+15550001234"},
        }
        (digest_dir / "digest.json").write_text(json.dumps([self.task]), encoding="utf-8")
        self.commands = FakeCommands(self.workspace)
        run_digest.OPENCLAW_HOME = self.workspace / "openclaw-home"
        self.model_calls = []

    def tearDown(self):
        self.tempdir.cleanup()

    def model(self, prompt, timeout):
        self.model_calls.append((prompt, timeout))
        return "Résumé du matin", None

    def runner(self, dry_run=False, text_generator=None):
        return run_digest.DigestRunner(
            workspace=self.workspace,
            dry_run=dry_run,
            command_runner=self.commands,
            text_generator=text_generator or self.model,
        )

    def state(self, dry_run=False):
        base = "dry-runs" if dry_run else "runs"
        paths = list((self.workspace / "system" / "digest" / base).rglob("state.json"))
        self.assertEqual(len(paths), 1)
        return json.loads(paths[0].read_text(encoding="utf-8"))

    def test_rejects_empty_placeholder_fenced_and_structured_output(self):
        invalid = ["", "NO_REPLY", "aucune_réponse", "```text\nhello\n```", '{"text":"hello"}', '["hello"]']
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(run_digest.DigestError):
                run_digest.validate_digest_text(value)
        self.assertEqual(run_digest.validate_digest_text("  Bonjour\n"), "Bonjour")

    def test_collector_failure_propagates_without_model_or_delivery(self):
        self.commands.collector_result = SimpleNamespace(returncode=2, stdout="", stderr="collector broke")
        self.assertEqual(self.runner().run(1, "2026-11-16"), 1)
        self.assertEqual(self.model_calls, [])
        self.assertEqual(self.commands.sends, [])
        self.assertEqual(self.state()["status"], "failed")

    def test_model_failure_propagates_without_tts_or_delivery(self):
        def failed_model(prompt, timeout):
            return None, "provider unavailable"

        self.assertEqual(self.runner(text_generator=failed_model).run(1, "2026-11-16"), 1)
        self.assertFalse(any(any(part.endswith("/tts.py") for part in call) for call in self.commands.calls))
        self.assertEqual(self.commands.sends, [])
        self.assertIn("provider unavailable", self.state()["error"])

    def test_exact_tts_text_and_voice_note_arguments(self):
        self.assertEqual(self.runner().run(1, "2026-11-16"), 0)
        tts = next(call for call in self.commands.calls if any(part.endswith("/tts.py") for part in call))
        self.assertEqual(tts[-3:], ["Résumé du matin", "fr", tts[-1]])
        self.assertTrue(tts[-1].endswith("digest.ogg"))

        text_send, audio_send = self.commands.sends
        self.assertEqual(text_send[text_send.index("--message") + 1], "Résumé du matin")
        self.assertNotIn("--media", text_send)
        self.assertEqual(audio_send[audio_send.index("--message") + 1], "[[audio_as_voice]]")
        self.assertNotIn("--delivery", audio_send)
        expected_media = run_digest.OPENCLAW_HOME / "media" / "outbound" / "digest" / "digest.ogg"
        self.assertEqual(audio_send[audio_send.index("--media") + 1], str(expected_media))
        for send in (text_send, audio_send):
            self.assertEqual(send[send.index("--target") + 1], "+15550001234")
            self.assertNotIn("--dry-run", send)
        self.assertEqual(self.state()["status"], "complete")

    def test_audio_disabled_skips_tts_and_audio_send(self):
        self.task["audio"] = False
        (self.workspace / "system" / "digest" / "digest.json").write_text(
            json.dumps([self.task]), encoding="utf-8"
        )
        self.assertEqual(self.runner().run(1, "2026-11-16"), 0)
        self.assertFalse(any(any(part.endswith("/tts.py") for part in call) for call in self.commands.calls))
        self.assertEqual(len(self.commands.sends), 1)
        self.assertNotIn("--media", self.commands.sends[0])

    def test_dry_run_isolated_and_both_sends_are_dry(self):
        self.assertEqual(self.runner(dry_run=True).run(1, "2026-11-16"), 0)
        self.assertEqual(len(self.commands.sends), 2)
        self.assertTrue(all("--dry-run" in call for call in self.commands.sends))
        self.assertFalse((self.workspace / "system" / "digest" / "runs").exists())
        self.assertTrue(self.state(dry_run=True)["dry_run"])

    def test_completed_run_is_idempotent(self):
        self.assertEqual(self.runner().run(1, "2026-11-16"), 0)
        calls = list(self.commands.calls)
        self.assertEqual(self.runner().run(1, "2026-11-16"), 0)
        self.assertEqual(self.commands.calls, calls)

    def test_partial_audio_failure_retries_only_audio(self):
        self.commands.send_results = [
            SimpleNamespace(returncode=0, stdout="sent via gateway", stderr=""),
            SimpleNamespace(returncode=1, stdout="", stderr="audio send failed"),
            SimpleNamespace(returncode=1, stdout="", stderr="audio send failed"),
        ]
        self.assertEqual(self.runner().run(1, "2026-11-16"), 1)
        self.assertTrue(self.state()["text_sent"])
        self.assertFalse(self.state()["audio_sent"])

        self.assertEqual(self.runner().run(1, "2026-11-16"), 0)
        self.assertEqual(len(self.commands.sends), 4)
        retry = self.commands.sends[-1]
        self.assertIn("--media", retry)
        self.assertEqual(retry[retry.index("--message") + 1], "[[audio_as_voice]]")
        self.assertEqual(len(self.model_calls), 1)
        self.assertEqual(len([c for c in self.commands.calls if any(part.endswith("/tts.py") for part in c)]), 1)

    def test_nonzero_exit_with_delivery_evidence_is_sent(self):
        self.commands.send_results = [
            SimpleNamespace(returncode=1, stdout='{"messageId":"abc","status":"delivered"}', stderr="")
        ]
        runner = self.runner()
        runner.load_task(1)
        runner.state_path = self.workspace / "state.json"
        runner.state = {"attempts": []}
        runner.send("text", text="hello")
        self.assertTrue(runner.state["text_sent"])
        self.assertFalse(runner.state["text_send_in_flight"])

    def test_not_delivered_error_is_not_delivery_evidence(self):
        self.commands.send_results = [
            SimpleNamespace(returncode=1, stdout="message not delivered", stderr=""),
            SimpleNamespace(returncode=1, stdout="message not delivered", stderr=""),
        ]
        runner = self.runner()
        runner.load_task(1)
        runner.state_path = self.workspace / "state.json"
        runner.state = {"attempts": []}
        with self.assertRaises(run_digest.DigestError):
            runner.send("text", text="hello")
        self.assertFalse(runner.state.get("text_sent", False))

    def test_unknown_interrupted_send_blocks_blind_retry(self):
        self.commands.send_results = [subprocess.TimeoutExpired(cmd="send", timeout=120)]
        self.assertEqual(self.runner().run(1, "2026-11-16"), 1)
        self.assertTrue(self.state()["text_send_in_flight"])
        sends_after_timeout = len(self.commands.sends)
        self.assertEqual(self.runner().run(1, "2026-11-16"), 1)
        self.assertEqual(len(self.commands.sends), sends_after_timeout)
        self.assertIn("unknown outcome", self.state()["error"])


if __name__ == "__main__":
    unittest.main()
