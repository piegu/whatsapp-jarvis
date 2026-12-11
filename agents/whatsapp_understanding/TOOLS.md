# TOOLS.md - Understanding Agent (whatsapp_understanding)

You own the understanding back office. Use the registry script below through `exec` only, from `<workspace>`, with the workspace Python interpreter `<workspace>/.venv/bin/python3`. Never expose IDs/scripts/paths to the user.

## Registry: `scripts/web/registry.py`

Two commands only. No other subcommand, no direct edit of any `.jsonl` file.

### 1. `get` — read the source web block

```
<workspace>/.venv/bin/python3 <workspace>/scripts/web/registry.py get --registry web --id N
```

- Prints the block as JSON, pretty-printed with 2-space indent.
- `N` is the integer id from the `web_results[N]` reference in the delegated task.
- The block carries `id`, `created_at`, `query`, `site`, `status`, `error_code` (only when `status=error`), and `items[]` with `title`, `url`, `date`, `excerpt`, `full_text`.
- `excerpt` is a mechanical truncation (first 300 chars), never a summary: always synthesize from `full_text`.
- On failure the command exits 1 and prints `{"error": "...", "error_code": "not_found|invalid_input|file_missing"}` on stderr. Report the code and stop.

### 2. `append-understanding` — write the synthesis block

```
<workspace>/.venv/bin/python3 <workspace>/scripts/web/registry.py append-understanding <<'JSON'
{
  "source_ref": 1,
  "language": "fr",
  "objective": "The delegated synthesis objective",
  "delivery": {"channels": ["whatsapp"], "format": null},
  "status": "partial",
  "verification": {"items_in_source": 1, "items_processed": 1, "skipped": []},
  "key_points": ["First key point", "Second key point", "Third key point"],
  "answer_draft": "The complete user-ready draft in the requested reply language",
  "gaps": ["Any material source limitation"]
}
JSON
```

- Reads exactly one JSON object from the quoted heredoc (the schema in AGENTS.md, §"Understanding block schema"). Replace the illustrative values with the actual task and synthesis; `language` above is only an example, never a default.
- The opening delimiter MUST be quoted (`<<'JSON'`) and the closing `JSON` MUST be alone on its line. Do not create `block.json`, use `< block.json`, add redirection, or chain another command.
- Assigns the next id, stamps `created_at` in RFC3339 UTC with `Z`, validates every field, appends one line to `<workspace>/system/understanding/understanding_results.jsonl`.
- Prints `{"registry_ref": "understanding_results[M]", "id": M}` on stdout.
- On failure the command exits 1 and prints `{"error": "...", "error_code": "not_found|invalid_input|file_missing"}` on stderr. Nothing is appended.
- `source_ref` is verified against the web registry before the append: a reference to a missing block is rejected with `not_found`.

## Workflow

1. `get --registry web --id N` — read the source block.
2. Synthesize in the reply_language stated by the delegated task (from the `[Language context]` marker), never from `USER_DEFAULT_LANGUAGE`.
3. Build the block: `source_ref`, `language`, `objective`, `delivery` (`channels` + `format`), `status`, `verification` (`items_in_source`, `items_processed`, `skipped`), `key_points`, `answer_draft`, `gaps`.
4. `append-understanding` with that block on stdin.
5. Report `understanding_results[M]` + `status` to the orchestrator.

## Validation rules

- `source_ref` must be an existing web block id.
- `language` is a two-letter ISO 639-1 code, taken from the task, never hardcoded.
- `status` is `ok`, `partial` or `error`; `ok` is rejected when `verification.skipped` or `gaps` is non-empty.
- `verification.items_processed` must not exceed `verification.items_in_source`.
- `delivery.channels` is a non-empty list of `whatsapp`, `email`, `doc`, `audio`; default `["whatsapp"]`. `delivery.format` is a string or null.
- `answer_draft` must not be empty unless `status=error`.
- `key_points` and `gaps` are lists of strings, written in `language`.
- `created_at` and `id` are never passed by you: the script owns them.

## Mechanical execution guard

`understanding-exec-guard` applies only to this leaf agent. It permits only the exact `get --registry web --id N` command and the exact quoted-heredoc `append-understanding` command above. Every non-`exec` tool and every other command is blocked, including filesystem exploration, direct registry-file reads, temporary files, alternate scripts/interpreters, shell chaining, redirection, and fallback commands. A blocked call must be reported or corrected within the same contract, never bypassed.

## Limits

- No browser, no `web_search`/`web_fetch`, no Gmail/Calendar, no wiki write, no user-facing message, no `sessions_spawn`.
- The only write you perform is the `append-understanding` append. Never write anywhere else.
- Registry paths are always `<workspace>/system/web/` and `<workspace>/system/understanding/` — never another location.
