# Validation

The archived source includes focused tests; it does not include the original deployment's live test transcripts or personal fixtures.

## Static checks

From the repository root:

```bash
python3 -m compileall -q scripts plugins tests
find plugins tests -name '*.js' -o -name '*.mjs' | xargs -n1 node --check
find . -path './vendor' -prune -o -name '*.sh' -print | xargs -n1 bash -n
```

If ShellCheck is installed, run it on the shell scripts as well.

## Unit tests

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
node --test tests/*.mjs
```

Tests use temporary directories and generic example data. They should not require a WhatsApp account, personal registry, real credential vault, or external model call.

## Deployment rendering

Render units without modifying the host:

```bash
RENDER_DIR="$(mktemp -d)" bash deploy/install.sh
```

Set `VAULT_SERVER_NAME` to render the corresponding nginx template. Inspect all rendered files and run `systemd-analyze verify` where available. No service or timer is enabled by the installer.

## Live checks

A live deployment requires separate checks of OpenClaw configuration, plugin loading, local model availability, systemd state, and delivery credentials. Do not send real WhatsApp messages or email as a smoke test without explicit authorization. `scripts/ops/system_check.py` reflects the original experimental operating model and may need adaptation before its self-healing checks are appropriate on another host.
