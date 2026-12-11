#!/usr/bin/env python3
"""Jarvis local STT server (Parakeet TDT 0.6B v3 int8 via sherpa-onnx).

100% local, no network access at runtime. The model is loaded ONCE at startup
and stays resident in RAM; every request reuses it (no cold start).

Pipeline per request:
  1. Decode audio to PCM 16 kHz mono (soundfile).
  2. Adaptive asymmetric VAD (fast attack, slow release) to trim silence.
  3. 250 ms silence padding at the end (stabilizes the TDT decoder).
  4. Long audio (>30 s): split into segments with 1 s overlap, transcribe each,
     then deduplicate on 6 words at the join.
  5. Parakeet decodes with native hotwords (ContextGraph / Aho-Corasick).
  6. If Parakeet fails or returns empty, fall back to faster-whisper small
     int8 (auto language detection).

The language returned to Jarvis ([Language context] / record_detected_language)
is NOT produced here: Parakeet auto-detects internally and does not expose it
(lang == ""). The caller (transcribe.py) runs detect_language.py on the
transcribed text instead (0 latency, no double detection).

Endpoints:
  GET  /health       -> {"status": "ok", "model_loaded": true, ...}
  POST /transcribe   -> multipart file=... -> {"text": ..., "engine": ...,
                                                "language": ..., "duration": ...}
"""

import io
import os
import threading
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile



def _log(line: str) -> None:
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except Exception:  # noqa: BLE001
        pass


MODEL_DIR = Path(os.environ.get("STT_MODEL_DIR", "/opt/stt/models/parakeet-tdt-0.6b-v3-int8"))
HOST = os.environ.get("STT_HOST", "127.0.0.1")
PORT = int(os.environ.get("STT_PORT", "8765"))
LOG_FILE = Path(os.environ.get("STT_LOG_FILE", str(Path(__file__).resolve().parent.parent.parent / "logs" / "stt-server.log")))
SAMPLE_RATE = 16000
FEATURE_DIM = 80
NUM_THREADS = max(1, os.cpu_count() or 2)  # use all vCPUs (2 here); load is near-zero, no contention

# VAD adaptive asymmetric
VAD_WINDOW_MS = 30
VAD_NOISE_PERCENTILE = 20
VAD_ATTACK_FACTOR = 3.0   # fast attack (speech onset)
VAD_RELEASE_FACTOR = 1.5  # slow release (end of utterance)
VAD_MIN_SPEECH_MS = 200
VAD_END_MARGIN_MS = 150  # keep trailing speech tail (Parakeet returns empty if last word is cut)

# Long audio segmentation
SEGMENT_MAX_S = 30.0
SEGMENT_OVERLAP_S = 1.0
DEDUP_WORDS = 6

# Silence padding at the end
PAD_END_MS = 250

app = FastAPI(title="Jarvis STT (Parakeet)", version="1.0.0")

_recognizer = None
_whisper = None
_whisper_lock = threading.Lock()
_started_at = time.time()


def _load_recognizer():
    import sherpa_onnx

    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(MODEL_DIR / "encoder.int8.onnx"),
        decoder=str(MODEL_DIR / "decoder.int8.onnx"),
        joiner=str(MODEL_DIR / "joiner.int8.onnx"),
        tokens=str(MODEL_DIR / "tokens.txt"),
        num_threads=NUM_THREADS,
        sample_rate=SAMPLE_RATE,
        feature_dim=FEATURE_DIM,
        decoding_method="modified_beam_search",
        max_active_paths=4,
        modeling_unit="bpe",
        bpe_vocab=str(MODEL_DIR / "bpe_vocab.txt"),
        model_type="nemo_transducer",
        hotwords_file=str(MODEL_DIR / "hotwords.txt") if (MODEL_DIR / "hotwords.txt").exists() else "",
        hotwords_score=1.5,
    )



def _load_whisper():
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            from faster_whisper import WhisperModel

            _whisper = WhisperModel("small", device="cpu", compute_type="int8")
    return _whisper


def _rms(samples):
    return float(np.sqrt(np.mean(np.square(samples))))


def _vad_trim(samples, sr):
    """Adaptive asymmetric VAD: estimate noise floor, trim leading/trailing silence.

    Fast attack (speech onset) uses a higher threshold; slow release (end of
    utterance) uses a lower one so trailing words are not cut.
    """
    if len(samples) == 0:
        return samples
    win = max(1, int(sr * VAD_WINDOW_MS / 1000))
    n = len(samples) // win
    if n == 0:
        return samples
    frames = samples[: n * win].reshape(n, win)
    rms = np.sqrt(np.mean(np.square(frames), axis=1))
    noise = float(np.percentile(rms, VAD_NOISE_PERCENTILE))
    if noise <= 0:
        return samples
    attack = noise * VAD_ATTACK_FACTOR
    release = noise * VAD_RELEASE_FACTOR

    start = 0
    while start < n and rms[start] < attack:
        start += 1
    end = n
    while end > start and rms[end - 1] < release:
        end -= 1

    # Never cut the trailing speech tail: extend the end by a fixed margin so
    # the last word (often low-amplitude) is not trimmed away.
    end = min(n, end + int(sr * VAD_END_MARGIN_MS / 1000) // win)

    min_frames = max(1, int(sr * VAD_MIN_SPEECH_MS / 1000) // win)
    if end - start < min_frames:
        return samples
    return samples[start * win : end * win]


def _pad_end(samples, sr):
    pad = np.zeros(int(sr * PAD_END_MS / 1000), dtype=samples.dtype)
    return np.concatenate([samples, pad])


def _decode_parakeet(samples, sr):
    stream = _recognizer.create_stream()
    stream.accept_waveform(sr, samples)
    _recognizer.decode_stream(stream)
    return stream.result.text.strip()


def _split_long(samples, sr):
    """Split audio >30 s into segments with 1 s overlap."""
    max_len = int(sr * SEGMENT_MAX_S)
    overlap = int(sr * SEGMENT_OVERLAP_S)
    if len(samples) <= max_len:
        return [samples]
    segs = []
    start = 0
    while start < len(samples):
        end = min(start + max_len, len(samples))
        segs.append(samples[start:end])
        if end >= len(samples):
            break
        start = end - overlap
    return segs


def _dedup_join(parts):
    """Join transcribed segments, deduplicating on DEDUP_WORDS words at the join."""
    if not parts:
        return ""
    result = parts[0]
    for part in parts[1:]:
        words = part.split()
        if not words:
            continue
        tail = result.split()
        # Find the longest suffix of `result` that matches the prefix of `part`.
        n = min(DEDUP_WORDS, len(tail), len(words))
        overlap = 0
        for k in range(n, 0, -1):
            if tail[-k:] == words[:k]:
                overlap = k
                break
        if overlap:
            result = " ".join(tail[:-overlap] + words)
        else:
            result = result + " " + part
    return result



def _whisper_transcribe(samples, sr, forced_lang=None):
    model = _load_whisper()
    kwargs = {"vad_filter": True}
    if forced_lang:
        kwargs["language"] = forced_lang
    segments, info = model.transcribe(samples, **kwargs)
    text = " ".join(s.text for s in segments).strip()
    lang = getattr(info, "language", None) or forced_lang
    return text, lang


def _transcribe_audio(samples, sr):
    """Full pipeline. Returns (text, engine, language).

    Parakeet first, always. If Parakeet fails or returns empty, faster-whisper
    small int8 is used with auto language detection. The language returned to
    Jarvis is produced by the caller (transcribe.py -> detect_language.py) on
    the transcribed text.
    """
    samples = _vad_trim(samples, sr)
    if len(samples) == 0:
        return "", "parakeet", None

    # Parakeet first, always.
    padded = _pad_end(samples, sr)
    parts = []
    for seg in _split_long(padded, sr):
        parts.append(_decode_parakeet(seg, sr))
    text = _dedup_join(parts)

    # Sanity gate: Parakeet can return a short fragment for a long clip
    # (missed speech regions). Accept it only if density is plausible
    # (~>=1 word/s); otherwise fall back to Whisper on the full audio.
    dur_s = max(len(samples) / float(sr), 1e-6)
    words = len(text.split())
    if text and words >= max(1, dur_s * 1.0):
        return text, "parakeet", None

    # Parakeet failed, empty, or suspiciously sparse -> whisper fallback
    # (auto language detection).
    text, lang = _whisper_transcribe(samples, sr)
    return text, "whisper", lang


@app.on_event("startup")
def _startup():
    global _recognizer
    t0 = time.time()
    _recognizer = _load_recognizer()
    print(f"[stt_server] Parakeet loaded in {time.time() - t0:.2f}s", flush=True)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model_loaded": _recognizer is not None,
        "engine": "parakeet-tdt-0.6b-v3-int8",
        "uptime_s": round(time.time() - _started_at, 1),
    }


@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...)):
    if _recognizer is None:
        raise HTTPException(status_code=503, detail="model not loaded")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="empty file")
    try:
        samples, sr = sf.read(io.BytesIO(raw), dtype="float32")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"cannot decode audio: {e}")
    if sr != SAMPLE_RATE:
        raise HTTPException(status_code=400, detail=f"sample rate must be {SAMPLE_RATE}, got {sr}")
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    samples = np.ascontiguousarray(samples, dtype=np.float32)

    t0 = time.time()
    text, engine, lang = _transcribe_audio(samples, SAMPLE_RATE)
    latency = round(time.time() - t0, 3)
    _log(f"transcribe engine={engine} lang={lang} duration_s={round(len(samples) / SAMPLE_RATE, 2)} latency_s={latency}")
    return {
        "text": text,
        "engine": engine,
        "language": lang,
        "duration_s": round(len(samples) / SAMPLE_RATE, 2),
        "latency_s": latency,
    }


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
