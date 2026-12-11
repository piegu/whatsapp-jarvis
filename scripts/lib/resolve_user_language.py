#!/usr/bin/env python3
"""Resolve the user's languages (default + reply) without any LLM call (0 tokens).

Single source of truth for the user's language across the whole system. Reads
only local files and applies a deterministic priority — never calls a model,
never costs tokens.

This script is a READER of logs/language-state.json (whose single WRITER is
update_language_state.py). It never writes the json.

Two outputs:
  - user_default_language: the user's default language, from USER.md (profile).
  - reply_language:        the language in which to produce a reply, following
                           the validated priority:
                           explicit-all-next > message language > user default >
                           system default (instance.json -> system_default_language).

Usage:
    python3 resolve_user_language.py
    python3 resolve_user_language.py --json    (same, explicit)

Output (JSON, the only stdout):
    {
      "user_default_language": "fr",
      "system_default_language": "en",
      "reply_language": "fr",
      "source": "default" | "message" | "all_next",
      "reply_language_to_all_next_messages_state": {...} | null
    }
"""

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent.parent
USER_MD = WORKSPACE / "USER.md"
INSTANCE_JSON = WORKSPACE / "instance.json"
STATE_FILE = WORKSPACE / "logs" / "language-state.json"

STATE_TTL_MS = 24 * 3600 * 1000  # an all-next request expires after 24h

# Map a USER.md language label to an ISO 639-1 code.
LANGUAGE_LABELS = {
    "french": "fr", "français": "fr", "francais": "fr", "fr": "fr",
    "english": "en", "anglais": "en", "en": "en",
    "portuguese": "pt", "portugais": "pt", "portugues": "pt", "pt": "pt",
    "spanish": "es", "espagnol": "es", "español": "es", "es": "es",
    "german": "de", "allemand": "de", "de": "de",
    "italian": "it", "italien": "it", "it": "it",
    "dutch": "nl", "néerlandais": "nl", "neerlandais": "nl", "nl": "nl",
    "japanese": "ja", "japonais": "ja", "ja": "ja",
    "chinese": "zh", "chinois": "zh", "zh": "zh",
    "arabic": "ar", "arabe": "ar", "ar": "ar",
    "korean": "ko", "coréen": "ko", "coreen": "ko", "ko": "ko",
    "russian": "ru", "russe": "ru", "ru": "ru",
}


def read_default_language():
    """Read the system default language from instance.json (fallback 'en')."""
    try:
        data = json.loads(INSTANCE_JSON.read_text(encoding="utf-8"))
        val = str(data.get("system_default_language", "")).strip().lower()
        if re.fullmatch(r"[a-z]{2,3}", val):
            return val
    except Exception:
        pass
    return "en"


DEFAULT_LANGUAGE = read_default_language()


def read_instance_user_default():
    """Read user_default_language from instance.json (preferred source)."""
    try:
        data = json.loads(INSTANCE_JSON.read_text(encoding="utf-8"))
        val = str(data.get("user_default_language", "")).strip().lower()
        if re.fullmatch(r"[a-z]{2,3}", val):
            return val
    except Exception:
        pass
    return ""


def read_user_default():
    """Read the user's default language (instance.json first, USER.md fallback)."""
    inst = read_instance_user_default()
    if inst:
        return inst
    try:
        text = USER_MD.read_text(encoding="utf-8")
    except Exception:
        return DEFAULT_LANGUAGE
    pattern = re.compile(
        r"^\s*(?:[-*+]\s+|\d+\.\s+)?language\s*:\s*(.+?)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    m = pattern.search(text)
    if not m:
        return DEFAULT_LANGUAGE
    # Value may carry appended context ("French (default); WhatsApp: ...").
    # Split at the first separator, then strip parentheses, before mapping.
    raw = re.split(r"[;,]", m.group(1), maxsplit=1)[0]
    raw = re.sub(r"\s*\([^)]*\)", "", raw).strip()
    if re.fullmatch(r"[a-z]{2,3}", raw.lower()):
        return raw.lower()
    return LANGUAGE_LABELS.get(raw.lower(), DEFAULT_LANGUAGE)


def read_state():
    """Read logs/language-state.json (validated schema). Fail-open."""
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def resolve():
    user_default = read_user_default()
    sys_default = read_default_language()
    state = read_state()

    all_next = state.get("reply_language_to_all_next_messages_state")
    now = int(time.time() * 1000)
    all_next_fresh = (
        bool(all_next)
        and isinstance(all_next, dict)
        and all_next.get("reply_language")
    )
    if all_next_fresh and all_next.get("updated_at") is not None:
        try:
            if now - int(all_next["updated_at"]) >= STATE_TTL_MS:
                all_next_fresh = False
        except (TypeError, ValueError):
            pass

    # The persisted user default (refreshed by update_language_state.py) takes
    # precedence when present, so the whole system stays in sync with the json.
    persisted_user = state.get("user_default_language")
    if isinstance(persisted_user, str) and persisted_user:
        user_default = persisted_user

    if all_next_fresh:
        reply = str(all_next["reply_language"]).lower().split("-")[0]
        source = "all_next"
    else:
        reply = user_default
        source = "default"

    return {
        "user_default_language": user_default,
        "system_default_language": sys_default,
        "reply_language": reply,
        "source": source,
        "reply_language_to_all_next_messages_state": all_next if all_next_fresh else None,
    }


def main():
    if "--json" in sys.argv:
        pass  # JSON is always the output
    result = resolve()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
