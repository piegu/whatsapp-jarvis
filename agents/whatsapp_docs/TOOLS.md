# TOOLS.md - Document Generation Agent

## Document generation (executor: text_to_doc.py)

- **Action:** `action_doc_gen` (from `tasks/catalog.json`)
- **Usage:** generate a document from provided content or a source text/markdown file.
- **Formats:** docx, pdf, xlsx, pptx, md, txt, html, epub, odt, latex.
- **CLI:** `python3 scripts/media/text_to_doc.py <text> --format <fmt> [--out <out>]` or `--file <path>`.
- The saved file path is printed in the action output (JSON `path`).

## Document conversion (executor: doc_to_doc.py)

- **Action:** `action_doc_convert` (from `tasks/catalog.json`)
- **Usage:** convert a source document to a target format.
- **Formats:** docx, pdf, xlsx, pptx, md, txt, html, epub, odt, latex.
- **CLI:** `python3 scripts/media/doc_to_doc.py <src> --to <fmt> [--out <out>]`.

## Document to audio (executor: doc_to_audio.py)

- **Action:** `action_doc_audio` (from `tasks/catalog.json`)
- **Usage:** convert a document to audio (read its text aloud).
- **CLI:** `python3 scripts/media/doc_to_audio.py <file> [--out <out>]`.

## Audio to document (executor: transcribe_to_doc.py)

- **Usage:** transcribe an audio file into a document.
- **Formats:** docx, pdf, txt, md.
- **CLI:** `python3 scripts/media/transcribe_to_doc.py <audio_path> [--format docx|pdf|txt|md] [--out <out>]`.

## Rules

- Use the catalog actions ONLY — never hand-roll API calls with ad-hoc scripts.
- The model is resolved automatically from `tasks/models_registry.json`. Never hardcode model ids.
- Never write credentials to temporary files.
