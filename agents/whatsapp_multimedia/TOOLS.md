# TOOLS.md - Multimedia Agent

## Media generation / editing (executor: generate-media.py)

- `action_image_gen`: text → image (local script `generate-media.py --mode image`).
- `action_image_edit`: image + text → edited image (`--mode image-edit --input <file>`).
- `action_video_gen`: **DISABLED** — video generation is unavailable via the platform (2026-09-05). Never call it; report video requests as impossible for now.
- The model is resolved automatically from `tasks/models_registry.json`. Never hardcode model ids.
- The saved file path is printed in the action output (JSON `path`).
- **Forbidden**: video-to-video, video editing, frame extraction, on-screen text extraction from video (audio transcription only: `extract_audio.py` → `transcribe.py`).

## Vision

- **Action:** `action_vision` (from `tasks/catalog.json`)
- **Model:** resolved automatically from the catalog (alias `vision_default`, fallback `vision_fallback`)
- **Usage:** describe images, extract text from images/scanned PDFs

## Image Generation

- **Action:** `action_image_gen`
- **Model:** resolved automatically from the catalog (alias `image_gen_default`, fallback `image_gen_fallback`)
- **Usage:** generate images from text descriptions

## Image Editing

- **Action:** `action_image_edit`
- **Model:** resolved automatically from the catalog (alias `image_gen_default`, fallback `image_gen_fallback`)
- **Usage:** edit existing images (change colors, modify objects, etc.)

## Video Generation

- **Action:** `action_video_gen` — **DISABLED** (unavailable via the platform, 2026-09-05)
- **Usage:** if a video is requested in ANY way (text→video, image→video, audio→video, document→video), do NOT run the action: immediately report to the root agent that video generation is impossible for now, and suggest an image as an alternative.

## Text-to-Speech

- **Action:** `action_tts` (local script `tts.py`, 0 token)
- **Usage:** generate audio from text
- **Voices:** fr_FR-tom-medium (French), en_US-ryan-medium (English), pt_BR-cadu-medium (Portuguese), etc.

## Media processing scripts (local, 0 token)

- `detect_media.py`: detect media type
- `transcribe.py`: audio transcription (faster-whisper)
- `extract_doc.py`: document text extraction (Docling)
- `pdf-ocr.py`: OCR scanned PDF to text
- `extract_audio.py`: extract audio from video
