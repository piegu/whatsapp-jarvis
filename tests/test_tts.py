import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock


MODULE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "media" / "tts.py"
SPEC = importlib.util.spec_from_file_location("tts", MODULE_PATH)
tts = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tts)


class TtsTests(unittest.TestCase):
    def test_synthesize_creates_missing_output_directory(self):
        with tempfile.TemporaryDirectory() as tempdir:
            output = Path(tempdir) / "missing" / "voice.ogg"
            voice = mock.Mock()
            with (
                mock.patch.object(tts, "resolve_language", return_value="fr_FR-tom-medium"),
                mock.patch.object(tts.PiperVoice, "load", return_value=voice),
                mock.patch.object(tts.wave, "open", mock.mock_open()),
                mock.patch.object(tts.subprocess, "run") as run,
                mock.patch.object(tts.os, "remove"),
            ):
                tts.synthesize("Bonjour", "fr", output)
            self.assertTrue(output.parent.is_dir())
            self.assertEqual(run.call_args.args[0][-1], str(output))


if __name__ == "__main__":
    unittest.main()
