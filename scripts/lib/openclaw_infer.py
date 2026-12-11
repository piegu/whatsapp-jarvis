#!/usr/bin/env python3
"""Shared helper to call the OpenClaw `infer` CLI.

All connection, credentials, provider routing and failover are handled by
OpenClaw. Scripts must never embed API keys, endpoints, user agents or model
fallback aliases: they call this module, which only wraps the `openclaw infer`
subprocess and parses its JSON.

Used by image-describe.py, generate-media.py and the guardrails.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent.parent
REGISTRY = WORKSPACE / "config" / "models_registry.json"

def _openclaw_argv(*args):
    """Build a portable OpenClaw CLI invocation from environment/PATH."""
    node = os.environ.get("JARVIS_NODE24") or shutil.which("node")
    dist = os.environ.get("OPENCLAW_DIST")
    if node and dist and Path(dist).is_file():
        return [node, dist, *args]
    executable = os.environ.get("JARVIS_OPENCLAW") or shutil.which("openclaw")
    if not executable:
        raise RuntimeError("OpenClaw not found; set JARVIS_OPENCLAW or OPENCLAW_DIST")
    return [executable, *args]

def resolve_model(alias):
    """Resolve a logical alias (e.g. image_default) from models_registry.json."""
    try:
        registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
        return (registry.get(alias) or "").strip()
    except Exception:
        return ""


def run(cmd, timeout=600):
    """Run an `openclaw infer ...` command and return (json, error)."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return None, f"cannot run openclaw infer: {e}"
    try:
        return json.loads(result.stdout), None
    except json.JSONDecodeError:
        lines = [ln for ln in result.stdout.splitlines() if ln.strip().startswith("{")]
        if lines:
            try:
                return json.loads(lines[-1]), None
            except json.JSONDecodeError:
                pass
        return None, (result.stderr.strip() or result.stdout.strip() or "no JSON output")


def model_run(prompt, model=None, file=None, thinking="off", timeout=600):
    """One-shot `openclaw infer model run`; returns (data, error)."""
    cmd = _openclaw_argv("infer", "model", "run", "--json", "--thinking", thinking)
    if model:
        cmd += ["--model", model]
    if file:
        cmd += ["--file", str(file)]
    cmd += ["--prompt", prompt]
    return run(cmd, timeout=timeout)


def model_run_text(prompt, model=None, timeout=600):
    """Run a text-only model turn and return (text, error).

    `timeout` is the provider request intent (seconds). The subprocess is given
    a generous floor so a slow provider never trips the caller's small intent
    timeout.
    """
    data, err = model_run(prompt, model=model, thinking="off", timeout=max(timeout, 60))
    if err:
        return None, err
    if not data or not data.get("ok"):
        e = (data or {}).get("error") or {}
        msg = e.get("message", json.dumps(e)) if isinstance(e, dict) else e
        return None, f"provider call failed: {msg}"
    outputs = data.get("outputs") or []
    if not outputs:
        return None, "provider returned no output"
    text = (outputs[0].get("text") or "").strip()
    if not text:
        return None, "provider returned empty output"
    return text, None
