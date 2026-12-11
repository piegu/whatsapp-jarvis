# Jarvis architecture

Jarvis is an archived experimental WhatsApp assistant built around OpenClaw. This document describes the source architecture without including the original deployment's private configuration, operational history, or user data.

## Overview

The root `whatsapp` agent acts primarily as an orchestrator. It delegates work to specialist agents under `agents/`, including calendar, email, documents, multimedia, web research, digest, wiki, and understanding workers. The instructions in `AGENTS.md`, `SOUL.md`, and `IDENTITY.md` define the conversational behavior; each specialist has its own `AGENTS.md` and `TOOLS.md`.

OpenClaw plugins under `plugins/` enforce important boundaries. They restrict delegation and shell execution, isolate browser and media work, coordinate asynchronous replies, add contextual information, and check outbound messages. These controls are defense in depth, not a complete security boundary.

## Media intake

The intake pipeline receives a message, scans attachments, detects media types, extracts text, and passes structured context to the agent. Scripts under `scripts/intake/` and `scripts/media/` implement document extraction, OCR, transcription, image description, text-to-speech, and format conversion. Optional local models and external providers require separate installation and configuration.

The original design used persistent local services for speech recognition and intent/embeddings. Their systemd templates are examples and need resource limits appropriate to the host.

## Web research and registries

Web work is delegated to specialist agents. `scripts/browser/stealth_fetch.py` provides a generic browser runner for explicitly configured sites. Search and extraction results can be appended to JSONL registries through `scripts/web/registry.py`. The understanding worker turns a source registry entry into a synthesis entry. Guards restrict the worker to the expected registry commands and prevent a failure message when a recent successful result exists.

Site credentials belong in the local encrypted vault, never in Git. The optional webvault service issues short-lived form links. Treat this component as experimental and expose it only through a properly authenticated and encrypted deployment.

## Wiki and memory

Scripts under `scripts/wiki/` ingest text and media, generate canonical pages and claims, and maintain indexes. The wiki is runtime personal data and is excluded from this release. The root agent has read-oriented access while wiki writes are delegated to the dedicated writer.

Other runtime state includes digest definitions, process state, user profiles, watcher events, and self-learning reports. These directories are intentionally empty or absent in a fresh clone.

## Scheduling and delivery

Digest and watch scripts can create OpenClaw automations. Systemd templates provide additional maintenance and monitoring jobs. Installation does not enable them automatically: review every command, path, account, and schedule first.

Outbound delivery may use WhatsApp or email. Credentials and recipient details come from local configuration. Never place phone numbers, email addresses, API keys, OAuth tokens, or session material in tracked files.

## Configuration

Copy `instance.example.json` to `instance.json` and fill in local values. OpenClaw configuration normally lives under `~/.openclaw/`; override it with `OPENCLAW_HOME` when appropriate. Common overrides include:

- `JARVIS_WORKSPACE`: repository path when it cannot be derived.
- `JARVIS_OPENCLAW`: OpenClaw executable.
- `OPENCLAW_DIST`: optional OpenClaw `dist/index.js` path.
- `JARVIS_NODE24` and `JARVIS_NODE24_BIN`: compatible Node runtime and its bin directory.
- `JARVIS_PYTHON`: Python interpreter for scheduled recipes.

See `deploy/DEPLOY.md` for setup and `deploy/templates/openclaw-paths.env.example` for path overrides.

## Privacy and security

This release contains source code only. A running system can accumulate highly sensitive conversations, contacts, documents, credentials, and schedules. Use an isolated test account, restrict filesystem and network access, keep backups encrypted, and define a retention policy. Review third-party dependencies and vendored code before use. The project is archived and receives no security maintenance from its creator.
