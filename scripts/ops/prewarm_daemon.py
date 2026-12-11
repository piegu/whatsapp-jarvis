#!/usr/bin/env python3
"""Pre-warm daemon: loads local models into RAM and holds them resident.

Runs as a systemd user service. Loads Docling + faster-whisper-small at startup
and keeps them in memory so Jarvis never hits a cold-start download/load.
"""
import os, sys, time, signal

WORKSPACE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HF_HOME = os.path.join(WORKSPACE, "models", "hf")
os.environ.setdefault("HF_HOME", HF_HOME)

running = True
def stop(sig, frame):
    global running; running = False
signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)

def main():
    print("prewarm-daemon: loading models...", flush=True)
    from docling.document_converter import DocumentConverter
    from faster_whisper import WhisperModel
    t0 = time.time()
    docling = DocumentConverter()
    print(f"prewarm-daemon: docling loaded in {time.time()-t0:.1f}s", flush=True)
    t0 = time.time()
    whisper = WhisperModel("small", device="cpu", compute_type="int8", download_root=HF_HOME)
    print(f"prewarm-daemon: whisper loaded in {time.time()-t0:.1f}s", flush=True)
    print("prewarm-daemon: models resident, idling", flush=True)
    while running:
        time.sleep(30)
    print("prewarm-daemon: shutting down", flush=True)

if __name__ == "__main__":
    main()
