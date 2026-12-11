# -*- coding: utf-8 -*-
"""Sentence classifier for the quality watcher (0 token, local).

Reuses the already-cached local bekko embedding model
(`hotchpotch/bekko-embedding-v1-a8m`) via `intent_detector._embed`. Each sentence is embedded once and matched
by cosine similarity against per-category reference sentences.

Output per sentence: {category, score, needs_llm}.

Decision rules (spec §15.6):
  - best cosine >= CONFIRM_THRESHOLD (0.60) -> assign best category.
  - best cosine >= SLOPPY_THRESHOLD (0.45)  -> candidate, but low confidence ->
    `needs-llm: true` so the daily quality sub-agent decides.
  - otherwise -> `neutral` (no watcher category; not recorded).

`needs_llm` sentences are the ONLY ones that consume LLM tokens (in the daily
batch). Everything else is fully local.
"""
import os
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent / "intake"))
sys.path.insert(0, str(BASE))

from taxonomy import CATEGORY_REFS  # noqa: E402

CONFIRM_THRESHOLD = 0.60
SLOPPY_THRESHOLD = 0.45

_REF_EMBS = None


def _ref_embeddings():
    """Lazily cache reference embeddings (category -> normalized matrix)."""
    global _REF_EMBS
    if _REF_EMBS is not None:
        return _REF_EMBS
    from intent_detector import _embed

    matrix = {}
    texts = []
    index = []
    for cat, refs in CATEGORY_REFS.items():
        for r in refs:
            index.append(cat)
            texts.append(r)
    embs = _embed(texts) if texts else np.zeros((0, 384), dtype=np.float32)
    for i, cat in enumerate(index):
        matrix.setdefault(cat, []).append(embs[i])
    _REF_EMBS = {cat: np.vstack(rows) for cat, rows in matrix.items()}
    return _REF_EMBS


def classify(sentences):
    """Classify a list of sentences.

    Returns list of dicts: {sentence, category, score, needs_llm}.
    """
    if not sentences:
        return []
    from intent_detector import _embed

    refs = _ref_embeddings()
    embs = _embed(sentences)
    keys = list(refs.keys())
    cols = np.vstack([refs[k] for k in keys])  # (n_refs, d)
    cat_index = []
    for k in keys:
        cat_index += [k] * len(refs[k])
    # (n_sent, n_refs)
    sims = embs @ cols.T

    out = []
    for i, sent in enumerate(sentences):
        best = float(sims[i].max())
        best_cat = cat_index[int(sims[i].argmax())] if best >= SLOPPY_THRESHOLD else "neutral"
        needs_llm = SLOPPY_THRESHOLD <= best < CONFIRM_THRESHOLD
        out.append({
            "sentence": sent,
            "category": best_cat,
            "score": round(best, 4),
            "needs_llm": needs_llm,
        })
    return out


def main():
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Classify watcher sentences (local).")
    ap.add_argument("--text", help="Text to split+classify (single string).")
    ap.add_argument("--sentences", nargs="*", help="Pre-split sentences.")
    ap.add_argument("--json", action="store_true", help="Emit JSON.")
    args = ap.parse_args()

    from detectors import split_sentences

    sents = args.sentences or (split_sentences(args.text) if args.text else [])
    results = classify(sents)
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    else:
        for r in results:
            tag = "LLM?" if r["needs_llm"] else "   "
            print(f"{tag} {r['category']:22s} {r['score']:.3f}  {r['sentence']}")


if __name__ == "__main__":
    main()
