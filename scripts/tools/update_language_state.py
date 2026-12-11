#!/usr/bin/env python3
"""Single writer for logs/language-state.json (create / update / purge).

Sole owner of the reply-language state. Called by Jarvis (via the tool) for
each inbound message and by the daily purge cron (--purge). Reads the two
default languages itself:

  - user_default_language  <- USER.md ("Language:" line)
  - system_default_language <- instance.json -> default_language (fallback 'en')

It maintains the validated schema (messages[] + reply_language_to_all_next_
messages_state) and the 5-level reply-language priority. `id` / `updated_at`
are OpenClaw data supplied by the intake-orchestrator plugin as CLI args
(--message-id / --updated-at); Jarvis does NOT send them.

Usage (Jarvis, per inbound message):
    python3 update_language_state.py --message-language <ISO|unknown> \
        --reply-language <ISO> --intent impose|revert|neutral \
        [--message-id <id>] [--updated-at <ms>]

`--intent` is the language intention Jarvis detected in the message text:
  - impose  -> the user explicitly asked for this language for all next messages;
  - revert  -> the user explicitly lifts a previously imposed language;
  - neutral -> no language intention in this message (default).
`--to-all-next-messages true|false` is kept for backward compatibility and maps
to impose / neutral respectively.

Usage (cron purge, once daily):
    python3 update_language_state.py --purge

Output: prints the refreshed json (single stdout).
"""

import argparse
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
PENDING_FILE = WORKSPACE / "logs" / "language-state-pending.jsonl"

MESSAGE_TTL_MS = 24 * 3600 * 1000  # purge messages older than 24h

# Normalized French/English labels -> ISO 639-1 (both cases lower-cased).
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
    """Read the system default language from instance.json (fallback 'en').

    The JSON key is 'system_default_language' (our own instance.json key);
    the state file exposes it under the same name.
    """
    try:
        data = json.loads(INSTANCE_JSON.read_text(encoding="utf-8"))
        val = str(data.get("system_default_language", "")).strip().lower()
        if re.fullmatch(r"[a-z]{2,3}", val):
            return val
    except Exception:
        pass
    return "en"


def read_user_default_language():
    """Resolve the user's default language: instance.json first, USER.md fallback."""
    try:
        data = json.loads(INSTANCE_JSON.read_text(encoding="utf-8"))
        val = str(data.get("user_default_language", "")).strip().lower()
        if re.fullmatch(r"[a-z]{2,3}", val):
            return val
    except Exception:
        pass
    try:
        text = USER_MD.read_text(encoding="utf-8")
    except Exception:
        return ""
    pattern = re.compile(
        r"^\s*(?:[-*+]\s+|\d+\.\s+)?language\s*:\s*(.+?)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    m = pattern.search(text)
    if not m:
        return ""
    raw = re.split(r"[;,]", m.group(1), maxsplit=1)[0]
    raw = re.sub(r"\s*\([^)]*\)", "", raw).strip()
    if re.fullmatch(r"[a-z]{2,3}", raw.lower()):
        return raw.lower()
    return LANGUAGE_LABELS.get(raw.lower(), "")


def blank_state():
    return {
        "user_default_language": "",
        "system_default_language": "",
        "reply_language_to_all_next_messages_state": None,
        "messages": [],
    }


def load_state():
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return blank_state()
    # Migrate the old format ({"detected": {...}} / {"explicit": ...}) to the
    # validated schema.
    if not isinstance(data, dict) or "messages" not in data:
        base = blank_state()
        if isinstance(data, dict):
            explicit = data.get("explicit")
            if explicit and isinstance(explicit, dict) and explicit.get("language"):
                base["reply_language_to_all_next_messages_state"] = {
                    "id": None,
                    "updated_at": None,
                    "reply_language": str(explicit["language"]).lower().split("-")[0],
                    "previous_language": None,
                }
        return base
    return data


def write_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def purge(state):
    """Remove message entries older than 24h (and the all-next state if stale)."""
    now = time.time() * 1000
    keep = []
    for msg in state.get("messages", []):
        ts = msg.get("updated_at")
        if ts is None:
            keep.append(msg)  # never drop a message with no timestamp
            continue
        try:
            if now - int(ts) < MESSAGE_TTL_MS:
                keep.append(msg)
        except (TypeError, ValueError):
            keep.append(msg)
    state["messages"] = keep

    # Re-anchor the all-next state to the newest still-fresh message that set it.
    all_next = state.get("reply_language_to_all_next_messages_state")
    if all_next and all_next.get("id") is not None:
        anchored = [m for m in keep if m.get("id") == all_next.get("id")]
        if not anchored:
            # The message that set the state was purged; drop the state.
            state["reply_language_to_all_next_messages_state"] = None
    return state


def apply_priority(state, message_language, reply_language, to_all_next, intent="neutral"):
    """Record one inbound message and update the reply-language state.

    intent: 'impose' sets the all-next state, 'revert' clears it, 'neutral'
    leaves it untouched. to_all_next is kept for the message record and for
    backward compatibility (true == impose).
    """
    defaults = state.get("reply_language_to_all_next_messages_state")
    user_default = state.get("user_default_language") or ""
    sys_default = state.get("system_default_language") or "en"

    previous_language = None
    if defaults and defaults.get("reply_language"):
        previous_language = defaults["reply_language"]

    state["messages"].append({
        "id": None,
        "updated_at": None,
        "message_language": message_language or None,
        "reply_language": {
            "language": reply_language or user_default or sys_default,
            "to_all_next_messages": bool(to_all_next),
        },
    })

    if intent == "revert":
        # The user explicitly lifts the imposed language: clear the state so
        # the priority falls back to the message language / user default.
        state["reply_language_to_all_next_messages_state"] = None
    elif intent == "impose" or to_all_next:
        state["reply_language_to_all_next_messages_state"] = {
            "id": None,
            "updated_at": None,
            "reply_language": reply_language or user_default or sys_default,
            "previous_language": previous_language,
        }
    return state



def consume_pending():
    """Consume the most recent OpenClaw message id / timestamp recorded by the
    intake-orchestrator plugin at message_received. Jarvis does NOT send these;
    the script obtains them itself from the pending queue the plugin writes.
    Returns (message_id, updated_at) or (None, None)."""
    if not PENDING_FILE.exists():
        return None, None
    try:
        lines = [l for l in PENDING_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
        if not lines:
            return None, None
        # Take the most recent record and rewrite the file without it (FIFO by
        # recording order; the newest line wins).
        last = json.loads(lines[-1])
        with open(PENDING_FILE, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines[:-1]))
            if len(lines) > 1:
                fh.write("\n")
        mid = last.get("messageId")
        ts = last.get("timestamp")
        return (mid or None), (int(ts) if isinstance(ts, (int, float)) else None)
    except Exception:
        return None, None


def main():
    parser = argparse.ArgumentParser(description="Single writer for language-state.json")
    parser.add_argument("--message-language", default="", help="Language of the message text (ISO or 'unknown')")
    parser.add_argument("--reply-language", default="", help="Language Jarvis replies in (ISO)")
    parser.add_argument("--to-all-next-messages", default="false", help="true|false — explicit request for all next messages")
    parser.add_argument("--intent", default="neutral", choices=["impose", "revert", "neutral"],
                        help="Language intention detected in the message: impose|revert|neutral")
    parser.add_argument("--message-id", default=None, help="OpenClaw message id (plugin-supplied)")
    parser.add_argument("--updated-at", default=None, help="OpenClaw recording timestamp in ms (plugin-supplied)")
    parser.add_argument("--purge", action="store_true", help="Purge entries older than 24h and exit")
    args = parser.parse_args()

    state = load_state()
    state["system_default_language"] = read_default_language()
    state["user_default_language"] = read_user_default_language() or ""

    if args.purge:
        state = purge(state)
        write_state(state)
        print(json.dumps(state, ensure_ascii=False))
        return

    pending_id, pending_ts = consume_pending()
    msg_id = args.message_id if args.message_id not in (None, "") else pending_id
    updated_at = None
    if args.updated_at not in (None, ""):
        try:
            updated_at = int(float(args.updated_at))
        except (TypeError, ValueError):
            updated_at = None
    if updated_at is None:
        updated_at = pending_ts

    message_language = (args.message_language or "").strip().lower() or None
    reply_language = (args.reply_language or "").strip().lower() or None
    to_all_next = str(args.to_all_next_messages).lower() in ("true", "1", "yes")
    intent = args.intent

    state = apply_priority(state, message_language, reply_language, to_all_next, intent)
    # Attach the plugin-supplied id / updated_at to the just-appended message.
    if state["messages"]:
        state["messages"][-1]["id"] = msg_id
        state["messages"][-1]["updated_at"] = updated_at
        # Sync the all-next state identity with the message that set it.
        all_next = state.get("reply_language_to_all_next_messages_state")
        if all_next and msg_id is not None and (intent == "impose" or to_all_next):
            all_next["id"] = msg_id
            all_next["updated_at"] = updated_at

    state = purge(state)
    write_state(state)
    print(json.dumps(state, ensure_ascii=False))


if __name__ == "__main__":
    main()
