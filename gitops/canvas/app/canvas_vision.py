"""Machine transcriptions of PDF pages that text extraction cannot read.

Optional: off unless CANVAS_VISION_URL names an OpenAI-compatible endpoint
(a local llama.cpp server or a hosted API). A background thread in the sync
worker renders handwritten, scanned and annotated pages and asks the model
for a transcription with LaTeX mathematics, so search can find them.

Transcriptions stay apart from extracted text, in vision/files/<id>.json,
and are labelled as machine-made wherever they are shown; the page image
stays the source of truth. Each one is cached under the page image's
SHA-256, the model and the prompt version, so an unchanged page, or the
same page inside a combined deck, is never sent twice.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time
import traceback
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import canvas_data as data
import canvas_pdf

PROMPT_VERSION = 3
PROMPT = (
    "Transcribe this course page exactly as written. Use Markdown for structure "
    "and LaTeX between $...$ or $$...$$ for every mathematical expression. Keep "
    "the author's wording: do not solve, explain or add anything. Write "
    "[illegible] for what you cannot read. Replace each diagram, graph or "
    "drawing with a single line describing it, for example "
    "[figure: sine wave over 0 to 2\u03c0 with amplitude 1/\u03c0]. Never write "
    "TikZ, SVG, plotting code, arrays of blank cells or ASCII art. End with "
    "one line, 'Topics: ', naming the concepts on the page."
)
MAX_TOKENS = 4096
# Whole-line loops ("&\\text{ } \\\\" rows) slip past DRY, whose sequence
# breakers include newline; llama.cpp's repeat penalty stops them, and at 1.1
# it left a dense integral table intact where 1.15 invented constraints.
DEFAULT_REPEAT_PENALTY = "1.1"
MAX_REPEATED_LINES = 20
# Less than this left after cutting a loop is not worth keeping.
MIN_KEPT_CHARS = 40


class RepeatedOutput(Exception):
    """The model looped before transcribing anything useful."""


Opener = Callable[..., Any]
# A shared gateway answers these while it loads a model or is busy.
BUSY = {429, 502, 503, 504}


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + f".{os.getpid()}.part")
    partial.write_text(json.dumps(value))
    partial.replace(path)


class Settings:
    def __init__(
        self,
        url: str,
        model: str,
        token: str | None = None,
        dpi: int = 150,
        max_side: int = 1280,
        timeout: float = 600,
        idle: float = 600,
        hours: tuple[int, int] | None = None,
        repeat_penalty: float | None = float(DEFAULT_REPEAT_PENALTY),
    ) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.token = token
        self.dpi = dpi
        self.max_side = max_side
        self.timeout = timeout
        self.idle = idle
        # Local hours [start, end) when transcription may run; None is always.
        self.hours = hours
        # llama.cpp sampling; None leaves it out for APIs that reject it.
        self.repeat_penalty = repeat_penalty

    def open_now(self, hour: int | None = None) -> bool:
        if self.hours is None:
            return True
        hour = time.localtime().tm_hour if hour is None else hour
        start, end = self.hours
        return start <= hour < end if start <= end else hour >= start or hour < end

    @classmethod
    def from_env(cls) -> Settings | None:
        url = os.environ.get("CANVAS_VISION_URL", "").strip()
        if not url:
            return None
        token_file = os.environ.get("CANVAS_VISION_TOKEN_FILE", "")
        token = Path(token_file).read_text().strip() if token_file else None
        penalty = os.environ.get(
            "CANVAS_VISION_REPEAT_PENALTY", DEFAULT_REPEAT_PENALTY
        ).strip()
        window = os.environ.get("CANVAS_VISION_HOURS", "").strip()
        hours = None
        if window:
            start, end = (int(h) % 24 for h in window.split("-", 1))
            hours = (start, end)
        return cls(
            url,
            os.environ.get("CANVAS_VISION_MODEL", "qwen3-vl-4b"),
            token,
            int(os.environ.get("CANVAS_VISION_DPI", "150")),
            int(os.environ.get("CANVAS_VISION_MAX_SIDE", "1280")),
            float(os.environ.get("CANVAS_VISION_TIMEOUT", "600")),
            float(os.environ.get("CANVAS_VISION_IDLE", "600")),
            hours,
            float(penalty) if penalty else None,
        )


def transcribe(settings: Settings, png: bytes, opener: Opener) -> str:
    """One page through an OpenAI-compatible chat completions endpoint."""
    image = "data:image/png;base64," + base64.b64encode(png).decode()
    body = {
        "model": settings.model,
        "temperature": 0,
        "max_tokens": MAX_TOKENS,
        **(
            {"repeat_penalty": settings.repeat_penalty, "repeat_last_n": 256}
            if settings.repeat_penalty
            else {}
        ),
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": image}},
                ],
            }
        ],
    }
    headers = {"Content-Type": "application/json"}
    if settings.token:
        headers["Authorization"] = f"Bearer {settings.token}"
    request = urllib.request.Request(
        settings.url + "/chat/completions",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    with opener(request, timeout=settings.timeout) as response:
        reply = json.load(response)
    text = reply["choices"][0]["message"]["content"] or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    return cut_loops(text)


def cut_loops(text: str) -> str:
    """Stop at a run of more than MAX_REPEATED_LINES identical lines."""
    lines = text.split("\n")
    run = 1
    for index in range(1, len(lines)):
        run = run + 1 if lines[index].strip() == lines[index - 1].strip() else 1
        if run > MAX_REPEATED_LINES and lines[index].strip():
            kept = lines[: index - MAX_REPEATED_LINES]
            if sum(c.isalnum() for c in "\n".join(kept)) < MIN_KEPT_CHARS:
                raise RepeatedOutput(lines[index].strip()[:80])
            return "\n".join(kept + ["[truncated: the model repeated a line]"])
    return text


class Transcriber:
    def __init__(
        self,
        settings: Settings,
        data_dir: Path,
        deps: Path,
        opener: Opener = urllib.request.urlopen,
    ) -> None:
        self.settings = settings
        self.data_dir = data_dir
        self.deps = deps
        self.opener = opener
        self.file_text = data.file_text_loader(data_dir)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", settings.model)
        self.cache = data_dir / "vision" / "cache" / f"{slug}-p{PROMPT_VERSION}"

    def files(self, now: dt.datetime | None = None) -> list[dict[str, Any]]:
        """Cached PDFs of current academic courses: the course with the
        nearest upcoming exam first, and within a course lectures before
        other files, in lecture order."""
        snapshot = data.load_snapshot(self.data_dir / "snapshot.json") or {}
        courses = [
            c
            for c in snapshot.get("courses", [])
            if data.is_academic(c) and not c.get("archived")
        ]
        nearest: dict[str, str] = {}
        try:
            exams = data.exam_schedule(
                snapshot, now or dt.datetime.now(dt.UTC), None, False, self.file_text
            )["exams"]
        except Exception:  # noqa: BLE001 - ordering is a nicety, never a blocker
            exams = []
        for exam in exams:
            if (
                exam.get("applicable_sections")
                and exam.get("applies_to_student") is not True
            ):
                continue
            code, date = exam.get("course") or "", str(exam["date"])
            nearest[code] = min(nearest.get(code, date), date)
        courses.sort(key=lambda c: nearest.get(c.get("course_code") or "", "9999"))

        def order(entry: dict[str, Any]) -> tuple[bool, float, str]:
            name = entry.get("display_name") or ""
            lecture = "lecture" in data.file_types(entry)
            return (not lecture, data.lecture_number(name), name)

        return [
            entry
            for course in courses
            for entry in sorted(course.get("files", []), key=order)
            if entry.get("local_path")
            and entry.get("content_type") == "application/pdf"
        ]

    def record(self, entry: dict[str, Any], pdfium: Any) -> dict[str, Any]:
        """This file's transcriptions, re-planned when the file, model or
        prompt changed. needs maps page number to priority."""
        path = self.data_dir / "vision" / "files" / f"{int(entry['id'])}.json"
        try:
            record = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            record = {}
        current = {
            **data.file_cache_identity(entry),
            "model": self.settings.model,
            "prompt_version": PROMPT_VERSION,
        }
        if all(record.get(k) == v for k, v in current.items()) and "needs" in record:
            return record
        extracted = self.file_text(entry)
        needs = {}
        with canvas_pdf.pdfium_lock:
            document = pdfium.PdfDocument(str(self.data_dir / entry["local_path"]))
            try:
                for number in range(1, len(document) + 1):
                    page = document[number - 1]
                    try:
                        if extracted is not None and len(extracted) == len(document):
                            text = extracted[number - 1]
                        else:
                            textpage = page.get_textpage()
                            text = textpage.get_text_bounded()
                            textpage.close()
                        priority = canvas_pdf.transcription_priority(
                            text, canvas_pdf.profile(page, pdfium)
                        )
                    finally:
                        page.close()
                    if priority:
                        needs[str(number)] = priority
            finally:
                document.close()
        record = {**current, "needs": needs, "pages": {}}
        _write_json(path, record)
        return record

    def page(self, entry: dict[str, Any], number: int, pdfium: Any) -> str:
        with canvas_pdf.pdfium_lock:
            document = pdfium.PdfDocument(str(self.data_dir / entry["local_path"]))
            try:
                page = document[number - 1]
                try:
                    png, _, _ = canvas_pdf.render_png(
                        page, pdfium, self.settings.dpi, self.settings.max_side
                    )
                finally:
                    page.close()
            finally:
                document.close()
        digest = hashlib.sha256(png).hexdigest()
        cached = self.cache / digest[:2] / f"{digest}.json"
        try:
            return json.loads(cached.read_text())["text"]
        except (FileNotFoundError, ValueError, KeyError):
            pass
        text = transcribe(self.settings, png, self.opener)
        _write_json(cached, {"text": text, "model": self.settings.model})
        return text

    def run_once(
        self, stop: threading.Event | None = None, limit: int | None = None
    ) -> int:
        """Transcribe what is missing, priority 1 pages everywhere before
        priority 2. Returns the number of pages transcribed or reused."""
        pdfium = canvas_pdf.load(self.deps, "pypdfium2", self.data_dir / "deps")
        done = 0
        files = self.files()
        for tier in (1, 2):
            for entry in files:
                path = self.data_dir / "vision" / "files" / f"{int(entry['id'])}.json"
                try:
                    record = self.record(entry, pdfium)
                except pdfium.PdfiumError:
                    continue  # unreadable PDF; read_course_file reports it
                failed = record.setdefault("failed", {})
                todo = sorted(
                    int(n)
                    for n, priority in record["needs"].items()
                    if priority == tier and n not in record["pages"] and n not in failed
                )
                for number in todo:
                    if (stop and stop.is_set()) or (limit and done >= limit):
                        return done
                    if limit is None and not self.settings.open_now():
                        return done  # the shared GPU is for others now
                    try:
                        record["pages"][str(number)] = self.page(entry, number, pdfium)
                        done += 1
                    except urllib.error.HTTPError as error:
                        error.close()
                        if error.code in BUSY:
                            raise  # loading or overloaded: the next round retries
                        # The endpoint refused this page (too large, bad output):
                        # skip it until the model or prompt changes.
                        failed[str(number)] = f"HTTP {error.code}"
                    except RepeatedOutput as error:
                        failed[str(number)] = f"repeated output: {error}"
                    _write_json(path, record)
        return done

    def serve(self, stop: threading.Event) -> None:
        """Keep transcribing in the background; an unreachable endpoint or a
        bad page waits for the next round instead of stopping the worker."""
        while not stop.is_set():
            if not self.settings.open_now():
                stop.wait(self.settings.idle)
                continue
            started = time.time()
            try:
                done = self.run_once(stop)
                if done:
                    print(
                        f"Transcribed {done} pages in {time.time() - started:.0f} s",
                        flush=True,
                    )
            except urllib.error.HTTPError as error:
                print(
                    f"Vision endpoint busy (HTTP {error.code}); retrying later",
                    flush=True,
                )
            except Exception:  # noqa: BLE001 - transcription must never stop syncing
                traceback.print_exc()
            stop.wait(self.settings.idle)
