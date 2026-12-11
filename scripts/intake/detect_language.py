#!/usr/bin/env python3
"""Detect the language of a (often short) user message, to help the root agent
mirror the user's language instead of falling back to the default one.

Primary engine: fastText lid.176 (assets/models/lid.176.ftz) — best on
short/informal text and robust to mixed-language pastes (e.g. French text
with English flight data). langdetect was removed (2026-10-05): it added
~98% of the detection latency (7.4ms -> 0.13ms per message) and mis-detected
fr as pt/es when flight/passenger data in another language was pasted into
French text.

Secondary engine: Lingua (lingua-language-detector) — used ONLY when fastText
is statistically uncertain (probability < 0.80 or no whitelisted candidate).
Lingua is a different algorithm (rules + Naive Bayes n-gram 1-5) and is the
most accurate detector on short text, so it resolves the ambiguous cases
(e.g. OCR of a Portuguese health card where fastText leans es at ~0.5-0.6).

For very short words (1-3 chars) fastText is unreliable or returns nothing,
so a small curated dictionary is consulted first (2026-10-19). This covers
common yes/no/greeting words without regressing the mixed-language case.

Rules:
- Candidates are filtered to LANG_WHITELIST and renormalized.
- "reliable" is false when probability < 0.80 or the text is too short.
- Lingua is only invoked when fastText is not reliable.

Prints ONE JSON line to stdout:
    {"language": "pt", "probability": 0.97, "reliable": true,
     "candidates": [...], "engines": {"fasttext": "pt", "lingua": null, "shortword": null}}

Always exits 0 (fail-open) unless the usage is wrong (exit 1).
"""

import json
import sys
from pathlib import Path

MIN_PROBABILITY = 0.80
MIN_CHARS = 4
MODEL_PATH = Path(__file__).resolve().parent.parent.parent / "assets" / "models" / "lid.176.ftz"

LANG_WHITELIST = [
    "fr", "en", "pt", "es", "it", "de", "nl", "sv", "da", "no", "fi",
    "pl", "ru", "uk", "cs", "sk", "ro", "hu", "el", "tr", "ar", "he",
    "fa", "hi", "id", "vi", "th", "ja", "ko", "zh", "zh-cn", "zh-tw",
]

# Curated short-word dictionary for 1-3 char tokens where fastText is
# unreliable or returns nothing. Keys are lowercase, accents preserved.
# Values are (lang, probability) pairs; probability is a heuristic confidence
# used only for the `reliable` flag, not a real model score.
SHORT_WORD_LANG = {
    "oui": ("fr", 0.99),
    "non": ("fr", 0.99),
    "ok": ("fr", 0.80),
    "sim": ("pt", 0.99),
    "olá": ("pt", 0.99),
    "ola": ("pt", 0.99),
    "hola": ("es", 0.99),
    "sí": ("es", 0.99),
    "si": ("fr", 0.80),
    "no": ("en", 0.80),
    "yes": ("en", 0.99),
    "yeah": ("en", 0.99),
    "yep": ("en", 0.99),
    "não": ("pt", 0.99),
    "nao": ("pt", 0.99),
    "bom": ("pt", 0.80),
    "dia": ("pt", 0.80),
    "tudo": ("pt", 0.99),
    "bem": ("pt", 0.99),
    "merci": ("fr", 0.99),
    "salut": ("fr", 0.80),
    "bonjour": ("fr", 0.99),
    "hello": ("en", 0.99),
    "thanks": ("en", 0.99),
    "gracias": ("es", 0.99),
    "obrigado": ("pt", 0.99),
    "obrigada": ("pt", 0.99),
    "valeu": ("pt", 0.99),
    "vale": ("pt", 0.80),
    "d'accord": ("fr", 0.99),
    "daccord": ("fr", 0.99),
    "parfait": ("fr", 0.99),
    "c'est bon": ("fr", 0.99),
    "cest bon": ("fr", 0.99),
    "je suis d'accord": ("fr", 0.99),
    "je suis daccord": ("fr", 0.99),
    "tudo bem": ("pt", 0.99),
    "bom dia": ("pt", 0.99),
    "boa noite": ("pt", 0.99),
    "boa tarde": ("pt", 0.99),
    "good morning": ("en", 0.99),
    "good afternoon": ("en", 0.99),
    "good evening": ("en", 0.99),
    "buenos días": ("es", 0.99),
    "buenos dias": ("es", 0.99),
    "buenas tardes": ("es", 0.99),
    "buenas noches": ("es", 0.99),
}

FT_MODEL = None
LINGUA_DETECTOR = None


def ft_predict(text, k=3):
    """fastText top-(k) predictions as [(lang, prob)], numpy-2 safe."""
    global FT_MODEL
    if not MODEL_PATH.exists():
        return []
    try:
        if FT_MODEL is None:
            import fasttext
            fasttext.FastText.eprint = lambda *a, **k: None  # silence load_model warning
            FT_MODEL = fasttext.load_model(str(MODEL_PATH))
        pairs = FT_MODEL.f.predict(text.replace("\n", " ").strip(), k, 0.0, "")
        return [(lang.replace("__label__", ""), float(prob)) for prob, lang in pairs]
    except Exception as e:
        print(f"[detect_language] fastText unavailable: {e}", file=sys.stderr)
        return []


def lingua_predict(text):
    """Lingua top-1 prediction as (lang, prob) or (None, None).

    Lazy-loaded: the detector is only built when fastText is uncertain, so the
    common reliable path never pays Lingua's model-build cost.
    """
    global LINGUA_DETECTOR
    try:
        if LINGUA_DETECTOR is None:
            from lingua import LanguageDetectorBuilder
            LINGUA_DETECTOR = LanguageDetectorBuilder.from_all_languages().build()
        lang = LINGUA_DETECTOR.detect_language_of(text)
        if lang is None:
            return None, None
        code = getattr(lang.iso_code_639_1, "name", None)
        if not code:
            return None, None
        code = code.lower()
        if code not in LANG_WHITELIST:
            return None, None
        conf = LINGUA_DETECTOR.compute_language_confidence_values(text)
        prob = None
        for c in conf:
            if c.language == lang:
                prob = c.value
                break
        return code, (float(prob) if prob is not None else None)
    except Exception as e:
        print(f"[detect_language] Lingua unavailable: {e}", file=sys.stderr)
        return None, None


def _top(kept):
    if not kept:
        return None, None
    total = sum(p for _, p in kept) or 1.0
    lang, prob = max(kept, key=lambda c: c[1])
    return lang, prob / total


def _shortword_lang(text):
    """Return (lang, prob) from the curated dictionary, or (None, None)."""
    key = text.strip().lower()
    if key in SHORT_WORD_LANG:
        return SHORT_WORD_LANG[key]
    return None, None


def detect_language(text):
    text = (text or "").strip()
    result = {
        "language": None,
        "probability": None,
        "reliable": False,
        "candidates": [],
        "engines": {"fasttext": None, "lingua": None, "shortword": None},
    }

    # Short-word dictionary first (fastText is unreliable on 1-3 char tokens).
    # Checked BEFORE the MIN_CHARS gate so very short words still resolve.
    sw_lang, sw_prob = _shortword_lang(text)
    if sw_lang:
        result["language"] = sw_lang
        result["probability"] = round(sw_prob, 4)
        result["reliable"] = sw_prob >= MIN_PROBABILITY
        result["candidates"] = [[sw_lang, round(sw_prob, 4)]]
        result["engines"]["shortword"] = sw_lang
        return result

    if len(text) < MIN_CHARS:
        return result

    ft = ft_predict(text)

    # Filter fastText to the whitelist, renormalize within itself.
    ft_kept = [(l, p) for l, p in ft if l in LANG_WHITELIST]
    ft_lang, ft_prob = _top(ft_kept)
    result["engines"]["fasttext"] = ft_lang

    if ft_lang is None:
        # No whitelisted fastText candidate: fall back to Lingua.
        lg_lang, lg_prob = lingua_predict(text)
        result["engines"]["lingua"] = lg_lang
        if lg_lang is None:
            return result
        result["language"] = lg_lang
        result["probability"] = round(lg_prob, 4) if lg_prob is not None else None
        result["reliable"] = lg_prob is not None and lg_prob >= MIN_PROBABILITY
        result["candidates"] = [[lg_lang, round(lg_prob, 4)]] if lg_prob is not None else [[lg_lang, None]]
        return result

    result["language"] = ft_lang
    result["probability"] = round(ft_prob, 4)
    result["reliable"] = ft_prob >= MIN_PROBABILITY
    top = sorted(ft_kept, key=lambda c: c[1], reverse=True)
    result["candidates"] = [[l, round(p, 4)] for l, p in top[:3]]

    # Statistical doubt: fastText is uncertain, so ask Lingua to arbitrate.
    if not result["reliable"]:
        lg_lang, lg_prob = lingua_predict(text)
        result["engines"]["lingua"] = lg_lang
        if lg_lang is not None:
            result["language"] = lg_lang
            result["probability"] = round(lg_prob, 4) if lg_prob is not None else None
            result["reliable"] = lg_prob is not None and lg_prob >= MIN_PROBABILITY
            result["candidates"] = [[lg_lang, round(lg_prob, 4)]] if lg_prob is not None else [[lg_lang, None]]
    return result


if __name__ == "__main__":
    if len(sys.argv) > 1:
        text = " ".join(sys.argv[1:])
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        print("Usage: python3 detect_language.py \"<message text>\" (or pipe text via stdin)", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(detect_language(text), ensure_ascii=False))
