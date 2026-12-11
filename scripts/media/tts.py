#!/usr/bin/env python3
"""Local speech synthesis via Piper (open source, no LLM/API call)."""

import sys
import os
import wave
import subprocess
import re
from pathlib import Path
from piper import PiperVoice

WORKSPACE = Path(__file__).resolve().parent.parent.parent
VOICE_DIR = WORKSPACE / "assets" / "piper-voices"

# Language -> Piper model mapping (MALE voices, Jarvis consistency)
LANG_VOICE = {
    "fr":  "fr_FR-tom-medium",
    "en":  "en_US-ryan-medium",   # en-US requested
    "pt":  "pt_BR-cadu-medium",    # pt-BR requested
    "es":  "es_ES-davefx-medium",
    "zh":  "zh_CN-chaowen-medium",   # mandarin/chinese
    "de":  "de_DE-pavoque-low",
    "ru":  "ru_RU-ruslan-medium",
}
DEFAULT_LANG = "en"


def resolve_language(lang_code):
    """Return the matching Piper voice code, attempt a download if absent."""
    code = lang_code.lower().split("-")[0]  # "pt-BR" -> "pt"
    voice = LANG_VOICE.get(code)
    if voice:
        onnx = VOICE_DIR / f"{voice}.onnx"
        if onnx.exists():
            return voice
        # known voice but not yet downloaded -> try
        try:
            from piper.download_voices import download_voice
            download_voice(voice, VOICE_DIR)
            return voice
        except Exception as e:
            print(f"[TTS] Download of {voice} failed: {e}", file=sys.stderr)
            return None
    return None



def clean_for_speech(text):
    """Strip WhatsApp/Markdown formatting so the voice reads natural prose.

    Piper phonemizes the raw string (espeak-ng), so markup characters like
    WhatsApp's *bold* asterisks would be spoken literally. Convert the
    formatted digest text into plain spoken sentences first.
    """
    # Fenced code blocks: drop entirely (never useful aloud)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    # Links [label](url) -> label ; bare URLs dropped
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    # Headers, blockquotes, list bullets at line start
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^\s{0,3}>\s?", "", text)
    text = re.sub(r"(?m)^\s{0,3}[-*•+]\s+", "", text)
    # Inline emphasis: *bold*, _italic_, ~strike~, `code`
    text = re.sub(r"\*([^*\n]+)\*", r"\1", text)
    text = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", text)
    text = re.sub(r"~~([^~\n]+)~~", r"\1", text)
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    # Any leftover markup characters and collapsed whitespace
    text = re.sub(r"[*_~`#>|]", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()

def synthesize(text, lang, out_path):
    base = resolve_language(lang)
    if not base:
        print(f"[TTS] Language '{lang}' unavailable, falling back to English.", file=sys.stderr)
        base = resolve_language(DEFAULT_LANG)
    if not base:
        sys.exit("No voice available")

    onnx = VOICE_DIR / f"{base}.onnx"
    voice = PiperVoice.load(str(onnx))
    text = clean_for_speech(text)

    # Generate a WAV, then convert to OGG (WhatsApp format)
    ogg_path = Path(out_path)
    ogg_path.parent.mkdir(parents=True, exist_ok=True)
    wav_path = ogg_path.with_suffix(".wav")
    with wave.open(str(wav_path), "wb") as wav_file:
        voice.synthesize_wav(text, wav_file)

    subprocess.run(["ffmpeg", "-y", "-i", str(wav_path), "-c:a", "libopus", str(ogg_path)],
                   check=True, capture_output=True)
    os.remove(wav_path)
    print("[TTS] OK", file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) < 4:
        print("Usage: python3 tts.py <text> <lang> <out_path.ogg>", file=sys.stderr)
        sys.exit(1)
    text = sys.argv[1]
    lang = sys.argv[2]
    out = sys.argv[3]
    if not text:
        sys.exit("Empty text")
    synthesize(text, lang, out)
