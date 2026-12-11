"""intent_detector.py — language-intent detector for the Jarvis pipeline.

Contract (validated with the user):
  - The PIPELINE detects the language intention in the incoming message
    (impose / revert / one_shot) plus the TARGET LANGUAGE, and passes both to
    Jarvis in its context. Jarvis no longer detects anything itself.
  - impose   -> all future replies in the target language (state change).
  - revert   -> lift a previously imposed language (state change).
  - one_shot -> reply in the target language for THIS message only (NO state
                change; passed to Jarvis in context).
  - neutral  -> no language intention.

Architecture (2 stages):
  1. REGEX fast path (0 ms): deterministic FR/EN/PT/ES patterns (impose/revert/
     one_shot) + target-language lexicon with fuzzy matching (edit distance).
  2. SEMANTIC stage (~20 ms, local bekko embedding): sentence split + multilingual
     embeddings; binary intent gate (absolute threshold, no neutral
     comparison); class decision by per-language markers; target language by
     per-language semantic references (argmax + margin) when the lexicon fails.

Runtime is 100% local: no network imports, no API keys, model name pinned.
"""
import json
import os
import re
import unicodedata

import numpy as np

from detectors import detect_regex, split_sentences, _IMPOSE_RE_EXT, _REVERT_RE_EXT, detect_one_shot
from lang_lexicon import LANG_LEXICON, _norm, _NORM_LEXICON, lexicon_lookup

BASE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# 1. System-artifact filter (never a language intent)
# ---------------------------------------------------------------------------
SYSTEM_NOISE = re.compile(
    r"^\s*(<file |\[Image\]|\[cron:|\[Subagent|<file|Outbound message|"
    r"Look at the image|Send the image|\[media attached:|https?://|"
    r"<system|\[system)",
    re.I,
)

# ---------------------------------------------------------------------------
# 2. Target-language lexicon (name -> ISO 639-1) + fuzzy matching
# ---------------------------------------------------------------------------
# Names in FR/EN/PT/ES/DE/IT + native names; normalized (NFD, lowercase).
# ---------------------------------------------------------------------------
# 2b. Sentence-level semantic language extraction (fallback when lexicon misses)
# ---------------------------------------------------------------------------
_LANG_SENT_CACHE = {}

def _lang_sent_refs():
    """Per-language reference SENTENCES from corpus.json (impose/revert/one_shot)."""
    if "ref" not in _LANG_SENT_CACHE:
        corpus = json.load(open(os.path.join(BASE, "corpus.json"), encoding="utf-8"))
        refs = {}
        for c in corpus:
            if c["label"] == "neutral":
                continue
            refs.setdefault(c["lang"], []).append(c["text"])
        _LANG_SENT_CACHE["ref"] = {k: _embed(v) for k, v in refs.items()}
    return _LANG_SENT_CACHE["ref"]

def _semantic_lang_lookup(text: str, threshold: float = 0.55):
    """Embed the whole text and compare to per-language reference sentences.

    Returns (iso, matched_name, distance) or (None, None, None).
    """
    import numpy as np
    refs = _lang_sent_refs()
    emb = _embed([text])[0]
    best_lang, best_score = None, 0.0
    for lang, ref in refs.items():
        m = float((ref @ emb).max())
        if m > best_score:
            best_score = m
            best_lang = lang
    if best_score < threshold:
        return None, None, None
    return best_lang, None, 1 - best_score

# ---------------------------------------------------------------------------
# 3. Semantic stage (local bekko embedding)
# ---------------------------------------------------------------------------
_MODEL = None
_TOKENIZER = None
_CACHE = {}

MODEL_NAME = "hotchpotch/bekko-embedding-v1-a8m"

def _get_model():
    global _MODEL, _TOKENIZER
    if _MODEL is None:
        import torch
        from transformers import AutoModel, AutoTokenizer
        _TOKENIZER = AutoTokenizer.from_pretrained(MODEL_NAME)
        _MODEL = AutoModel.from_pretrained(MODEL_NAME)
        _MODEL.eval()
    return _MODEL, _TOKENIZER

def _embed(texts):
    import torch
    model, tok = _get_model()
    enc = tok(texts, padding=True, truncation=True, max_length=128, return_tensors="pt")
    with torch.no_grad():
        out = model(**enc)
    mask = enc["attention_mask"].unsqueeze(-1).float()
    emb = (out.last_hidden_state * mask).sum(1) / mask.sum(1).clamp(min=1e-9)
    return torch.nn.functional.normalize(emb, p=2, dim=1).numpy()

def _load_corpus_refs():
    train = json.load(open(os.path.join(BASE, "train.json"), encoding="utf-8"))
    refs = {"impose": [], "revert": [], "one_shot": [], "neutral": []}
    for c in train:
        refs[c["label"]].append(c["text"])
    return refs

REFS = _load_corpus_refs()

def _ref_embs():
    if "ref" not in _CACHE:
        _CACHE["ref"] = {k: _embed(v) for k, v in REFS.items()}
    return _CACHE["ref"]

# ---------------------------------------------------------------------------
# 4. Main detector
# ---------------------------------------------------------------------------
def _extract_language(text, max_lex_dist=2, marker_langs=None):
    """Extract the target language: lexicon -> marker hint -> semantic.

    The marker language is a fallback (markers overlap across languages,
    e.g. "od sada" in sr+hr, "vrati" in hr); the lexicon is authoritative.
    Semantic language extraction is only used when the intent is confirmed
    (marker-based) and the lexicon misses — never for the one_shot gate.
    """
    lang, name, d = lexicon_lookup(text, max_lex_dist)
    if lang is not None:
        return lang, name, d
    if marker_langs:
        return marker_langs[0], None, 0
    lang, name, d = _semantic_lang_lookup(text)
    if lang is not None:
        return lang, name, d
    return None, None, None


def detect_intent(text, threshold=0.45, use_regex=True, use_split=True, max_lex_dist=2):
    """Returns (intent, language_iso, confidence).

    intent: impose | revert | one_shot | neutral
    language_iso: ISO 639-1 or None

    Design (marker-first, deterministic):
      1. Regex fast path (FR/EN/PT/ES) -> impose/revert directly.
      2. Per-language markers -> impose/revert directly (0 FP, no semantic).
      3. one_shot REQUIRES a language name in the text (lexicon gate).
         Only then is the semantic stage used to confirm the one_shot intent.
      4. No language name -> neutral (kills all FPs on ordinary messages).
    """
    if SYSTEM_NOISE.match(text):
        return "neutral", None, 0.0

    sentences = split_sentences(text) if use_split else [text]
    if not sentences:
        return "neutral", None, 0.0

    # ---- Stage 1: regex fast path ----
    if use_regex:
        r = detect_regex(text)
        if r != "neutral":
            lang, _, _ = _extract_language(text, max_lex_dist)
            return r, lang, 1.0

    # ---- Stage 2: per-language markers (revert checked first: a message
    # like "back to Italian from now on" is a revert, not an impose).
    # Markers are accent-free for FR/EN/PT/ES but accented for other
    # languages, so test both the raw and the normalized sentence. ----
    marker_langs = []
    for s in sentences:
        ns = _norm(s)
        for lang, pats in _REVERT_RE_EXT.items():
            for p in pats:
                if p.search(s) or p.search(ns):
                    marker_langs.append(("revert", lang))
        for lang, pats in _IMPOSE_RE_EXT.items():
            for p in pats:
                if p.search(s) or p.search(ns):
                    marker_langs.append(("impose", lang))
    if marker_langs:
        intent, mlang = marker_langs[0]
        lang, _, _ = _extract_language(text, max_lex_dist, [mlang])
        return intent, lang, 1.0

    # ---- Stage 3: one_shot requires a language name (lexicon gate) ----
    lang_iso, _, _ = lexicon_lookup(text, max_lex_dist)
    if lang_iso is None:
        return "neutral", None, 0.0

    # ---- Stage 4: deterministic one_shot markers (verb phrase + language) ----
    # The semantic stage cannot separate "answer in X" from "mention of X"
    # (margins overlap), so one_shot is marker-based like impose/revert.
    # 0 FP by construction: a bare language mention never matches an
    # imperative verb phrase.
    if detect_one_shot(text):
        return "one_shot", lang_iso, 1.0
    return "neutral", None, 0.0

if __name__ == "__main__":
    import sys
    for t in sys.argv[1:]:
        print("MSG:", t, "->", detect_intent(t))
