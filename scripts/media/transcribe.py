#!/usr/bin/env python3
"""Audio transcription via the local Parakeet STT server (sherpa-onnx).

Thin client: converts the audio to WAV 16 kHz mono with ffmpeg, checks the
server /health endpoint, POSTs to /transcribe, and prints the SAME output
format as the old whisper pipeline so callers (extract_media.py,
transcribe_to_doc.py) are unchanged:

    Detected language: <lang>
    Duration: <s>
    <segment lines>
    === TRANSCRIPTION COMPLETE ===
    <text>

The language is detected on the transcribed TEXT via detect_language.py
(0 latency, no double audio detection). If the STT server is unreachable,
falls back to a one-shot faster-whisper small int8 load (forced language).
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
INTAKE_DIR = HERE.parent / "intake"
sys.path.insert(0, str(INTAKE_DIR))

STT_URL = os.environ.get("JARVIS_STT_URL", "http://127.0.0.1:8765")
DEFAULT_MODEL = os.environ.get("JARVIS_WHISPER_MODEL", "small")
FFMPEG = os.environ.get("JARVIS_FFMPEG", "ffmpeg")
EXTRACTS_DIR = HERE.parent.parent / "logs" / "inbound-extracts"
WORKSPACE_ROOT = HERE.parent.parent


def _already_extracted(audio_path):
    """Return (text, language) if the intake pipeline already
    transcribed this audio (light inbound files are auto-processed before
    Jarvis's turn; re-transcribing is a wasted STT call + LLM round-trip).

    Matches by basename: the pipeline stores real inbound paths
    (~/.openclaw/media/inbound/<uuid>.ogg) while Jarvis may call this script
    on staged paths (.../openclaw-staged-<dir>/input-<uuid>.ogg), so the
    staged "input-" prefix is stripped before comparing.
    """
    name = Path(audio_path).name
    if name.startswith("input-"):
        name = name[len("input-"):]
    if not EXTRACTS_DIR.is_dir():
        return None, None
    for record in EXTRACTS_DIR.glob("*.json"):
        try:
            data = json.loads(record.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if data.get("category") != "audio" or not data.get("processed"):
            continue
        if Path(data.get("path", "")).name == name:
            text = (data.get("text") or "").strip()
            if text:
                return text, data.get("language")
    return None, None


def _health_ok(timeout=3):
    try:
        with urllib.request.urlopen(f"{STT_URL}/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            return bool(data.get("model_loaded"))
    except Exception:  # noqa: BLE001
        return False


def _to_wav16k(audio_path):
    """Convert any audio to WAV 16 kHz mono via ffmpeg; return (wav_path, cleanup)."""
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    try:
        subprocess.run(
            [FFMPEG, "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1",
             "-f", "wav", tmp.name],
            check=True, capture_output=True, timeout=120,
        )
        return Path(tmp.name), True
    except Exception:  # noqa: BLE001
        Path(tmp.name).unlink(missing_ok=True)
        raise


def _server_transcribe(audio_path, out_path=None, timeout=120):
    """POST to the Parakeet server; return (text, language) or raise."""
    wav, cleanup = _to_wav16k(audio_path)
    try:
        boundary = "----jarvisstt"
        with open(wav, "rb") as f:
            body = f.read()
        payload = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
            f"Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8") + body + f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            f"{STT_URL}/transcribe", data=payload, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        text = (data.get("text") or "").strip()
        if not text:
            raise RuntimeError("empty transcription from STT server")
        if out_path:
            Path(out_path).write_text(text, encoding="utf-8")
        return text, data.get("language")
    finally:
        wav.unlink(missing_ok=True)


def _text_language(text):
    """Detect language on the transcribed text (0 latency)."""
    try:
        from detect_language import detect_language

        res = detect_language(text)
        return res.get("language")
    except Exception:  # noqa: BLE001
        return None


def _whisper_fallback(audio_path, out_path=None):
    """One-shot faster-whisper small int8 fallback (server down)."""
    # Never download models outside the workspace (golden rule: no /tmp).
    hf_home = WORKSPACE_ROOT / "models" / "hf"
    hf_home.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(hf_home))
    from faster_whisper import WhisperModel

    model = WhisperModel(DEFAULT_MODEL, device="cpu", compute_type="int8",
                         download_root=str(hf_home))
    segments, info = model.transcribe(str(audio_path), vad_filter=True)
    text = " ".join(s.text for s in segments).strip()
    if out_path:
        Path(out_path).write_text(text, encoding="utf-8")
    return text, getattr(info, "language", None)


def transcribe(audio_path, model_size=DEFAULT_MODEL, out_path=None, allow=False):
    t_start = time.time()
    if not os.path.exists(audio_path):
        print(f"File not found: {audio_path}", file=sys.stderr)
        sys.exit(1)

    cached, cached_lang = (None, None) if allow else _already_extracted(audio_path)
    if cached:
        print(
            "[transcribe] SKIP: already transcribed by intake pipeline — use the provided text",
            file=sys.stderr,
        )
        print(f"Detected language: {cached_lang or 'unknown'}")
        print("Duration: (server)")
        print()
        print("=== TRANSCRIPTION COMPLETE ===")
        print(cached)
        if out_path:
            Path(out_path).write_text(cached, encoding="utf-8")
            print(f"Transcription written to: {out_path}")
        return cached

    text = None
    language = None
    t_health = time.time()
    health_ok = _health_ok()
    print(f"[transcribe] health_ok={health_ok} ({(time.time() - t_health) * 1000:.0f}ms)", file=sys.stderr)
    if health_ok:
        try:
            text, language = _server_transcribe(audio_path, out_path)
        except Exception as e:  # noqa: BLE001
            print(f"[transcribe] STT server failed: {e}", file=sys.stderr)
            text = None

    if text is None:
        t_fb = time.time()
        text, language = _whisper_fallback(audio_path, out_path)
        print(f"[transcribe] whisper fallback ({(time.time() - t_fb) * 1000:.0f}ms)", file=sys.stderr)

    if language is None:
        language = _text_language(text)

    print(f"[transcribe] total {(time.time() - t_start) * 1000:.0f}ms", file=sys.stderr)
    print(f"Detected language: {language or 'unknown'}")
    print("Duration: (server)")
    print()
    print("=== TRANSCRIPTION COMPLETE ===")
    print(text)
    if out_path:
        print(f"Transcription written to: {out_path}")
    return text


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 transcribe.py <audio_path> [model_size] [--out <file>] [--allow]", file=sys.stderr)
        sys.exit(1)

    audio_path = sys.argv[1]
    model_size = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("-") else DEFAULT_MODEL
    out_path = None
    if "--out" in sys.argv:
        out_path = sys.argv[sys.argv.index("--out") + 1]
    allow = "--allow" in sys.argv
    transcribe(audio_path, model_size, out_path, allow=allow)
