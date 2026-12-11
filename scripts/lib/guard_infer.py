#!/usr/bin/env python3
"""Direct OpenRouter HTTP fast path for the guardrail classifier.

The OpenClaw CLI path adds 12-15 s of Node/gateway overhead, which is
unacceptable for a per-message guard. This module calls the OpenRouter
chat-completions endpoint directly with a short timeout. Credentials stay in
OpenClaw's config; no key is hardcoded here. On any error the caller falls
back to its existing fail-open (panne) branch.
"""

import json
import socket
import urllib.request
from pathlib import Path

# Guard against DNS/connect stalls that bypass urlopen's read timeout.
socket.setdefaulttimeout(10)

OPENCLAW_CONFIG = Path.home() / ".openclaw" / "openclaw.json"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


def _api_key():
    try:
        cfg = json.loads(OPENCLAW_CONFIG.read_text(encoding="utf-8"))
        return (cfg.get("models", {}).get("providers", {})
                .get("openrouter", {}).get("apiKey") or "").strip()
    except Exception:
        return ""


def guard_chat(prompt, model, timeout_s):
    """One chat-completions call. Returns (text, error)."""
    key = _api_key()
    if not key:
        return None, "no OpenRouter API key configured"
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 10,
        "temperature": 0,
    }).encode("utf-8")
    req = urllib.request.Request(
        ENDPOINT, data=body, headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return None, f"openrouter http error: {e}"
    try:
        text = (data["choices"][0]["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError):
        return None, "openrouter returned no content"
    if not text:
        return None, "openrouter returned empty output"
    return text, None


DECISIONS_ENDPOINT = "https://openrouter.ai/api/alpha/decisions"
DECISIONS_MODEL = "openai/gpt-6-luna-decisions"


def guard_decision(text, questions, timeout_s, model=DECISIONS_MODEL):
    """One typed-classifier call via the OpenRouter Decisions API.

    questions: {"id": {"type": "noul", "instructions": "..."}}.
    Returns (answers_dict, error). answers_dict maps id -> float probability.
    """
    key = _api_key()
    if not key:
        return None, "no OpenRouter API key configured"
    body = json.dumps({
        "model": model,
        "state": text,
        "questions": questions,
    }).encode("utf-8")
    req = urllib.request.Request(
        DECISIONS_ENDPOINT, data=body, headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return None, f"openrouter decisions http error: {e}"
    answers = data.get("answers")
    if not isinstance(answers, dict):
        return None, "openrouter decisions returned no answers"
    out = {}
    for qid, ans in answers.items():
        try:
            out[qid] = float(ans.get("noul", 0.0))
        except (AttributeError, TypeError, ValueError):
            out[qid] = 0.0
    return out, None
