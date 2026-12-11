#!/usr/bin/env python3
"""Run one digest deterministically, including text and voice-note delivery.

The model is used only to turn the collector prompt into text. It receives no
delivery tools and never constructs a WhatsApp call. State is keyed by task id
and scheduled local date so retries resume incomplete steps without duplicating
completed deliveries.
"""

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

WORKSPACE = Path(__file__).resolve().parent.parent.parent
OPENCLAW_HOME = Path(os.environ.get("OPENCLAW_HOME", Path.home() / ".openclaw"))
DEFAULT_TZ = "UTC"
DELIVERY_EVIDENCE = re.compile(r"sent via gateway|message id:|(?<!not )delivered", re.I)
PLACEHOLDERS = {"no_reply", "aucune_réponse", "aucune_reponse"}


class DigestError(RuntimeError):
    """A digest step failed without a confirmed delivery."""


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def validate_digest_text(text):
    """Reject empty, placeholder, structured or tool-shaped model output."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise DigestError("model returned empty digest text")
    if cleaned.lower() in PLACEHOLDERS or cleaned.startswith("```"):
        raise DigestError("model returned a placeholder or fenced output")
    try:
        structured = json.loads(cleaned)
    except json.JSONDecodeError:
        structured = None
    if isinstance(structured, (dict, list)):
        raise DigestError("model returned structured output instead of digest text")
    return cleaned



def split_whatsapp_text(text, limit=400):
    """Split long digest text into WhatsApp-safe chunks at paragraph boundaries."""
    text = str(text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    chunks = []
    current = ""
    for para in text.split("\n\n"):
        para = para.strip()
        while len(para) > limit:
            cut = para.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            piece = para[:cut].strip()
            if current:
                chunks.append(current)
                current = ""
            chunks.append(piece)
            para = para[cut:].strip()
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = para
    if current:
        chunks.append(current)
    return chunks

class DigestRunner:
    def __init__(self, workspace=WORKSPACE, dry_run=False, command_runner=None, text_generator=None):
        self.workspace = Path(workspace)
        self.digest_dir = self.workspace / "system" / "digest"
        self.dry_run = dry_run
        self.command_runner = command_runner or subprocess.run
        if text_generator is None:
            sys.path.insert(0, str(self.workspace / "scripts" / "lib"))
            from openclaw_infer import model_run_text, resolve_model

            def text_generator(prompt, timeout):
                return model_run_text(prompt, model=resolve_model("text_default"), timeout=timeout)
        self.text_generator = text_generator
        self.python = str(self.workspace / ".venv" / "bin" / "python3")
        self.node = os.environ.get("JARVIS_NODE24", shutil.which("node") or "node")
        self.dist = os.environ.get("OPENCLAW_DIST", "")
        self.state = None
        self.state_path = None
        self.target = ""

    def load_task(self, task_id):
        registry = self.digest_dir / "digest.json"
        try:
            data = json.loads(registry.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DigestError(f"cannot read digest registry: {exc}") from exc
        tasks = data if isinstance(data, list) else data.get("tasks", [])
        task = next((item for item in tasks if item.get("id") == task_id), None)
        if not task:
            raise DigestError(f"no digest task with id {task_id}")
        delivery = task.get("delivery") or {}
        if delivery.get("channel", "whatsapp") != "whatsapp":
            raise DigestError("the deterministic runner currently supports WhatsApp delivery only")
        self.target = str(delivery.get("to") or "").strip()
        if not self.target:
            raise DigestError("digest task has no WhatsApp target")
        return task

    def redact(self, value):
        text = str(value or "")
        if self.target:
            text = text.replace(self.target, "[redacted-target]")
        return text[-2000:]

    def save_state(self):
        self.state["updated_at"] = utc_now()
        atomic_write(self.state_path, json.dumps(self.state, ensure_ascii=False, indent=2) + "\n")

    def record(self, step, ok, detail=""):
        self.state.setdefault("attempts", []).append(
            {"at": utc_now(), "step": step, "ok": bool(ok), "detail": self.redact(detail)}
        )

    def execute(self, cmd, timeout, step):
        try:
            result = self.command_runner(cmd, capture_output=True, text=True, timeout=timeout)
        except Exception as exc:
            self.record(step, False, f"{type(exc).__name__}: {exc}")
            self.save_state()
            raise DigestError(f"{step} could not run: {type(exc).__name__}: {exc}") from exc
        output = f"{result.stdout or ''}\n{result.stderr or ''}".strip()
        if result.returncode != 0:
            self.record(step, False, output or f"exit={result.returncode}")
            self.save_state()
            raise DigestError(f"{step} failed (exit={result.returncode}): {self.redact(output)}")
        self.record(step, True)
        self.save_state()
        return result

    def send(self, kind, text=None, media=None):
        chunks = split_whatsapp_text(text) if text is not None else [None]
        for index, chunk in enumerate(chunks):
            self._send_once(kind, text=chunk, media=media, part=index, parts=len(chunks))
        self.state[f"{kind}_sent"] = True
        self.save_state()

    def _send_once(self, kind, text=None, media=None, part=0, parts=1):
        in_flight_key = f"{kind}_send_in_flight"
        sent_key = f"{kind}_sent"
        if parts > 1:
            sent_key = f"{kind}_sent_part{part}"
            in_flight_key = f"{kind}_send_part{part}_in_flight"
        if self.state.get(in_flight_key):
            raise DigestError(
                f"previous {kind} send has an unknown outcome; inspect delivery before retrying"
            )
        if self.state.get(sent_key):
            return
        cmd = [
            self.node, self.dist, "message", "send",
            "--channel", "whatsapp", "--target", self.target,
        ]
        if text is not None:
            cmd += ["--message", text]
        if media is not None:
            cmd += ["--media", str(media), "--message", "[[audio_as_voice]]"]
        cmd.append("--json")
        if self.dry_run:
            cmd.append("--dry-run")

        self.state[in_flight_key] = True
        self.save_state()
        try:
            result = self.command_runner(cmd, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired as exc:
            output = f"{exc.stdout or ''}\n{exc.stderr or ''}"
            if DELIVERY_EVIDENCE.search(output):
                self.state[sent_key] = True
                self.state[in_flight_key] = False
                self.record(f"{kind}_send", True, "delivery evidence after timeout")
                self.save_state()
                return
            self.record(f"{kind}_send", False, "timeout with unknown delivery outcome")
            self.save_state()
            raise DigestError(f"{kind} send timed out with an unknown delivery outcome") from exc
        except OSError as exc:
            self.state[in_flight_key] = False
            self.record(f"{kind}_send", False, f"launch failed: {exc}")
            self.save_state()
            raise DigestError(f"{kind} send could not start: {exc}") from exc
        except Exception as exc:
            self.record(f"{kind}_send", False, f"unknown outcome: {type(exc).__name__}: {exc}")
            self.save_state()
            raise DigestError(f"{kind} send has an unknown delivery outcome") from exc

        output = f"{result.stdout or ''}\n{result.stderr or ''}".strip()
        evidence = bool(DELIVERY_EVIDENCE.search(output))
        if result.returncode == 0 or evidence:
            self.state[sent_key] = True
            self.state[in_flight_key] = False
            detail = "delivery evidence after nonzero exit" if result.returncode else ""
            self.record(f"{kind}_send", True, detail)
            self.save_state()
            return
        self.state[in_flight_key] = False
        self.record(f"{kind}_send", False, output or f"exit={result.returncode}")
        self.save_state()
        # JARVIS-PATCH-RETRY: gateway send is intermittently flaky (observed
        # "No delivery result" on some chunks); retry once before failing.
        if not getattr(self, "_retried_" + kind, False):
            setattr(self, "_retried_" + kind, True)
            import time as _time
            _time.sleep(3)
            self._send_once(kind, text=text, media=media, part=part, parts=parts)
            return
        raise DigestError(f"{kind} send failed (exit={result.returncode}): {self.redact(output)}")

    @contextlib.contextmanager
    def task_lock(self, task_dir):
        task_dir.mkdir(parents=True, exist_ok=True)
        with (task_dir / ".lock").open("a+", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DigestError("another run for this digest task is already active") from exc
            yield

    def run(self, task_id, scheduled_date=None):
        task = self.load_task(task_id)
        tz = ZoneInfo(task.get("schedule", {}).get("tz") or DEFAULT_TZ)
        run_date = scheduled_date or dt.datetime.now(tz).date()
        if isinstance(run_date, str):
            run_date = dt.date.fromisoformat(run_date)
        base = self.digest_dir / ("dry-runs" if self.dry_run else "runs")
        task_dir = base / f"task-{task_id}"
        with self.task_lock(task_dir):
            if self.dry_run:
                task_dir.mkdir(parents=True, exist_ok=True)
                run_dir = Path(tempfile.mkdtemp(prefix=f"{run_date.isoformat()}-", dir=task_dir))
            else:
                run_dir = task_dir / run_date.isoformat()
            run_dir.mkdir(parents=True, exist_ok=True)
            self.state_path = run_dir / "state.json"
            prompt_path = run_dir / "prompt.txt"
            text_path = run_dir / "digest.txt"
            audio_path = run_dir / "digest.ogg"
            if self.state_path.exists():
                try:
                    self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
                except ValueError as exc:
                    raise DigestError(f"invalid run state: {exc}") from exc
                if self.state.get("task_id") != task_id or self.state.get("run_date") != run_date.isoformat():
                    raise DigestError("run state identity does not match the requested task and date")
                if self.state.get("status") == "complete":
                    print(f"[digest] task={task_id} date={run_date} already complete; no delivery attempted")
                    return 0
            else:
                self.state = {
                    "version": 1,
                    "task_id": task_id,
                    "run_date": run_date.isoformat(),
                    "dry_run": self.dry_run,
                    "status": "running",
                    "created_at": utc_now(),
                    "text_generated": False,
                    "text_sent": False,
                    "text_send_in_flight": False,
                    "audio_enabled": bool(task.get("audio")),
                    "audio_generated": False,
                    "audio_sent": False,
                    "audio_send_in_flight": False,
                    "attempts": [],
                    "paths": {
                        "prompt": str(prompt_path),
                        "text": str(text_path),
                        "audio": str(audio_path) if task.get("audio") else None,
                    },
                }
            self.state["status"] = "running"
            self.state["error"] = None
            self.save_state()
            try:
                self._run_steps(task, run_date, prompt_path, text_path, audio_path)
                self.state["status"] = "complete"
                self.save_state()
            except DigestError as exc:
                self.state["status"] = "failed"
                self.state["error"] = self.redact(exc)
                self.save_state()
                print(f"[digest] task={task_id} date={run_date} failed: {self.redact(exc)}", file=sys.stderr)
                return 1
            except Exception as exc:
                self.state["status"] = "failed"
                self.state["error"] = self.redact(f"{type(exc).__name__}: {exc}")
                self.save_state()
                print(
                    f"[digest] task={task_id} date={run_date} failed: {type(exc).__name__}: {self.redact(exc)}",
                    file=sys.stderr,
                )
                return 1
            audio_status = "disabled"
            if task.get("audio"):
                audio_status = "dry-run" if self.dry_run else "sent"
            text_status = "dry-run" if self.dry_run else "sent"
            print(
                f"[digest] task={task_id} date={run_date} complete "
                f"text={text_status} audio={audio_status} state={self.state_path}"
            )
            return 0

    def _run_steps(self, task, run_date, prompt_path, text_path, audio_path):
        if not self.state.get("text_generated"):
            if not prompt_path.exists():
                self.execute(
                    [
                        self.python, str(self.workspace / "scripts" / "digest" / "digest.py"),
                        "--task-id", str(task["id"]), "--date", run_date.isoformat(),
                        "--output", str(prompt_path),
                    ],
                    timeout=120,
                    step="collector",
                )
            try:
                prompt = prompt_path.read_text(encoding="utf-8")
            except OSError as exc:
                raise DigestError(f"collector did not produce a readable prompt: {exc}") from exc
            match = re.search(r"^DATE_TODAY=(\d{4}-\d{2}-\d{2})\b", prompt, re.M)
            if not match or match.group(1) != run_date.isoformat():
                raise DigestError("collector prompt date does not match the scheduled run date")
            text, error = self.text_generator(prompt, timeout=600)
            if error:
                self.record("model", False, error)
                self.save_state()
                raise DigestError(f"model failed: {self.redact(error)}")
            text = validate_digest_text(text)
            atomic_write(text_path, text + "\n")
            self.state["text_generated"] = True
            self.record("model", True)
            self.save_state()
        text = validate_digest_text(text_path.read_text(encoding="utf-8"))

        if task.get("audio") and not self.state.get("audio_generated"):
            lang_match = re.search(r"^USER_LANGUAGE_DEFAULT=([\w-]+)", prompt_path.read_text(encoding="utf-8"), re.M)
            lang = lang_match.group(1) if lang_match else "en"
            self.execute(
                [
                    self.python, str(self.workspace / "scripts" / "media" / "tts.py"),
                    text, lang, str(audio_path),
                ],
                timeout=300,
                step="tts",
            )
            if not audio_path.is_file() or audio_path.stat().st_size == 0:
                raise DigestError("TTS succeeded but did not create a nonempty OGG file")
            self.state["audio_generated"] = True
            self.save_state()

        self.send("text", text=text)
        if task.get("audio"):
            # OpenClaw only accepts local media under its preferred tmp root
            # (JARVIS-PATCH-TMPROOT); copy the generated OGG there before sending.
            media_root = OPENCLAW_HOME / "media/outbound/digest"
            media_root.mkdir(parents=True, exist_ok=True)
            send_path = media_root / audio_path.name
            send_path.write_bytes(audio_path.read_bytes())
            try:
                self.send("audio", media=send_path)
            finally:
                send_path.unlink(missing_ok=True)
        else:
            self.state["audio_sent"] = False
            self.save_state()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", type=int, required=True)
    parser.add_argument("--date", help="Scheduled local date, YYYY-MM-DD (default: today in task timezone)")
    parser.add_argument("--dry-run", action="store_true", help="Use isolated state and pass --dry-run to both sends")
    args = parser.parse_args()
    try:
        scheduled_date = dt.date.fromisoformat(args.date) if args.date else None
    except ValueError:
        parser.error("--date must be a valid YYYY-MM-DD date")
    try:
        return DigestRunner(dry_run=args.dry_run).run(args.task_id, scheduled_date)
    except DigestError as exc:
        print(f"[digest] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
