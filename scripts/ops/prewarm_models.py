#!/usr/bin/env python3
"""Pre-warm local models into RAM to eliminate cold-start latency.

Loads the models Jarvis uses most often into resident memory at boot (or on
demand). Skips models that would exceed the RAM budget. Logs what is loaded
and what is skipped.

Usage:
    python3 prewarm_models.py [--check-only]
"""
import argparse
import os
import sys
import time

WORKSPACE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HF_HOME = os.path.join(WORKSPACE, "models", "hf")
os.environ.setdefault("HF_HOME", HF_HOME)

RAM_BUDGET_MB = 1500  # max total pre-warm footprint

# (name, loader_fn_name, approx_size_mb, priority)
# NOTE: embeddinggemma is loaded by the OpenClaw gateway process itself
# (semantic search runtime, ~1.65 GB RSS including the GGUF mmap). Do NOT duplicate.
# Pre-warm only covers models used by Python sidecar scripts.
MODELS = [
    ("docling-layout-heron", "load_docling", 550, 1),
    ("faster-whisper-small-int8", "load_whisper", 420, 2),
]

_loaded = {}
_skipped = []

def available_ram_mb():
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    return 0

def load_docling():
    from docling.document_converter import DocumentConverter
    return DocumentConverter()

def load_whisper():
    from faster_whisper import WhisperModel
    return WhisperModel("small", device="cpu", compute_type="int8",
                        download_root=HF_HOME)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-only", action="store_true")
    args = ap.parse_args()

    avail = available_ram_mb()
    print(f"RAM available: {avail} MB, budget: {RAM_BUDGET_MB} MB")
    total = 0
    for name, fn, size, prio in sorted(MODELS, key=lambda x: x[3]):
        if total + size > RAM_BUDGET_MB or total + size > avail:
            _skipped.append((name, size, f"RAM budget ({total}+{size} > {min(RAM_BUDGET_MB, avail)})"))
            continue
        if args.check_only:
            print(f"  would load: {name} (~{size} MB)")
            total += size
            continue
        t0 = time.time()
        try:
            _loaded[name] = globals()[fn]()
            dt = time.time() - t0
            total += size
            print(f"  loaded: {name} (~{size} MB) in {dt:.1f}s")
        except Exception as e:
            _skipped.append((name, size, str(e)[:80]))
            print(f"  FAILED: {name}: {e}", file=sys.stderr)
    for name, size, reason in _skipped:
        print(f"  skipped: {name} (~{size} MB) — {reason}")
    print(f"Total pre-warmed: ~{total} MB")

if __name__ == "__main__":
    main()
