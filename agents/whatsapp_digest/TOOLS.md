# TOOLS.md - Digest Agent

## Tools available

- `exec` — run the digest task manager only:
  `<workspace>/.venv/bin/python3 <workspace>/scripts/digest/manage_digest.py <subcommand> [args]`
  (subcommands: list, show, create, edit, delete, sync — see the script's
  docstring for the full argument list).
- No other tool is needed. Scheduled text generation, Piper TTS and WhatsApp
  delivery belong to `scripts/digest/run_digest.py`, not to this agent.

For reference, the runner invokes TTS with this exact argument order:
`tts.py <text> <lang> <out.ogg>`.
