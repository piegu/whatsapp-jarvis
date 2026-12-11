# Deployment notes

Jarvis is archived experimental software. These notes describe the source layout and a cautious local setup, not a supported production installation.

## Prerequisites

- Linux with Python 3.12 and a Node version supported by the chosen OpenClaw release.
- OpenClaw installed separately and available on `PATH`, or configured through `JARVIS_OPENCLAW` / `OPENCLAW_DIST`.
- Additional Python, browser, media, and local-model dependencies required only by the features you enable.

Clone the repository anywhere. Most scripts derive the workspace from their own location; use `JARVIS_WORKSPACE` where an explicit override is needed.

## Python and local configuration

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp instance.example.json instance.json
```

Edit `instance.json` locally. Keep it and all credentials out of Git. If using the vendored Google MCP component, read its own documentation and run `npm install` inside `vendor/mcp-google/`.

OAuth clients, tokens, the encrypted site vault, WhatsApp sessions, and recipient details are never included. Create them only after reviewing the relevant scripts. `scripts/ops/google_reauth.py` is specific to the original Google integration and requires your own OAuth configuration.

## OpenClaw integration

Review `deploy/provision-openclaw.sh` before running it. It modifies OpenClaw workspace/plugin paths, installs a gateway drop-in, and copies agent instructions into the OpenClaw runtime. Back up your independent OpenClaw configuration first. The script expects an existing `~/.openclaw/openclaw.json`.

The repository does not provide a ready-made safe OpenClaw configuration: model providers, agent entries, plugin paths, and tool policies must be reviewed for the installed OpenClaw version.

## Systemd units

Render the unit templates without touching live systemd configuration:

```bash
RENDER_DIR="$(mktemp -d)" bash deploy/install.sh
```

For a deliberate host installation, run `bash deploy/install.sh` without `RENDER_DIR`. It renders user and system units and reloads systemd, but does not enable or start them. System-scope writes use `sudo`. Enable only units whose commands and side effects you have reviewed.

The automatic Git commit script pushes only when `JARVIS_GIT_PUSH=1`; leave that unset for local-only commits.

## Optional nginx templates

The templates use `__SERVER_NAME__` and `__REPO__` placeholders. Render them through the installer:

```bash
VAULT_SERVER_NAME=vault.example.com bash deploy/install.sh
```

The installer writes generic names under the nginx configuration directory, validates nginx, and reloads it. In `RENDER_DIR` mode it only writes files for inspection. TLS, public routing, authentication, and proxy headers are host-specific responsibilities. Do not expose the credential form directly to the Internet without a security review.

## Runtime data

`instance.json`, `credentials/`, `wiki/`, `media/`, `logs/`, `backups/`, registries, admin data, and other runtime state are ignored. Backup and purge scripts can delete files or change services; inspect them and use dry-run modes before enabling their timers.

## Verification

Use the commands in `system/docs/TESTS.md`. A successful source test suite does not prove compatibility with a particular OpenClaw release or external provider.
