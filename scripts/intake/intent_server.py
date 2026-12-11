#!/usr/bin/env python3
"""Jarvis local language-intent server (bekko embedding via PyTorch).

100% local, no network access at runtime. The embedding model is loaded ONCE at
startup and stays resident in RAM; every request reuses it (no cold start).

The server exposes the intent_detector.detect_intent() contract:
  - impose   -> all future replies in the target language (state change).
  - revert   -> lift a previously imposed language (state change).
  - one_shot -> reply in the target language for THIS message only (NO state
                change; passed to Jarvis in context).
  - neutral  -> no language intention.

Endpoints:
  GET  /health   -> {"status": "ok", "model_loaded": true, ...}
  POST /detect   -> JSON {"text": "..."} -> {"intent": ..., "language": ...,
                                              "confidence": ...}
"""
import os
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException

from intent_detector import detect_intent, _get_model, _embed, MODEL_NAME


def _log(line: str) -> None:
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except Exception:  # noqa: BLE001
        pass


HOST = os.environ.get("INTENT_HOST", "127.0.0.1")
PORT = int(os.environ.get("INTENT_PORT", "8766"))
LOG_FILE = Path(os.environ.get("INTENT_LOG_FILE", str(Path(__file__).resolve().parent.parent.parent / "logs" / "intent-server.log")))

app = FastAPI(title="Jarvis Language-Intent Detector", version="1.0.0")

_model_loaded = False
_started_at = time.time()
_lock = threading.Lock()


@app.on_event("startup")
def _startup():
    global _model_loaded
    t0 = time.time()
    _get_model()  # load the embedding model into RAM once
    _model_loaded = True
    print(f"[intent_server] {MODEL_NAME} loaded in {time.time() - t0:.2f}s", flush=True)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model_loaded": _model_loaded,
        "model": MODEL_NAME,
        "uptime_s": round(time.time() - _started_at, 1),
    }


@app.post("/detect")
async def detect(payload: dict):
    if not _model_loaded:
        raise HTTPException(status_code=503, detail="model not loaded")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="'text' (non-empty string) is required")
    t0 = time.time()
    intent, language, confidence = detect_intent(text)
    latency_ms = round((time.time() - t0) * 1000, 2)
    _log(f"detect intent={intent} language={language} conf={confidence} latency_ms={latency_ms}")
    return {
        "intent": intent,
        "language": language,
        "confidence": confidence,
        "latency_ms": latency_ms,
    }


@app.post("/embed")
async def embed(payload: dict):
    if not _model_loaded:
        raise HTTPException(status_code=503, detail="model not loaded")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="'text' (non-empty string) is required")
    with _lock:
        vec = _embed([text[:512]])[0]
    return {"vec": [round(float(x), 5) for x in vec]}


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
