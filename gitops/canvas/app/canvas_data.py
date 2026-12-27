"""Pure reads over the cached Canvas snapshot.

The sync worker writes one JSON snapshot; everything here takes that
snapshot as a dict and returns plain data, so the MCP server and the
tests share one implementation and never touch the network.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import math
import re
import urllib.parse
import zoneinfo
from collections import Counter
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

SCHEMA = 1
VERSION = "0.10.3"
# UW–Madison letter scale; individual syllabi may set their own cutoffs.
DEFAULT_TARGETS = {"A": 93.0, "AB": 88.0, "B": 83.0, "BC": 78.0, "C": 70.0}
DEFAULT_BASE_URL = "https://canvas.wisc.edu"
try:
    CENTRAL: dt.tzinfo = zoneinfo.ZoneInfo("America/Chicago")
except zoneinfo.ZoneInfoNotFoundError:  # image without tzdata
    CENTRAL = dt.timezone(dt.timedelta(hours=-6), "CST")
FILE_LINK = re.compile(r"/files/(\d+)")
# Submission types that mean nothing is handed in through Canvas.
# (file entry) -> extracted text per page, or None when not extracted.
FileText = Callable[[dict[str, Any]], list[str] | None]


class CanvasLookupError(Exception):
    """A course, page or file the caller named does not resolve."""


def load_snapshot(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if data.get("schema") != SCHEMA:
        return None
    return data


# Query parameters that grant access (verifier) or only steer the browser.
UNSAFE_PARAMS = {"verifier", "wrap", "download_frd", "access_token"}


def clean_url(url: str) -> str:
    """Drop access-granting and cosmetic parameters from a link."""
    parts = urllib.parse.urlsplit(url)
    if not parts.query:
        return url
    kept = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in UNSAFE_PARAMS
    ]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(kept)))


VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)
HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])",
    re.IGNORECASE,
)
# Zero-width and bidirectional controls: invisible to a reader, readable by a model.
INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def _hidden(attrs: dict[str, str | None]) -> bool:
    """Markup a person never sees: a classic place to hide instructions
    meant for an AI reading the page."""
    return (
        "hidden" in attrs
        or (attrs.get("aria-hidden") or "").lower() == "true"
        or bool(HIDDEN_STYLE.search(attrs.get("style") or ""))
    )


class _Text(HTMLParser):
    BLOCK = frozenset(
        {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.links: list[dict[str, Any]] = []
        self.images: list[dict[str, Any]] = []
        self.frames: list[dict[str, Any]] = []
        self.href: str | None = None
        self.anchor: list[str] = []
        # Open elements and whether each hides its content.
        self.stack: list[tuple[str, bool]] = []

    @property
    def concealed(self) -> bool:
        return self.skip > 0 or any(hidden for _, hidden in self.stack)

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag not in VOID_TAGS:
            self.stack.append((tag, _hidden(dict(attrs))))
        if tag in {"script", "style"}:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li" and not self.concealed:
            self.parts.append("- ")
        if tag == "a" and not self.concealed:
            href = dict(attrs).get("href")
            self.href = clean_url(href) if href else None
            self.anchor = []
        if tag == "img" and not self.concealed:
            self.image(dict(attrs))
        if tag == "iframe" and not self.concealed:
            frame = dict(attrs)
            if frame.get("src"):
                self.frames.append(
                    {"url": clean_url(frame["src"]), "title": frame.get("title")}
                )

    def image(self, attrs: dict[str, str | None]) -> None:
        """Equation-editor images become their LaTeX; other images leave a
        marker in the text and are listed, with a file_id when Canvas hosts them."""
        latex = attrs.get("data-equation-content")
        if latex is None and "equation_image" in (attrs.get("class") or ""):
            latex = (attrs.get("alt") or "").removeprefix("LaTeX: ")
        if latex:
            self.parts.append(f" \\({latex}\\) ")
            return
        src = attrs.get("src") or ""
        alt = (attrs.get("alt") or "").strip()
        match = FILE_LINK.search(src)
        entry: dict[str, Any] = {"alt": alt or None}
        if match:
            entry["file_id"] = int(match.group(1))
        elif src.startswith(("http://", "https://")):
            entry["url"] = clean_url(src)
        else:
            return  # data: URIs and other inline images carry nothing to fetch
        self.images.append(entry)
        where = f"file_id {entry['file_id']}" if match else entry["url"]
        self.parts.append(f" [image{': ' + alt if alt else ''}; {where}] ")

    def handle_endtag(self, tag: str) -> None:
        # Pop to the matching element; tolerates unclosed children.
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "a" and self.href:
            # Keep the target in the text so a reader can follow the link.
            self.parts.append(f" ({self.href})")
            match = FILE_LINK.search(self.href)
            self.links.append(
                {
                    "text": "".join(self.anchor).strip(),
                    "url": self.href,
                    "file_id": int(match.group(1)) if match else None,
                }
            )
            self.href = None

    def handle_data(self, data: str) -> None:
        if not self.concealed:
            self.parts.append(data)
            if self.href:
                self.anchor.append(data)


def _parse(markup: str | None) -> _Text:
    parser = _Text()
    parser.feed(markup or "")
    parser.close()
    return parser


def html_to_text(markup: str | None) -> str:
    if not markup:
        return ""
    text = INVISIBLE.sub("", "".join(_parse(markup).parts))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def html_links(markup: str | None) -> list[dict[str, Any]]:
    """Links in HTML; file_id is set for links to Canvas files."""
    return _parse(markup).links


def html_images(
    markup: str | None, course: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Images in HTML. With the course, Canvas-hosted ones carry their file
    name and whether the cache holds them for read_course_file."""
    files = {f["id"]: f for f in (course or {}).get("files", [])}
    images = _parse(markup).images
    for image in images:
        entry = files.get(image.get("file_id"))
        if entry is not None:
            image["name"] = entry.get("display_name")
            image["cached"] = bool(entry.get("local_path"))
    return images


def linked_file_ids(markup: str | None) -> list[int]:
    return [int(m) for m in FILE_LINK.findall(markup or "")]


PAGE_LINK = re.compile(r"/courses/(\d+)/(?:pages|wiki)/([^/?#\"'\s<>]+)")


def linked_page_slugs(markup: str | None, course_id: int) -> list[str]:
    """Slugs of this course's pages that the markup links to, in order."""
    out: list[str] = []
    for course, slug in PAGE_LINK.findall(html.unescape(markup or "")):
        slug = urllib.parse.unquote(slug).strip().lower()
        if int(course) == course_id and slug and slug not in out:
            out.append(slug)
    return out


def course_markup(course: dict[str, Any]) -> list[tuple[str, str | None, str | None]]:
    """(label, HTML, page slug) for every Canvas-authored text in a course."""
    front = course.get("front_page") or {}
    sources: list[tuple[str, str | None, str | None]] = [
        ("front page", front.get("body"), front.get("url")),
        ("syllabus", course.get("syllabus_html"), None),
    ]
    sources += [
        (f"page {p.get('title')}", p.get("body"), p.get("url"))
        for p in course.get("pages", [])
    ]
    sources += [
        (f"assignment {a.get('name')}", a.get("description"), None)
        for g in course.get("assignment_groups", [])
        for a in g.get("assignments", [])
    ]
    sources += [
        (f"announcement {a.get('title')}", a.get("message"), None)
        for a in course.get("announcements", [])
    ]
    for tab in course.get("navigation", []):
        markup = f'<a href="{html.escape(tab["url"])}">'
        markup += f"{html.escape(tab.get('label') or '')}</a>"
        sources.append((f"navigation {tab.get('label')}", markup, None))
    for module in course.get("modules", []):
        for item in module.get("items", []):
            if item.get("external_url"):
                markup = f'<a href="{html.escape(item["external_url"])}">'
                markup += f"{html.escape(item.get('title') or '')}</a>"
                sources.append((f"module {module.get('name')}", markup, None))
    return sources


# Kaltura entry ids, in MediaSpace links (/media/<title>/<id>, /media/t/<id>)
# and in player, KAF and LTI-launch URLs (entry_id/<id>, entryid=<id>).
MEDIASPACE = re.compile(
    r"mediaspace\.[\w.-]+/(?:media|id|embed)/(?:[^?#\s]*/)?([01]_[a-z0-9]{8})(?![a-z0-9])",
    re.IGNORECASE,
)
KALTURA_ENTRY = re.compile(
    r"kaltura\.com/.*?entry_?id[/=]([01]_[a-z0-9]{8})(?![a-z0-9])", re.IGNORECASE
)
KALTURA_PARTNER = re.compile(
    r"(?:/p/|partner_?id[/=]|https?://)(\d{3,})(?:-\d+\.kaf\.kaltura\.com|/)",
    re.IGNORECASE,
)
YOUTUBE = re.compile(
    r"(?:youtube(?:-nocookie)?\.com/(?:embed/|watch\?(?:[^#\s]*&)?v=|shorts/|live/)"
    r"|youtu\.be/)([\w-]{11})(?![\w-])"
)
LTI_EMBED = re.compile(
    r"/external_tools/retrieve\?.*resource_link_lookup_uuid=([0-9a-f-]{36})"
)


def video_ref(url: str, framed: bool = False) -> dict[str, Any] | None:
    """Recognize a direct recording or an iframe with a Canvas LTI lookup ID."""
    text = urllib.parse.unquote(urllib.parse.unquote(html.unescape(url)))
    match = MEDIASPACE.search(text) or KALTURA_ENTRY.search(text)
    if match:
        partner = KALTURA_PARTNER.search(text) if "kaltura.com" in text else None
        return {
            "video_id": match.group(1).lower(),
            "provider": "kaltura",
            "entry_id": match.group(1).lower(),
            "partner": partner.group(1) if partner else None,
            "url": url,
        }
    match = YOUTUBE.search(text)
    if match:
        return {
            "video_id": f"youtube-{match.group(1)}",
            "provider": "youtube",
            "url": url,
        }
    match = LTI_EMBED.search(text)
    if match and framed:
        return {"video_id": f"lti-{match.group(1)}", "provider": "lti", "url": url}
    return None


def html_videos(markup: str | None) -> list[dict[str, Any]]:
    """Videos embedded (iframes) or linked in HTML, each once, in order."""
    parsed = _parse(markup)
    found: dict[str, dict[str, Any]] = {}
    candidates = [(f["url"], f.get("title"), True) for f in parsed.frames]
    candidates += [(link["url"], link.get("text"), False) for link in parsed.links]
    for url, label, framed in candidates:
        video = video_ref(url, framed)
        if video is None:
            continue
        label = " ".join((label or "").split())
        known = found.setdefault(video["video_id"], video)
        if label and not known.get("label"):
            known["label"] = label
    return list(found.values())


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    moment = dt.datetime.fromisoformat(value)
    # Canvas sends UTC; a bare date or naive time is read as UTC too.
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)


def _central(value: str | None) -> str | None:
    """A Canvas timestamp as ISO 8601 in the course time zone (Central)."""
    moment = parse_time(value)
    return moment.astimezone(CENTRAL).isoformat() if moment else None


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


# Short subject names people type for UW subject codes (normalized).
SUBJECT_ALIASES = {
    "compsci": ("cs", "compsci", "computerscience"),
    "philos": ("phil", "philosophy"),
    "chem": ("chemistry",),
    "math": ("maths",),
    "ece": ("ece", "electricalengineering"),
    "stat": ("stats", "statistics"),
    "econ": ("economics",),
    "psych": ("psychology",),
    "biology": ("bio",),
    "physics": ("phys",),
    "english": ("eng",),
}
COURSE_CODE = re.compile(r"^(?:(?:FA|SP|SU)\d{2}\s+)?(.+?)\s+(\d{3})\b")
ACADEMIC_TERM = re.compile(r"^(Fall|Spring|Summer)\b")


def is_academic(course: dict[str, Any]) -> bool:
    """Credit courses; trainings and advising shells sit in 'Ongoing' terms."""
    return bool(
        ACADEMIC_TERM.match(course.get("term") or "")
        or re.match(r"^(FA|SP|SU)\d{2}\s", course.get("course_code") or "")
    )


def course_keys(course: dict[str, Any]) -> set[str]:
    """Normalized names a course answers to exactly: 'chem343', 'cs252', ..."""
    keys = {_norm(course.get("course_code") or "")}
    match = COURSE_CODE.match(course.get("course_code") or "")
    if match:
        subject, number = _norm(match.group(1)), match.group(2)
        keys.add(subject + number)
        keys.update(alias + number for alias in SUBJECT_ALIASES.get(subject, ()))
    return keys - {""}


def short_code(course: dict[str, Any]) -> str:
    """'FA26 COMPSCI 252 002' -> 'COMPSCI 252' for compact messages."""
    code = course.get("course_code") or course.get("name") or ""
    match = COURSE_CODE.match(code)
    return f"{match.group(1)} {match.group(2)}" if match else code


# (file entry) -> {"model": ..., "pages": {page number: text}}, or None.
Transcripts = Callable[[dict[str, Any]], dict[str, Any] | None]
TRANSCRIPT_NOTE = (
    "machine transcription of the page image; may contain errors, the page "
    "itself is authoritative"
)


def file_cache_identity(entry: dict[str, Any]) -> dict[str, Any]:
    identity = {"updated_at": entry.get("cached_updated_at", entry.get("updated_at"))}
    if "cached_updated_at" in entry:
        identity["local_path"] = entry.get("local_path")
    return identity


def transcript_loader(data_dir: Path) -> Transcripts:
    """Reads the vision model's page transcriptions (vision/files/<id>.json),
    ignoring any made for an older version of the file."""

    def load(entry: dict[str, Any]) -> dict[str, Any] | None:
        try:
            record = json.loads(
                (data_dir / "vision" / "files" / f"{int(entry['id'])}.json").read_text()
            )
        except (FileNotFoundError, ValueError):
            return None
        if not record.get("pages") or any(
            record.get(k) != v for k, v in file_cache_identity(entry).items()
        ):
            return None
        return {
            "model": record.get("model"),
            "pages": {int(n): text for n, text in record["pages"].items()},
        }

    return load


def file_text_loader(data_dir: Path) -> FileText:
    """Reads the per-page text the sync worker extracted into text/<id>.json."""

    def load(entry: dict[str, Any]) -> list[str] | None:
        try:
            record = json.loads(
                (data_dir / "text" / f"{int(entry['id'])}.json").read_text()
            )
        except (FileNotFoundError, ValueError):
            return None
        if any(
            record.get(k) != v
            for k, v in file_cache_identity(entry).items()
            if k in record or "cached_updated_at" in entry
        ):
            return None
        return record.get("pages")

    return load


# (video entry from the snapshot) -> its caption record, or None.
Captions = Callable[[dict[str, Any]], dict[str, Any] | None]
CAPTION_NOTE = (
    "lecture captions from the video host (machine-made unless labelled "
    "professional); spoken words only, not what was shown on screen"
)
SEGMENT_WORDS = 150


def caption_loader(data_dir: Path) -> Captions:
    """Reads the captions the sync worker stored in videos/<id>.json."""

    def load(video: dict[str, Any]) -> dict[str, Any] | None:
        key = video.get("entry_id") or video.get("video_id")
        if not key or not re.fullmatch(r"[01]_[a-z0-9]{8}|youtube-[\w-]{11}", key):
            return None
        try:
            record = json.loads((data_dir / "videos" / f"{key}.json").read_text())
        except (FileNotFoundError, ValueError):
            return None
        return record if record.get("cues") else None

    return load


def clock(seconds: float) -> str:
    """12:34, or 1:02:03 past an hour."""
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def parse_clock(value: Any) -> float:
    """Seconds from 754, "754", "12:34" or "1:02:03"."""
    if isinstance(value, int | float):
        return float(value)
    parts = str(value).strip().split(":")
    try:
        numbers = [float(p) for p in parts]
    except ValueError:
        raise CanvasLookupError(
            f"not a time: {value!r} (use seconds or mm:ss)"
        ) from None
    total = 0.0
    for number in numbers:
        total = total * 60 + number
    return total


def caption_segments(record: dict[str, Any]) -> list[tuple[float, float, str]]:
    """Cues joined into passages of about SEGMENT_WORDS words, broken at cue
    boundaries, as (start seconds, end seconds, text)."""
    out: list[tuple[float, float, str]] = []
    words: list[str] = []
    start = end = 0.0
    for begin, finish, text in record.get("cues") or []:
        if not words:
            start = begin / 1000
        words += text.split()
        end = finish / 1000
        if len(words) >= SEGMENT_WORDS:
            out.append((start, end, " ".join(words)))
            words = []
    if words:
        out.append((start, end, " ".join(words)))
    return out


def video_title(video: dict[str, Any]) -> str:
    return video.get("name") or video.get("label") or video["video_id"]


def find_course(snapshot: dict[str, Any], query: str | int) -> dict[str, Any]:
    courses = snapshot.get("courses", [])
    text = str(query).strip()
    if text.isdigit():
        for course in courses:
            if course["id"] == int(text):
                return course
    wanted = _norm(text)
    if not wanted:
        raise CanvasLookupError("name a course by id, code or part of its name")
    for candidates in (
        [c for c in courses if wanted in course_keys(c)],
        [
            c
            for c in courses
            if wanted in _norm(c.get("course_code") or "") or wanted in _norm(c["name"])
        ],
    ):
        # Prefer the current term when an old copy of the course is archived.
        current = [c for c in candidates if not c.get("archived")]
        for group in (candidates, current):
            if len(group) == 1:
                return group[0]
        if candidates:
            names = ", ".join(f"{c['course_code']} ({c['id']})" for c in candidates)
            raise CanvasLookupError(f"{text!r} matches several courses: {names}")
    names = ", ".join(
        f"{c['course_code']} ({c['id']})" for c in courses if is_academic(c)
    )
    raise CanvasLookupError(f"no course matches {text!r}; courses: {names}")


def _courses(
    snapshot: dict[str, Any], course: str | None, include_other: bool = False
) -> list[dict[str, Any]]:
    if course:
        return [find_course(snapshot, course)]
    courses = snapshot.get("courses", [])
    return courses if include_other else [c for c in courses if is_academic(c)]


def course_summary(
    snapshot: dict[str, Any], include_other: bool = False
) -> list[dict[str, Any]]:
    return [
        {
            "id": c["id"],
            "code": c.get("course_code"),
            "name": c["name"],
            "term": c.get("term"),
            "current_score": (c.get("score") or {}).get("current_score"),
            "current_grade": (c.get("score") or {}).get("current_grade"),
            "archived": bool(c.get("archived")),
        }
        for c in _courses(snapshot, None, include_other)
    ]


def _assignments(course: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [
        (group, assignment)
        for group in course.get("assignment_groups", [])
        for assignment in group.get("assignments", [])
    ]


def _submitted(submission: dict[str, Any] | None) -> bool:
    if not submission:
        return False
    return bool(submission.get("submitted_at")) or submission.get("workflow_state") in {
        "submitted",
        "graded",
        "pending_review",
    }


CANVAS_SUBMISSION = {
    "online_upload",
    "online_text_entry",
    "online_url",
    "online_quiz",
    "discussion_topic",
    "media_recording",
    "student_annotation",
}
# Where work goes when Canvas does not take it, read from the instructions.
PLATFORMS = (
    ("gradescope", re.compile(r"gradescope", re.IGNORECASE)),
    ("prairielearn", re.compile(r"prairie\s*learn", re.IGNORECASE)),
    (
        "google form",
        re.compile(r"docs\.google\.com/forms|forms\.gle|google form", re.IGNORECASE),
    ),
    ("github", re.compile(r"github\.com|github classroom", re.IGNORECASE)),
)
ACTION_WORDS = re.compile(
    r"\b(submit|upload|turn in|hand in|complete|take the|fill out|screenshot|present|attend)\b",
    re.IGNORECASE,
)
# Work whose score Canvas cannot show yet: its outcome is unknown, not remaining.
UNKNOWN_STATES = {"graded_hidden", "submitted_ungraded", "past_due_unknown", "missing"}


def assignment_state(assignment: dict[str, Any], now: dt.datetime) -> str:
    """graded, graded_hidden, submitted_ungraded, missing, past_due_unknown,
    upcoming, excused or unpublished."""
    submission = assignment.get("submission") or {}
    if not assignment.get("published", True):
        return "unpublished"
    if submission.get("excused"):
        return "excused"
    if submission.get("score") is not None:
        return "graded"
    if submission.get("missing"):
        return "missing"
    workflow = submission.get("workflow_state")
    if workflow == "graded":
        # Graded but no score visible: unposted, or synced from an external tool.
        return "graded_hidden"
    if workflow in {"submitted", "pending_review"} or submission.get("submitted_at"):
        return "submitted_ungraded"
    due = parse_time(assignment.get("due_at"))
    if due is not None and due < now:
        return "past_due_unknown"
    return "upcoming"


def work_status(
    assignment: dict[str, Any], now: dt.datetime, course: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What the assignment asks of you, kept apart from what Canvas can see.

    requires_student_action is True, False or None (unknown); completion is
    "done", "not_done" or "unknown" (work outside Canvas Canvas cannot see).
    """
    types = set(assignment.get("submission_types") or [])
    instructions = html_to_text(assignment.get("description"))
    links = " ".join(link["url"] for link in html_links(assignment.get("description")))
    canvas = bool(types & CANVAS_SUBMISSION)
    platform = "canvas" if canvas else None
    if not canvas:
        haystack = f"{assignment.get('name', '')} {instructions} {links}"
        platform = next(
            (name for name, pattern in PLATFORMS if pattern.search(haystack)), None
        )
        if platform is None and "external_tool" in types:
            platform = "external tool"
        elif platform is None and "on_paper" in types:
            platform = "in person"
    counts = (
        (assignment.get("points_possible") or 0) > 0
        and "not_graded" not in types
        and not assignment.get("omit_from_final_grade")
    )
    if canvas or platform or counts:
        action: bool | None = True
    elif ACTION_WORDS.search(instructions):
        action = None
    else:
        action = False
    state = assignment_state(assignment, now)
    if state in {"graded", "graded_hidden", "submitted_ungraded", "excused"}:
        completion = "done"
    elif canvas or state == "missing":
        completion = "not_done"
    else:
        completion = "unknown" if action is not False else "not_done"
    source = None
    policy = (course or {}).get("grading_policy", {}).get("homework_platform")
    if (
        platform == "external tool"
        and policy
        and re.search(
            r"\b(?:hw|homework)(?=\d|\b)", assignment.get("name", ""), re.IGNORECASE
        )
    ):
        platform = policy["value"]
        source = policy["source"]
    needed = (
        False
        if completion == "done" or state == "unpublished" or action is False
        else None
        if completion == "unknown" or action is None
        else True
    )
    return {
        "state": state,
        "assignment_requires_student_work": action,
        "action_needed_now": needed,
        "action_reason": None
        if needed is False
        else "verify completion"
        if needed is None
        else "missing"
        if state == "missing"
        else "no submission recorded",
        **({"platform_source": source} if source else {}),
        "counts_toward_grade": counts,
        "requires_canvas_submission": canvas,
        "requires_student_action": action,
        "submission_platform": platform,
        "completion": completion,
    }


def upcoming_assignments(
    snapshot: dict[str, Any],
    now: dt.datetime,
    days: int,
    course: str | None = None,
    include_other: bool = False,
) -> list[dict[str, Any]]:
    end = now + dt.timedelta(days=days)
    rows = []
    for c in _courses(snapshot, course, include_other):
        for group, assignment in _assignments(c):
            due = parse_time(assignment.get("due_at"))
            if due is None or not now <= due <= end:
                continue
            rows.append(
                {
                    "course": c.get("course_code"),
                    "assignment": assignment["name"],
                    "group": group.get("name"),
                    "due_at": assignment["due_at"],
                    "points_possible": assignment.get("points_possible"),
                    "id": assignment.get("id"),
                    **work_status(assignment, now, c),
                    "url": assignment.get("html_url"),
                }
            )
    return sorted(rows, key=lambda row: row["due_at"])


def find_assignment(course: dict[str, Any], query: str | int) -> dict[str, Any]:
    text = str(query).strip()
    assignments = _assignments(course)
    if text.isdigit():
        for _, assignment in assignments:
            if assignment.get("id") == int(text):
                return assignment
    wanted = _norm(text)
    exact = [a for _, a in assignments if _norm(a["name"]) == wanted]
    matches = exact or [
        a for _, a in assignments if wanted and wanted in _norm(a["name"])
    ]
    if len(matches) == 1:
        return matches[0]
    names = ", ".join(f"{a['name']} ({a.get('id')})" for a in matches)
    if not matches:
        raise CanvasLookupError(
            f"no assignment matches {text!r} in {course.get('course_code')}"
        )
    raise CanvasLookupError(f"{text!r} matches several assignments: {names}")


def embedded_criteria(markup: str | None) -> list[dict[str, str]]:
    """Only read explicit two-column criterion tables with a header."""
    criteria = []
    for table in re.findall(
        r"<table\b[^>]*>(.*?)</table>", markup or "", re.IGNORECASE | re.DOTALL
    ):
        header = False
        for row in re.findall(
            r"<tr\b[^>]*>(.*?)</tr>", table, re.IGNORECASE | re.DOTALL
        ):
            cells = [
                html_to_text(cell).strip()
                for cell in re.findall(
                    r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row, re.IGNORECASE | re.DOTALL
                )
            ]
            if len(cells) != 2 or not all(cells):
                continue
            if cells[0].casefold() in {"criterion", "criteria", "evaluation criteria"}:
                header = True
            elif header:
                criteria.append({"criterion": cells[0], "details": cells[1]})
    return criteria


def assignment_detail(
    course: dict[str, Any], assignment: dict[str, Any], now: dt.datetime
) -> dict[str, Any]:
    group = next(
        (g.get("name") for g, a in _assignments(course) if a is assignment), None
    )
    submission = assignment.get("submission") or {}
    feedback = assignment.get("feedback") or {}
    assessed = feedback.get("rubric") or {}
    rubric = [
        {
            "criterion": criterion.get("description"),
            "details": criterion.get("long_description"),
            "points": criterion.get("points"),
            "ratings": [
                {"rating": r.get("description"), "points": r.get("points")}
                for r in criterion.get("ratings") or []
            ],
            # Your score and the grader's note on this criterion, if graded.
            "earned": (assessed.get(str(criterion.get("id"))) or {}).get("points"),
            "grader_comment": (assessed.get(str(criterion.get("id"))) or {}).get(
                "comments"
            )
            or None,
        }
        for criterion in assignment.get("rubric") or []
    ]
    return {
        "course": course.get("course_code"),
        "id": assignment.get("id"),
        "name": assignment["name"],
        "group": group,
        "due_at": assignment.get("due_at"),
        "unlock_at": assignment.get("unlock_at"),
        "lock_at": assignment.get("lock_at"),
        "points_possible": assignment.get("points_possible"),
        **work_status(assignment, now, course),
        "submission_types": assignment.get("submission_types"),
        "allowed_attempts": assignment.get("allowed_attempts"),
        "instructions": html_to_text(assignment.get("description")),
        "links": html_links(assignment.get("description")),
        "images": html_images(assignment.get("description"), course),
        "rubric": rubric,
        "instruction_criteria": embedded_criteria(assignment.get("description")),
        "submission": {
            "submitted_in_canvas": _submitted(submission),
            **{
                k: submission.get(k)
                for k in (
                    "submitted_at",
                    "score",
                    "grade",
                    "late",
                    "missing",
                    "excused",
                )
            },
        },
        "comments": feedback.get("comments") or [],
        "url": assignment.get("html_url"),
    }


def recent_feedback(
    snapshot: dict[str, Any],
    now: dt.datetime,
    days: int,
    course: str | None = None,
) -> list[dict[str, Any]]:
    """Instructor comments and rubric notes on your submissions, newest first."""
    start = now - dt.timedelta(days=days)
    rows = []
    for c in _courses(snapshot, course):
        for _, a in _assignments(c):
            feedback = a.get("feedback") or {}
            submission = a.get("submission") or {}
            comments = [
                comment
                for comment in feedback.get("comments") or []
                if (parse_time(comment.get("created_at")) or start) >= start
            ]
            graded = parse_time(submission.get("graded_at"))
            rubric_notes = [
                note.get("comments")
                for note in (feedback.get("rubric") or {}).values()
                if note.get("comments")
            ]
            recent_grade = graded is not None and graded >= start
            if not comments and not (rubric_notes and recent_grade):
                continue
            rows.append(
                {
                    "course": c.get("course_code"),
                    "assignment": a["name"],
                    "assignment_id": a.get("id"),
                    "score": submission.get("score"),
                    "points_possible": a.get("points_possible"),
                    "graded_at": submission.get("graded_at"),
                    "comments": comments,
                    "rubric_notes": rubric_notes if recent_grade else [],
                    "url": a.get("html_url"),
                }
            )
    return sorted(
        rows,
        key=lambda r: max(
            [r["graded_at"] or ""] + [c.get("created_at") or "" for c in r["comments"]]
        ),
        reverse=True,
    )


MONTHS = {
    name: number
    for number, name in enumerate(
        [
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ],
        1,
    )
}
MONTH_DATE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(\d{4}))?\b",
    re.IGNORECASE,
)
NUMERIC_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")
TIME = re.compile(
    # "5:05 PM", "7:25-9:25 PM" and "5:05 PM - 7:05 PM".
    r"\b(\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?\s*)?(?:[-–]\s*\d{1,2}(?::\d{2})?\s*)?[ap]\.?m\.?)",
    re.IGNORECASE,
)
# "final" alone is an exam; "final project/essay/grade" is not.
EXAM = re.compile(
    r"\b(exams?|midterms?|final(?!\s+(?:project|essay|paper|report|presentation|grade|draft|version)s?\b))\b",
    re.IGNORECASE,
)


WEEKDAY = re.compile(
    r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday|s|\.)?\b",
    re.IGNORECASE,
)
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
YEAR = re.compile(r"\b(20\d{2})\b")
# Lines about other work that merely mention an exam ("homework is due the
# Friday after the midterm", "midterm solutions posted").
NOT_EXAM_EVENT = re.compile(
    r"\b(homework|hw\s*\d*|problem sets?|due|deadlines?|extensions?|office hours"
    r"|regrades?|solutions?|grades? (?:posted|released))\b",
    re.IGNORECASE,
)
EXAM_ADMIN = re.compile(
    r"\b(?:e-?mails?|notifications?)\b[^.;\n]{0,160}\b(?:sent|posted|released|distributed)\b"
    r"|\b(?:room|seating) assignments?\b[^.;\n]{0,100}\b(?:sent|posted|released)\b",
    re.IGNORECASE,
)
EXAM_ROOM = re.compile(
    r"\b(?:room|location|venue)\s*:\s*(?P<room>[^.;\n]+)", re.IGNORECASE
)
MAKEUP = re.compile(r"\b(make-?\s?up|conflict|alternate)\b", re.IGNORECASE)
CLOCK = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?m?\.?", re.IGNORECASE)


def _clock(text: str, meridiem: str | None) -> tuple[int, int] | None:
    match = CLOCK.fullmatch(text.strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    half = (match.group(3) or meridiem or "").lower()
    if not half or not (1 <= hour <= 12) or minute > 59:
        return None
    return (hour % 12 + (12 if half == "p" else 0), minute)


def _times(date: dt.date, text: str | None) -> tuple[str | None, str | None]:
    """'5:05 PM - 7:05 PM' or '7:25-9:25 PM' on a date -> ISO start/end in Central."""
    if not text:
        return None, None
    parts = re.split(r"\s*[-–]\s*", text.strip())
    meridiem = re.search(r"([ap])\.?m\.?\s*$", parts[-1], re.IGNORECASE)
    fallback = meridiem.group(1) if meridiem else None
    clocks = [_clock(part, fallback) for part in parts[:2]]
    if not clocks or clocks[0] is None:
        return None, None
    if len(clocks) > 1 and clocks[1] is not None and clocks[0] > clocks[1]:
        # '11:30-1:30 PM' crosses noon: the unmarked start is the morning one.
        clocks[0] = _clock(parts[0], "a") or clocks[0]

    def at(clock: tuple[int, int]) -> str:
        return dt.datetime(
            date.year, date.month, date.day, *clock, tzinfo=CENTRAL
        ).isoformat()

    end = at(clocks[1]) if len(clocks) > 1 and clocks[1] is not None else None
    return at(clocks[0]), end


def _term_year(course: dict[str, Any], month: int, day: int, now: dt.datetime) -> int:
    """Year for a date written without one: the one inside the course's term."""
    start = parse_time(course.get("start_at"))
    end = parse_time(course.get("end_at"))
    candidates = sorted({now.year - 1, now.year, now.year + 1})
    for year in candidates:
        try:
            moment = dt.datetime(year, month, day, tzinfo=dt.UTC)
        except ValueError:
            continue
        if (
            start
            and end
            and start - dt.timedelta(days=30) <= moment <= end + dt.timedelta(days=30)
        ):
            return year
    # No term dates: the occurrence closest to now.
    return min(
        candidates,
        key=lambda y: abs(
            (dt.datetime(y, month, min(day, 28), tzinfo=dt.UTC) - now).days
        ),
    )


SECTION_REFS = re.compile(
    r"\b(?:sections?|lecs?)\s*[:#]?\s*(\d{1,3}(?:\s*(?:,\s*(?:and\s+)?|and\s+|&\s*|/\s*)\d{1,3})*)\b",
    re.IGNORECASE,
)
SECTION_SUFFIX = re.compile(r"\b\d{3}[- ](\d{3})(?:\b|$)")


def section_code(name: str | None) -> str | None:
    text = name or ""
    match = (
        SECTION_REFS.search(text)
        or SECTION_SUFFIX.search(text)
        or re.fullmatch(r"\s*(\d{3})\s*", text)
    )
    if match and re.fullmatch(r"\d{1,3}", match[1]):
        return match[1].zfill(3)
    return None


def exam_sections(text: str) -> list[str]:
    return sorted(
        {
            part.zfill(3)
            for match in SECTION_REFS.finditer(text)
            for part in re.findall(r"\d+", match[1])
        }
    )


def student_sections(course: dict[str, Any]) -> list[str]:
    if course.get("student_section_ids"):
        return course.get("student_section_codes", [])
    inferred = section_code(course.get("course_code")) or section_code(
        course.get("name")
    )
    return [inferred] if inferred else []


def exam_applies_to_student(course: dict[str, Any], sections: list[str]) -> bool | None:
    if not sections:
        return None
    codes = student_sections(course)
    if set(codes) & set(sections):
        return True
    if course.get("sections_complete") or (
        codes and not course.get("student_section_ids")
    ):
        return False
    return None


def exam_type(title: str) -> str | None:
    match = re.search(r"\b(final|midterm)s?\b", title, re.IGNORECASE)
    return match[1].lower() if match else None


def exam_dates_in_text(
    course: dict[str, Any],
    text: str,
    now: dt.datetime,
    year_hint: int | None = None,
    title_hint: str = "",
) -> list[dict[str, Any]]:
    """Exam events in text, e.g. 'Final exam: Thu Dec 17, 5:05-7:05 PM'.

    The year comes from the date itself, else the line, else year_hint (a
    year in the page or file title: an archived '..., 2025' page stays in
    2025), else the course's term. A weekday named on the line must match
    the date or the date is rejected. Lines about homework, deadlines,
    extensions or solutions that merely mention an exam are skipped.
    """
    found = []
    heading = title_hint if EXAM.search(title_hint) else ""
    pending_sections: list[str] = []
    section_scope: list[str] = []
    last_exam: dict[str, Any] | None = None
    for line in re.split(r"\n|(?<=;)\s+", text):
        if (
            not line.strip()
            or NOT_EXAM_EVENT.search(line)
            or EXAM_ADMIN.search(line)
            or re.search(
                r"\b(?:alternate|conflict|make-?up) exam requests?\b",
                line,
                re.IGNORECASE,
            )
        ):
            if re.match(
                r"^\s*(?:alternate|conflict|make-?up) exam requests?\b",
                line,
                re.IGNORECASE,
            ):
                last_exam = None
            continue
        explicit_exam = EXAM.search(line)
        sections = exam_sections(line)
        context = line if explicit_exam else heading
        if not context:
            continue
        dates = []
        date_text = SECTION_REFS.sub("", line)
        for match in MONTH_DATE.finditer(date_text):
            month = MONTHS[match.group(1).lower()[:3]]
            dates.append((month, int(match.group(2)), match.group(3)))
        for match in NUMERIC_DATE.finditer(date_text):
            dates.append((int(match.group(1)), int(match.group(2)), match.group(3)))
        if not dates:
            if explicit_exam and re.match(
                r"^\s*(?:[-•]\s*)?(?:(?:alternate|conflict|make-?up)\s+)?(?:final|midterm|exam)\b",
                line,
                re.IGNORECASE,
            ):
                heading = line
                pending_sections = sections
                last_exam = None
            elif sections and SECTION_REFS.match(line.lstrip("- •")):
                room = line.partition(":")[2].split(" (http", 1)[0].strip()
                if room and last_exam is not None:
                    last_exam["applicable_sections"] = sorted(
                        {*last_exam["applicable_sections"], *sections}
                    )
                    last_exam.setdefault("locations_by_section", {}).update(
                        dict.fromkeys(sections, room)
                    )
                elif re.search(r"\b(?:below|students?|only)\b", line, re.IGNORECASE):
                    section_scope = sections
                    last_exam = None
                else:
                    pending_sections = sections
        if not explicit_exam and not (
            sections
            or pending_sections
            or re.match(
                r"^\s*(?:[-•]\s*)?(?:(?:mon|tue|wed|thu|fri|sat|sun)\w*\.?[, ]+)?"
                r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|\d{1,2}/)",
                line,
                re.IGNORECASE,
            )
        ):
            continue
        if len(dates) != 1:
            # Several dates on one line are a list or a range, not one exam.
            continue
        sections = sections or pending_sections or section_scope
        if (
            not explicit_exam
            and not sections
            and re.fullmatch(r"\s*[-•]?\s*\d{1,2}/\d{1,2}\s*", line)
        ):
            # A bare fraction in a table is not evidence that an exam occurs.
            continue
        pending_sections = []
        month, day, explicit = dates[0]
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        line_years = YEAR.findall(line)
        if explicit:
            year = int(explicit) + (2000 if len(explicit) == 2 else 0)
        elif len(set(line_years)) == 1:
            year = int(line_years[0])
        elif year_hint:
            year = year_hint
        else:
            year = _term_year(course, month, day, now)
        try:
            date = dt.date(year, month, day)
        except ValueError:
            continue
        weekday = WEEKDAY.search(line)
        if weekday and WEEKDAYS.index(weekday.group(1).lower()) != date.weekday():
            continue
        time = TIME.search(line)
        time_text = time.group(1).strip() if time else None
        start_at, end_at = _times(date, time_text)
        room = EXAM_ROOM.search(line)
        last_exam = {
            "date": date.isoformat(),
            "time": time_text,
            "start_at": start_at,
            "end_at": end_at,
            "kind": "makeup exam"
            if MAKEUP.search(context) or MAKEUP.search(line)
            else "exam",
            "exam_type": exam_type(context),
            "applicable_sections": sections,
            "location": room["room"].split(" (http", 1)[0].strip(" ,")
            if room
            else None,
            "text": " ".join(line.split())[:200],
        }
        found.append(last_exam)
    return found


def _title_year(title: str | None) -> int | None:
    years = set(YEAR.findall(title or ""))
    return int(years.pop()) if len(years) == 1 else None


def calendar_id(course_id: int, event_id: int) -> str:
    return f"{course_id}:calendar:{event_id}"


def exam_schedule(
    snapshot: dict[str, Any],
    now: dt.datetime,
    course: str | None = None,
    include_past: bool = False,
    file_text: FileText | None = None,
) -> dict[str, Any]:
    """Exams from the course calendar, exam assignments and syllabus or page text.

    Calendar events and assignments are Canvas's own dates (confidence
    "canvas"); dates read from text are "syllabus text" and worth confirming.
    coverage says what was searched per course: an empty list means none
    were found there, not that a course has no exams.
    """
    today = now.astimezone(CENTRAL).date()
    # One exam per course, day and kind: the syllabus, a page and the
    # calendar describing the same final merge into one entry.
    entries: dict[tuple[Any, str, str, tuple[str, ...]], dict[str, Any]] = {}
    coverage = []

    def add(
        c: dict[str, Any],
        title: str,
        when: str,
        source: dict[str, Any],
        confidence: str,
        kind: str = "exam",
        **extra: Any,
    ) -> None:
        moment = parse_time(when)
        if moment is None:
            return
        day = moment.astimezone(CENTRAL).date() if "T" in when else moment.date()
        if day < today and not include_past:
            return
        sections = extra.pop("applicable_sections", None) or exam_sections(title)
        exam_kind = extra.pop("exam_type", None) or exam_type(title)
        rooms = extra.pop("locations_by_section", None) or {}
        matching_rooms = {rooms[code] for code in student_sections(c) if code in rooms}
        if len(matching_rooms) == 1 and not extra.get("location"):
            extra["location"] = next(iter(matching_rooms))
        if rooms:
            extra["locations_by_section"] = rooms
        key = (c["id"], day.isoformat(), kind, tuple(sections))
        existing = entries.get(key)
        unscoped = (*key[:3], ())
        if sections and not existing and unscoped in entries:
            existing = entries.pop(unscoped)
            existing.update(
                applicable_sections=sections,
                applies_to_student=exam_applies_to_student(c, sections),
                exam_type=exam_kind or existing.get("exam_type"),
            )
            entries[key] = existing
        if existing and (existing["confidence"] == "canvas" or confidence != "canvas"):
            if source not in existing["sources"]:
                existing["sources"].append(source)
            for field in (
                "time",
                "start_at",
                "end_at",
                "location",
                "locations_by_section",
            ):
                if not existing.get(field) and extra.get(field):
                    existing[field] = extra[field]
            return
        # An exam assignment's due date is when it closes, not when it starts.
        timed = "T" in when and source["kind"] != "assignment"
        entries[key] = {
            "course": c.get("course_code"),
            "kind": kind,
            "title": title,
            "date": day.isoformat(),
            "start_at": moment.astimezone(CENTRAL).isoformat() if timed else None,
            "end_at": None,
            "time": None,
            "location": None,
            "confidence": confidence,
            "exam_type": exam_kind,
            "applicable_sections": sections,
            "applies_to_student": exam_applies_to_student(c, sections),
            **{k: v for k, v in extra.items() if v is not None},
            "sources": [source, *(existing["sources"] if existing else [])],
        }

    for c in _courses(snapshot, course):
        scanned = {
            "calendar_events": 0,
            "exam_assignments": 0,
            "syllabus": False,
            "pages": 0,
            "syllabus_files": 0,
        }
        for event in c.get("calendar", []):
            scanned["calendar_events"] += 1
            if EXAM.search(event.get("title") or "") and event.get("start_at"):
                add(
                    c,
                    event["title"],
                    event["start_at"],
                    {
                        "kind": "calendar",
                        "event_id": event.get("id"),
                        "title": event.get("title"),
                        "url": event.get("html_url"),
                    },
                    "canvas",
                    "makeup exam"
                    if MAKEUP.search(event.get("title") or "")
                    else "exam",
                    end_at=_central(event.get("end_at")),
                    location=event.get("location_name"),
                    url=event.get("html_url"),
                )
        for group, a in _assignments(c):
            named = EXAM.search(a["name"]) or EXAM.search(group.get("name") or "")
            if named and a.get("due_at"):
                scanned["exam_assignments"] += 1
                add(
                    c,
                    a["name"],
                    a["due_at"],
                    {
                        "kind": "assignment",
                        "title": a["name"],
                        "assignment_id": a.get("id"),
                        "url": a.get("html_url"),
                    },
                    "canvas",
                    "makeup exam" if MAKEUP.search(a["name"]) else "exam",
                    due_at=_central(a["due_at"]),
                    url=a.get("html_url"),
                )
        texts: list[tuple[dict[str, Any], str, int | None]] = []
        syllabus = html_to_text(c.get("syllabus_html"))
        if syllabus:
            scanned["syllabus"] = True
            texts.append(
                (
                    {
                        "kind": "syllabus",
                        "title": "Syllabus",
                        "url": page_url(snapshot, c, "").removesuffix("/pages/")
                        + "/assignments/syllabus",
                    },
                    syllabus,
                    None,
                )
            )
        for p in c.get("pages", []):
            scanned["pages"] += 1
            source = {
                "kind": "page",
                "title": p.get("title"),
                "page": p.get("url"),
                "url": page_url(snapshot, c, p.get("url", "")),
            }
            texts.append(
                (source, html_to_text(p.get("body")), _title_year(p.get("title")))
            )
        for f in c.get("files", []):
            if "syllab" in (f.get("display_name") or "").lower() and file_text:
                scanned["syllabus_files"] += 1
                for number, page in enumerate(file_text(f) or [], 1):
                    source = {
                        "kind": "file",
                        "title": f.get("display_name"),
                        "file_id": f["id"],
                        "page_number": number,
                        "url": file_url(snapshot, c, f["id"]),
                    }
                    texts.append((source, page, _title_year(f.get("display_name"))))
        for source, text, hint in texts:
            for found in exam_dates_in_text(
                c, text, now, hint, source.get("title") or ""
            ):
                add(
                    c,
                    found["text"],
                    found["date"],
                    source,
                    "syllabus text",
                    found["kind"],
                    time=found["time"],
                    start_at=found["start_at"],
                    end_at=found["end_at"],
                    applicable_sections=found["applicable_sections"],
                    exam_type=found["exam_type"],
                    location=found.get("location"),
                    locations_by_section=found.get("locations_by_section"),
                )
        found_here = sum(1 for key in entries if key[0] == c["id"])
        coverage.append(
            {
                "course": c.get("course_code"),
                "searched": scanned,
                "exams_found": found_here,
                "student_section_codes": student_sections(c),
                "section_source": "enrollment"
                if c.get("student_section_ids")
                else "course code"
                if student_sections(c)
                else None,
            }
        )
    for (cid, day, kind, sections), exam in entries.items():
        sources = exam["sources"]
        native = next(
            (s["event_id"] for s in sources if s.get("event_id") is not None), None
        )
        assignment = next(
            (s["assignment_id"] for s in sources if s.get("assignment_id") is not None),
            None,
        )
        exam["event_id"] = (
            calendar_id(cid, native)
            if native is not None
            else f"{cid}:assignment:{assignment}"
            if assignment is not None
            else f"{cid}:{kind.replace(' ', '-')}:{day}:{','.join(sections) or 'all'}"
        )
        # Prefer a dedicated notice to recurring course home pages.
        primary = max(
            sources,
            key=lambda source: (
                bool(source.get("url")),
                source["kind"] == "calendar",
                bool(
                    re.search(
                        r"\b(?:final|exam|midterm)s?\b",
                        source.get("title") or "",
                        re.IGNORECASE,
                    )
                ),
            ),
        )
        exam.update(primary_source=primary, corroborating_source_count=len(sources) - 1)
        if not exam.get("url"):
            exam["url"] = primary.get("url")
    exams = sorted(entries.values(), key=lambda e: (e["date"], e["course"] or ""))
    return {
        "exams": exams,
        "coverage": coverage,
        "note": (
            "Dates with confidence 'syllabus text' were read from text; confirm them. "
            "A course with no exams listed had none in the sources searched, which "
            "does not mean it has none."
        ),
    }


def exam_contexts(exams: list[dict[str, Any]]) -> dict[tuple[str, int], dict[str, Any]]:
    """Join merged instructor evidence back to original Canvas rows by ID."""
    contexts = {}
    for exam in exams:
        for source in exam["sources"]:
            kind = source["kind"]
            identifier = (
                source.get("event_id")
                if kind == "calendar"
                else source.get("assignment_id")
            )
            if identifier is None:
                continue
            contexts[kind, identifier] = {
                key: exam[key]
                for key in (
                    "location",
                    "url",
                    "start_at",
                    "end_at",
                    "time",
                    "primary_source",
                    "corroborating_source_count",
                    "applicable_sections",
                    "applies_to_student",
                    "confidence",
                    "date",
                    "exam_type",
                )
                if exam.get(key) is not None
            }
    return contexts


def schedule(
    snapshot: dict[str, Any],
    now: dt.datetime,
    days: int,
    course: str | None = None,
    file_text: FileText | None = None,
) -> list[dict[str, Any]]:
    """One timeline: calendar events, assignment deadlines and exams."""
    end = now + dt.timedelta(days=days)
    rows = []
    exams = exam_schedule(snapshot, now, course, file_text=file_text)["exams"]
    contexts = exam_contexts(exams)
    for c in _courses(snapshot, course):
        for event in c.get("calendar", []):
            title = event.get("title") or ""
            sections = exam_sections(title) if EXAM.search(title) else []
            if sections and exam_applies_to_student(c, sections) is not True:
                continue
            start = parse_time(event.get("start_at"))
            context = contexts.get(("calendar", event.get("id")), {})
            if start and now <= start <= end:
                rows.append(
                    {
                        "course": c.get("course_code"),
                        "kind": "event",
                        "event_id": calendar_id(c["id"], event["id"])
                        if "id" in event
                        else None,
                        **context,
                        "title": event.get("title"),
                        "at": event["start_at"],
                        "end_at": event.get("end_at") or context.get("end_at"),
                        "location": event.get("location_name")
                        or context.get("location"),
                        "url": event.get("html_url") or context.get("url"),
                    }
                )
        for _, a in _assignments(c):
            due = parse_time(a.get("due_at"))
            if due and now <= due <= end:
                rows.append(
                    {
                        "course": c.get("course_code"),
                        "kind": "due",
                        "event_id": f"{c['id']}:assignment:{a['id']}",
                        **contexts.get(("assignment", a.get("id", -1)), {}),
                        "title": a["name"],
                        "at": a["due_at"],
                        **{
                            k: v
                            for k, v in work_status(a, now, c).items()
                            if k
                            in {
                                "action_needed_now",
                                "action_reason",
                                "assignment_requires_student_work",
                                "requires_student_action",
                                "submission_platform",
                                "completion",
                            }
                        },
                        "url": a.get("html_url"),
                    }
                )
    for exam in exams:
        if (
            exam["confidence"] != "canvas"
            and exam["date"] <= end.date().isoformat()
            and (not exam["applicable_sections"] or exam["applies_to_student"] is True)
        ):
            # Canvas-dated exams are already listed as events or deadlines.
            rows.append(
                {
                    "course": exam["course"],
                    "event_id": exam["event_id"],
                    **{
                        k: exam.get(k)
                        for k in (
                            "location",
                            "url",
                            "start_at",
                            "applicable_sections",
                            "applies_to_student",
                            "confidence",
                            "primary_source",
                            "corroborating_source_count",
                            "exam_type",
                        )
                    },
                    "kind": f"{exam['kind']} (from syllabus text)",
                    "title": exam["title"],
                    "at": exam.get("start_at") or exam["date"],
                    "end_at": exam.get("end_at"),
                    "time": exam.get("time"),
                }
            )
    return sorted(rows, key=lambda r: parse_time(r["at"]) or now)


def missing_assignments(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    by_id = {c["id"]: c.get("course_code") for c in snapshot.get("courses", [])}
    return [
        {
            "course": by_id.get(item.get("course_id"), item.get("course_id")),
            "assignment": item.get("name"),
            "due_at": item.get("due_at"),
            "points_possible": item.get("points_possible"),
            "url": item.get("html_url"),
        }
        for item in snapshot.get("missing", [])
    ]


def _counted(assignment: dict[str, Any]) -> bool:
    return (
        not assignment.get("omit_from_final_grade")
        and assignment.get("published", True)
        and (assignment.get("points_possible") or 0) > 0
    )


def assignment_coverage(course: dict[str, Any]) -> dict[str, Any]:
    error = (course.get("errors") or {}).get("assignments")
    return {"synced_at": course.get("assignments_synced_at"), "error": error}


def course_grades(course: dict[str, Any]) -> dict[str, Any]:
    graded = []
    for group, assignment in _assignments(course):
        submission = assignment.get("submission") or {}
        if submission.get("score") is None and not submission.get("excused"):
            continue
        graded.append(
            {
                "group": group.get("name"),
                "assignment": assignment["name"],
                "score": submission.get("score"),
                "points_possible": assignment.get("points_possible"),
                "grade": submission.get("grade"),
                "excused": bool(submission.get("excused")),
                "late": bool(submission.get("late")),
                "graded_at": submission.get("graded_at"),
            }
        )
    return {
        "course": course.get("course_code"),
        "canvas": course.get("score"),
        "graded": sorted(graded, key=lambda r: r["graded_at"] or "", reverse=True),
        "assignment_coverage": assignment_coverage(course),
    }


def _number(value: Any, what: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise CanvasLookupError(f"{what} must be a number") from None
    if not math.isfinite(number) or not low < number <= high:
        raise CanvasLookupError(
            f"{what} must be greater than {low:g} and at most {high:g}"
        )
    return number


def _match_group(groups: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    wanted = _norm(name)
    return next((g for g in groups if _norm(str(g["name"])) == wanted), None)


def _group_score(
    group: dict[str, Any], upcoming: float | None, unknown: float | None
) -> tuple[float, float]:
    """(earned, possible) after drop rules. upcoming/unknown None leave that
    work out (Canvas's current score); a number scores it at that fraction."""
    scored: list[tuple[float, float, bool]] = []
    for item in group["items"]:
        if item["kind"] == "graded":
            scored.append((item["score"], item["points"], item["never_drop"]))
        elif item["kind"] == "remaining" and upcoming is not None:
            scored.append(
                (upcoming * item["points"], item["points"], item["never_drop"])
            )
        elif item["kind"] == "unknown" and unknown is not None:
            scored.append(
                (unknown * item["points"], item["points"], item["never_drop"])
            )
    # Lowest share of points first; never_drop items and the last item stay.
    order = sorted(
        (i for i, (_, points, keep) in enumerate(scored) if not keep and points > 0),
        key=lambda i: scored[i][0] / scored[i][1],
    )
    budget = max(len(scored) - 1, 0)
    lowest = order[: min(group["drop_lowest"], budget)]
    budget -= len(lowest)
    rest = order[len(lowest) :]
    highest = (
        rest[len(rest) - min(group["drop_highest"], budget, len(rest)) :]
        if group["drop_highest"]
        else []
    )
    dropped = set(lowest) | set(highest)
    kept = [entry for i, entry in enumerate(scored) if i not in dropped]
    return sum(e for e, _, _ in kept), sum(p for _, p, _ in kept)


def project_grade(
    course: dict[str, Any],
    targets: dict[str, float] | None = None,
    future_work: list[dict[str, Any]] | None = None,
    group_weights: dict[str, float] | None = None,
    group_rules: dict[str, dict[str, int]] | None = None,
    now: dt.datetime | None = None,
    assignment_scores: dict[str, float] | None = None,
    group_scores: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Current percentage and the average needed on work not yet scored.

    Every counted assignment is graded (score known), remaining (can still
    be done) or unknown (done or past due, but its score is hidden, ungraded
    or missing). Remaining work earns one common fraction of its points;
    unknown work is never treated as still to come. A weighted group with
    nothing posted (a final exam not in Canvas) is remaining work at that
    fraction of its weight.

    Syllabus policy Canvas lacks can be supplied: future_work items
    {"name", "points"[, "group"]} or {"name", "weight"} (weighted courses),
    group_weights {"Exams": 75, ...} and group_rules
    {"Assignments": {"drop_lowest": 1}}. Canvas's own drop rules apply.
    """
    now = now or dt.datetime.now(dt.UTC)
    cutoffs = {
        str(letter): _number(value, f"target {letter}", 0, 100)
        for letter, value in (targets or DEFAULT_TARGETS).items()
    }
    weighted = bool(course.get("apply_group_weights")) or bool(group_weights)
    groups: list[dict[str, Any]] = []
    existing: dict[str, tuple[dict[str, Any], str]] = {}
    for group in course.get("assignment_groups", []):
        rules = group.get("rules") or {}
        never = set(rules.get("never_drop") or [])
        items = []
        for assignment in group.get("assignments", []):
            existing[_norm(assignment["name"])] = (assignment, str(group.get("name")))
            if not _counted(assignment):
                continue
            state = assignment_state(assignment, now)
            if state in {"excused", "unpublished"}:
                continue
            score = (assignment.get("submission") or {}).get("score")
            if state == "graded":
                kind = "graded"
            elif state in UNKNOWN_STATES:
                kind = "unknown"
            else:
                kind = "remaining"
            items.append(
                {
                    "name": assignment["name"],
                    "id": assignment.get("id"),
                    "points": float(assignment["points_possible"]),
                    "score": float(score) if score is not None else None,
                    "kind": kind,
                    "state": state,
                    "never_drop": assignment.get("id") in never,
                }
            )
        groups.append(
            {
                "name": group.get("name"),
                "weight": float(group.get("group_weight") or 0) if weighted else 1.0,
                "items": items,
                "drop_lowest": int(rules.get("drop_lowest") or 0),
                "drop_highest": int(rules.get("drop_highest") or 0),
                "added": False,
                "added_items": [],
            }
        )

    def future_item(name: str, points: float) -> dict[str, Any]:
        return {
            "name": name,
            "points": points,
            "score": None,
            "kind": "remaining",
            "state": "future_work",
            "never_drop": False,
        }

    seen: set[str] = set()
    for raw in future_work or []:
        name = str(raw.get("name") or "").strip()
        if not name:
            raise CanvasLookupError("every future_work item needs a name")
        key = _norm(name)
        if key in seen:
            raise CanvasLookupError(f"future_work lists {name!r} twice")
        seen.add(key)
        if key in existing:
            assignment, group_name = existing[key]
            raise CanvasLookupError(
                f"{name!r} is already in Canvas ({group_name}, "
                f"{assignment_state(assignment, now)}) and is counted; do not add it again"
            )
        target = raw.get("group")
        if target is not None:
            group = _match_group(groups, str(target))
            if group is None:
                raise CanvasLookupError(f"no assignment group {target!r} for {name!r}")
            points = _number(raw.get("points"), f"{name} points", 0, 10_000)
            group["items"].append(future_item(name, points))
            group["added_items"].append(name)
            continue
        same = _match_group(groups, name)
        if same is not None and same["items"]:
            raise CanvasLookupError(
                f"{same['name']!r} already has {len(same['items'])} assignments in "
                f"Canvas; to add one, pass group: {same['name']!r}"
            )
        if weighted:
            weight = _number(raw.get("weight"), f"{name} weight (percent)", 0, 100)
            if same is not None:
                # The group exists with nothing posted: it is already counted.
                if abs(same["weight"] - weight) > 1e-6:
                    raise CanvasLookupError(
                        f"{same['name']!r} is already in Canvas at {same['weight']:g}%, "
                        f"not {weight:g}%; to change it, use group_weights"
                    )
                continue
            groups.append(
                {
                    "name": name,
                    "weight": weight,
                    "items": [],
                    "drop_lowest": 0,
                    "drop_highest": 0,
                    "added": True,
                    "added_items": [],
                }
            )
        else:
            points = _number(raw.get("points"), f"{name} points", 0, 10_000)
            if same is not None:
                same["items"].append(future_item(name, points))
                same["added_items"].append(name)
            else:
                groups.append(
                    {
                        "name": name,
                        "weight": 1.0,
                        "items": [future_item(name, points)],
                        "drop_lowest": 0,
                        "drop_highest": 0,
                        "added": True,
                        "added_items": [],
                    }
                )

    if group_weights:
        named = set()
        for name, value in group_weights.items():
            group = _match_group(groups, name)
            if group is None:
                raise CanvasLookupError(
                    f"group_weights names no assignment group {name!r}"
                )
            group["weight"] = (
                0.0 if value == 0 else _number(value, f"weight of {name}", 0, 100)
            )
            named.add(id(group))
        missing = [str(g["name"]) for g in groups if g["items"] and id(g) not in named]
        if missing:
            raise CanvasLookupError(
                f"group_weights must also weight {', '.join(missing)}"
            )
    for name, rule in (group_rules or {}).items():
        group = _match_group(groups, name)
        if group is None:
            raise CanvasLookupError(f"group_rules names no assignment group {name!r}")
        for field in ("drop_lowest", "drop_highest"):
            if field in rule:
                count = rule[field]
                if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                    raise CanvasLookupError(
                        f"{field} for {name} must be a whole number >= 0"
                    )
                group[field] = count

    total_weight = sum(g["weight"] for g in groups) if weighted else 0.0
    if weighted and total_weight > 100.5:
        raise CanvasLookupError(
            f"group weights total {total_weight:g}%; check future_work and group_weights "
            "(extra-credit weight above 100% is not modelled)"
        )

    def percent(upcoming: float | None, unknown: float | None) -> float | None:
        if weighted:
            total = value = 0.0
            for g in groups:
                if g["weight"] <= 0:
                    continue
                if not g["items"]:
                    if upcoming is not None:  # weight with nothing posted yet
                        total += g["weight"]
                        value += g["weight"] * upcoming
                    continue
                earned, possible = _group_score(g, upcoming, unknown)
                if possible > 0:
                    total += g["weight"]
                    value += g["weight"] * earned / possible
            return 100 * value / total if total else None
        earned = possible = 0.0
        for g in groups:
            e, p = _group_score(g, upcoming, unknown)
            earned, possible = earned + e, possible + p
        return 100 * earned / possible if possible else None

    current = percent(None, None)
    assumptions = []
    for scores, is_group in ((group_scores, True), (assignment_scores, False)):
        if scores is None:
            continue
        if not isinstance(scores, dict):
            raise CanvasLookupError("Scenario scores must be maps of percentages")
        for label, score in scores.items():
            if (
                isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not 0 <= score <= 100
            ):
                raise CanvasLookupError(
                    "Scenario scores must be percentages from 0 to 100"
                )
            if is_group:
                chosen = _match_group(groups, label)
                if not chosen or not chosen["items"] or chosen.get("fixed"):
                    raise CanvasLookupError(
                        f"Unknown, empty or repeated group {label!r}"
                    )
                chosen["fixed"] = True
                items = chosen["items"]
            else:
                matches = [
                    (g, i)
                    for g in groups
                    for i in g["items"]
                    if str(i.get("id")) == label or _norm(i["name"]) == _norm(label)
                ]
                if (
                    len(matches) != 1
                    or matches[0][0].get("fixed")
                    or matches[0][1].get("fixed")
                ):
                    raise CanvasLookupError(
                        f"Unknown, ambiguous or conflicting assignment {label!r}"
                    )
                items = [matches[0][1]]
            for item in items:
                item.update(
                    kind="graded", score=item["points"] * score / 100, fixed=True
                )
            assumptions.append(
                {"group" if is_group else "assignment": label, "percent": score}
            )

    unknown_work = [
        {
            "name": i["name"],
            "group": g["name"],
            "points": i["points"],
            "state": i["state"],
        }
        for g in groups
        for i in g["items"]
        if i["kind"] == "unknown"
    ]
    has_unknown = bool(unknown_work)
    floor = percent(0.0, 0.0)
    ceiling = percent(1.0, 1.0)

    def solve(cutoff: float) -> Any:
        if floor is None or ceiling is None:
            return None
        # Drops can make perfect work score below zero work (a bonus score is
        # dropped instead of a small one), so the range is not floor..ceiling.
        if min(floor, ceiling) >= cutoff:
            return "secured"
        if max(floor, ceiling) < cutoff:
            return "out of reach"
        low, high = 0.0, 1.0
        for _ in range(50):  # monotonic in the fraction; drops make it piecewise
            middle = (low + high) / 2
            value = percent(middle, middle if has_unknown else 0.0)
            if value is not None and value >= cutoff:
                high = middle
            else:
                low = middle
        return round(100 * high, 1)

    needed = {letter: solve(cutoff) for letter, cutoff in cutoffs.items()}
    notes = []
    drops = [
        f"{g['name']}: drop lowest {g['drop_lowest']}"
        + (f", highest {g['drop_highest']}" if g["drop_highest"] else "")
        for g in groups
        if g["drop_lowest"] or g["drop_highest"]
    ]
    if drops:
        notes.append("Drop rules applied: " + "; ".join(drops) + ".")
    unpublished = [
        g
        for g in groups
        if weighted and not g["items"] and g["weight"] > 0 and not g["added"]
    ]
    if unpublished:
        listed = ", ".join(f"{g['name']} ({g['weight']:g}%)" for g in unpublished)
        notes.append(
            f"No assignments are published yet in {listed}; the projection counts "
            "that weight as remaining work at the same average."
        )
    added = [str(g["name"]) for g in groups if g["added"]]
    added += [name for g in groups for name in g["added_items"]]
    if added:
        notes.append(f"Includes future work you supplied: {', '.join(added)}.")
    if has_unknown:
        share = sum(i["points"] for i in unknown_work)
        notes.append(
            f"{len(unknown_work)} assignments ({share:g} points) are done or past due "
            "but their scores are not visible (hidden, ungraded or missing). They are "
            "not remaining work: needed_average_on_remaining_percent is null, and "
            "needed_average_on_unscored_percent covers them with the remaining work."
        )
    requires_future_work = False
    if weighted and total_weight < 99.5 and not group_weights:
        notes.append(
            f"Canvas group weights total {total_weight:g}%; check the syllabus for the rest."
        )
        requires_future_work = True
    if not weighted:
        empty = [str(g["name"]) for g in groups if not g["items"]]
        if empty:
            notes.append(
                "Groups with no points yet cannot be sized in an unweighted course "
                f"and are left out: {', '.join(empty)}. Check the syllabus."
            )
        total = sum(i["points"] for g in groups for i in g["items"])
        left = sum(
            i["points"] for g in groups for i in g["items"] if i["kind"] == "remaining"
        )
        low = bool(total) and left / total < 0.15
        if low and not added:
            notes.append(
                f"Only {left:g} of {total:g} points remain in Canvas. If the syllabus "
                "has an exam Canvas does not list yet, pass it as future_work "
                '({"name": "Final", "points": N}) for a realistic projection.'
            )
        requires_future_work = not added and (bool(empty) or low)
    remaining_any = any(i["kind"] == "remaining" for g in groups for i in g["items"])
    if not remaining_any and not unpublished and not added:
        notes.append("No ungraded counted work remains in Canvas.")

    def rounded(value: float | None) -> float | None:
        return None if value is None else round(value, 2)

    def kind_total(g: dict[str, Any], kind: str, field: str) -> float:
        return sum(i[field] for i in g["items"] if i["kind"] == kind)

    return {
        "course": course.get("course_code"),
        # Present letters as definitive only when projection_complete is true.
        "projection_complete": not (
            requires_future_work or has_unknown or assignment_coverage(course)["error"]
        ),
        "assignment_coverage": assignment_coverage(course),
        "requires_future_work": requires_future_work,
        "has_unknown_scores": has_unknown,
        "weighted_groups": weighted,
        "current_percent": rounded(current),
        "score_assumptions": assumptions,
        "variables": [
            i["name"] for g in groups for i in g["items"] if i["kind"] != "graded"
        ]
        + [g["name"] for g in groups if weighted and g["weight"] and not g["items"]],
        "if_zero_on_remaining": rounded(floor),
        "if_perfect_on_remaining": rounded(ceiling),
        "bounds": {
            "minimum_percent": rounded(floor),
            "maximum_percent": rounded(ceiling),
            "scores_varied": ["remaining", "unknown"] if has_unknown else ["remaining"],
            "covers_only_modelled_work": True,
        },
        "needed_average_on_remaining_percent": None if has_unknown else needed,
        "needed_average_on_unscored_percent": needed if has_unknown else None,
        "unknown_work": unknown_work,
        "estimated_unpublished_weight": sum(g["weight"] for g in unpublished),
        "canvas_current_score": (course.get("score") or {}).get("current_score"),
        "groups": [
            {
                "name": g["name"],
                "weight": g["weight"],
                "earned": kind_total(g, "graded", "score"),
                "possible": kind_total(g, "graded", "points"),
                "remaining": kind_total(g, "remaining", "points"),
                "unknown": kind_total(g, "unknown", "points"),
                "drop_lowest": g["drop_lowest"],
                "drop_highest": g["drop_highest"],
                "unpublished": weighted and not g["items"] and g["weight"] > 0,
                "added": g["added"] or bool(g["added_items"]),
            }
            for g in groups
        ],
        "notes": notes,
    }


def recent_announcements(
    snapshot: dict[str, Any],
    now: dt.datetime,
    days: int,
    course: str | None = None,
    include_other: bool = False,
) -> list[dict[str, Any]]:
    start = now - dt.timedelta(days=days)
    rows = []
    for c in _courses(snapshot, course, include_other):
        for item in c.get("announcements", []):
            posted = parse_time(item.get("posted_at"))
            if posted is None or posted < start:
                continue
            rows.append(
                {
                    "course": c.get("course_code"),
                    "title": item.get("title"),
                    "posted_at": item.get("posted_at"),
                    "author": item.get("author"),
                    "text": html_to_text(item.get("message")),
                    "images": html_images(item.get("message"), c),
                    "url": item.get("html_url"),
                }
            )
    return sorted(rows, key=lambda r: r["posted_at"], reverse=True)


def course_modules(
    course: dict[str, Any], module: str | None = None, detail: str = "full"
) -> list[dict[str, Any]]:
    """Modules in order. module filters by name (or a week number such as
    '14'); detail="summary" lists modules with item counts but no items."""
    if detail not in {"full", "summary"}:
        raise CanvasLookupError('detail must be "full" or "summary"')
    modules = sorted(course.get("modules", []), key=lambda m: m.get("position") or 0)
    if module:
        wanted = _norm(module)
        number = module.strip().isdigit() and int(module.strip())
        modules = [
            m
            for m in modules
            if wanted in _norm(m.get("name") or "")
            or (
                number
                and number in [int(n) for n in re.findall(r"\d+", m.get("name") or "")]
            )
        ]
        if not modules:
            raise CanvasLookupError(
                f"no module matches {module!r} in {course.get('course_code')}"
            )
    if detail == "summary":
        return [
            {"module": m.get("name"), "items": len(m.get("items", []))} for m in modules
        ]
    return [
        {
            "module": m.get("name"),
            "items": [
                {
                    key: item.get(key)
                    for key in ("title", "type", "page_url", "content_id", "html_url")
                    if item.get(key) is not None
                }
                for item in m.get("items", [])
            ],
        }
        for m in modules
    ]


# Course files labelled from their names and folders, so a study session
# can ask for lectures or old exams and leave out their solutions. A file can
# carry several labels: "Midterm 2 F25 solutions.pdf" is exam, practice and
# solution.
FILE_TYPES = (
    "lecture",
    "exam",
    "practice",
    "homework",
    "solution",
    "notes",
    "reference",
    "syllabus",
    "image",
    "video",
    "other",
)
# Search hits that are not files are labelled by their kind.
KIND_TYPES = ("page", "assignment", "announcement", "discussion", "module item")
_TOPIC_LABELS = (
    ("lecture", re.compile(r"\b(?:lectures?|lec|slides?|outline[a-z]*|l(?= \d))\b")),
    (
        "homework",
        re.compile(r"\b(?:hw|homeworks?|problem sets?|psets?|ps(?= \d)|worksheets?)\b"),
    ),
    ("exam", re.compile(r"\b(?:exams?|midterms?|finals?|quiz(?:zes)?|tests?)\b")),
    ("notes", re.compile(r"\b(?:notes|handouts?|discussions?)\b")),
    (
        "reference",
        re.compile(
            r"\b(?:distributions|integrals|constants|(?:formula|equation|cheat|"
            r"reference|crib|data) sheets?|tables? of \w+|cover sheet)\b"
        ),
    ),
    ("syllabus", re.compile(r"\bsyllabus\b")),
)
_SOLUTION = re.compile(r"\b(?:sol|sols|solns?|solutions?|keys?|answers?)\b")
# Past or practice papers: "practice", "old", or a term such as F22 or Spring 2026.
_PRACTICE = re.compile(
    r"\b(?:practice|old|sample|past|review)\b"
    r"|\b(?:[fs]|fa|sp|su|wi) \d{2}\b|\b\d{2} (?:[fs]|fa|sp|su|wi)\b"
    r"|\b(?:spring|fall|summer|winter) \d{4}\b"
    r"|\b\d{4} (?:spring|fall|summer|winter)\b"
)


def _words(text: str) -> str:
    """Lowercase words, split at digits and camel case: "22F_Midterm1" -> "22 f midterm 1"."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)  # "ReferenceSheet"
    text = re.sub(r"\.(?:pdf|docx?|pptx?|txt|html?)$", "", text.lower())
    text = re.sub(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", " ", text)
    return " ".join(re.findall(r"[a-z]+|\d+", text))


def file_types(
    entry: dict[str, Any], course: dict[str, Any] | None = None
) -> list[str]:
    name = _words(entry.get("display_name") or "")
    folder = _words(entry.get("folder") or "")
    labels = {label for label, pattern in _TOPIC_LABELS if pattern.search(name)}
    if not labels:
        labels = {label for label, pattern in _TOPIC_LABELS if pattern.search(folder)}
    if labels & {"lecture", "reference"}:
        # "Lecture 14 (Midterm Topics)", "Midterm 1 formula sheet"
        labels.discard("exam")
    if _SOLUTION.search(name) or _SOLUTION.search(folder):
        labels.add("solution")
    course = course or {}
    term_year = YEAR.search(course.get("start_at") or course.get("term") or "")
    course_year = int(term_year[1]) if term_year else None
    paper_year = _title_year(name)
    older_exam = (
        "exam" in labels and paper_year and course_year and paper_year < course_year
    )
    dated_exam = "exam" in labels and re.search(
        r"\b(?:[fs]|fa|sp|su|wi) 20\d{2}\b|\b20\d{2} (?:[fs]|fa|sp|su|wi)\b", name
    )
    if labels & {"exam", "homework"} and (
        older_exam or dated_exam or _PRACTICE.search(name) or _PRACTICE.search(folder)
    ):
        labels.add("practice")
    content_type = entry.get("content_type") or ""
    if content_type.startswith("image/"):
        labels.add("image")
    elif content_type.startswith(("video/", "audio/")):
        labels.add("video")
    return [t for t in FILE_TYPES if t in labels] or ["other"]


def check_types(*groups: list[str] | None) -> None:
    known = set(FILE_TYPES) | set(KIND_TYPES)
    unknown = sorted({t for group in groups for t in group or ()} - known)
    if unknown:
        raise CanvasLookupError(
            f"unknown resource types {unknown}; known: {', '.join(FILE_TYPES + KIND_TYPES)}"
        )


def _wanted(
    types: list[str],
    resource_types: list[str] | None,
    exclude_types: list[str] | None,
) -> bool:
    if resource_types and not set(types) & set(resource_types):
        return False
    return not (exclude_types and set(types) & set(exclude_types))


def course_files(
    course: dict[str, Any],
    query: str | None = None,
    resource_types: list[str] | None = None,
    exclude_types: list[str] | None = None,
) -> list[dict[str, Any]]:
    check_types(resource_types, exclude_types)
    wanted = (query or "").lower()
    out = []
    for f in course.get("files", []):
        types = file_types(f, course)
        if not (
            wanted in (f.get("display_name") or "").lower()
            or wanted in (f.get("folder") or "").lower()
        ) or not _wanted(types, resource_types, exclude_types):
            continue
        out.append(
            {
                "id": f["id"],
                "name": f.get("display_name"),
                "folder": f.get("folder"),
                "types": types,
                "content_type": f.get("content_type"),
                "size": f.get("size"),
                "updated_at": f.get("updated_at"),
                "cached_updated_at": f.get("cached_updated_at", f.get("updated_at"))
                if f.get("local_path")
                else None,
                "cache_stale": bool(f.get("cache_stale")),
                "cached": bool(f.get("local_path")),
            }
        )
    return out


def _pair_key(name: str) -> str:
    """A file name without solution words or leading zeros, so a paper and
    its key meet: "PS01_Key.pdf" and "PS01.pdf" -> "ps 1", and terms
    written out meet their short form: "Spring 2026" -> "s 26"."""
    text = re.sub(
        r"\b(spring|summer|fall) \d{2}(\d{2})\b",
        lambda m: f"{m.group(1)[0]} {m.group(2)}",
        _words(name),
    )
    words = _SOLUTION.sub(" ", text).split()
    return " ".join(w.lstrip("0") or "0" if w.isdigit() else w for w in words)


def lecture_number(name: str) -> float:
    """The lecture number: "CHEM562_F2026_L12.pdf" -> 12, not 562."""
    words = _words(name)
    found = re.search(r"\b(?:lectures?|lec|l) (\d+)\b", words)
    if not found or (
        found[1].startswith("0")
        and re.search(
            r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d+", words
        )
    ):
        return math.inf
    return int(found[1])


def lecture_key(name: str) -> str:
    return " ".join(
        re.sub(
            r"\b(?:unannotated|annotated|blank|unmarked|marked up|completed)\b",
            "",
            _words(name),
        ).split()
    )


MAX_TOPICS = 15


def transcript_topics(transcript: dict[str, Any] | None) -> list[str]:
    """The model's 'Topics:' lines across a file's transcribed pages, in page
    order without repeats. Formulas the model put there are dropped: a topic
    is words, not mathematics."""
    topics: dict[str, str] = {}
    for _, text in sorted((transcript or {}).get("pages", {}).items()):
        for line in text.splitlines():
            if not line.strip().lower().startswith("topics:"):
                continue
            body = line.split(":", 1)[1]
            # Commas inside $...$ belong to a formula, not the list.
            body = re.sub(r"\$[^$]*\$", "", body)
            for topic in body.split(","):
                topic = topic.strip().strip(".;").strip()
                words = re.findall(r"[A-Za-z]{3,}", topic)
                if (
                    not words
                    or len(topic) > 80
                    or any(c in topic for c in "\\$^_{}=<>[]")
                ):
                    continue
                topics.setdefault(topic.lower(), topic)
    return list(topics.values())[:MAX_TOPICS]


def _natural(text: str) -> str:
    return re.sub(r"\d+", lambda m: m.group().zfill(6), text)


def file_coverage(course: dict[str, Any]) -> dict[str, Any]:
    files = course.get("files", [])
    unavailable = course.get("inaccessible_files")
    errors = course.get("errors") or {}
    missing_count = len(unavailable) if unavailable is not None else None
    return {
        "discovered_files": len(files),
        "cached_files": sum(bool(f.get("local_path")) for f in files),
        "stale_files": sum(bool(f.get("cache_stale")) for f in files),
        "inaccessible_file_links": missing_count,
        "file_discovery_complete": False
        if missing_count
        or set(errors)
        & {"files", "linked files", "linked pages", "module items", "pages"}
        else None,
    }


def course_overview(
    snapshot: dict[str, Any],
    course: dict[str, Any],
    now: dt.datetime,
    file_text: FileText | None = None,
    transcripts: Transcripts | None = None,
    captions: Captions | None = None,
    detail: str = "full",
) -> dict[str, Any]:
    """Everything a study session starts from, in one call: lectures in
    order, exams and homework paired with their solutions, the syllabus,
    upcoming exams, and how much of the course is cached and searchable."""
    if detail not in {"full", "compact"}:
        raise CanvasLookupError("detail must be full or compact")
    seen: dict[str, dict[str, Any]] = {}
    for f in course.get("files", []):
        # The same file uploaded to two folders is listed once.
        key = f"{f.get('display_name')}|{f.get('size')}"
        if key in seen:
            seen[key].setdefault("copies", []).append(f["id"])
        else:
            seen[key] = {"entry": f, "types": file_types(f, course)}
    lectures, notes, syllabus, reference = [], [], [], []
    other = media = 0
    papers: dict[str, dict[str, dict[str, Any]]] = {"exam": {}, "homework": {}}
    cached = extracted = pages = transcribed = 0
    for item in seen.values():
        f, types = item["entry"], item["types"]
        text = (
            file_text(f)
            if detail == "full" and file_text and f.get("local_path")
            else None
        )
        cached += bool(f.get("local_path"))
        extracted += any(page.strip() for page in text or [])
        pages += len(text or [])
        transcript: dict[str, Any] = (
            transcripts(f) if detail == "full" and transcripts else None
        ) or {}
        transcribed += len(transcript.get("pages", {}))
        brief: dict[str, Any] = {"file_id": f["id"], "name": f.get("display_name")}
        if text is not None:
            brief["pages"] = len(text)
        if item.get("copies"):
            brief["copies"] = item["copies"]
        kind = next((t for t in ("exam", "homework") if t in types), None)
        if {"image", "video"} & set(types):
            media += 1
        elif kind:
            # Old papers stay apart from this term's exam of the same name.
            practice = "practice" in types
            group = papers[kind].setdefault(
                f"{practice}|{_pair_key(f.get('display_name') or '')}",
                {"practice": practice, "folder": f.get("folder")},
            )
            if "solution" in types:
                group.setdefault("solutions", []).append(brief)
            else:
                group.setdefault("papers", []).append(brief)
        elif "lecture" in types and "solution" not in types:
            name = f.get("display_name") or ""
            number = lecture_number(name)
            sections = exam_sections(f.get("folder") or "") or (
                exam_sections(name) if number == math.inf else []
            )
            lecture = {
                **brief,
                "folder": f.get("folder"),
                "lecture_number": None if number == math.inf else number,
                "applicable_sections": sections,
                "student_section_match": exam_applies_to_student(course, sections),
            }
            if transcript.get("pages"):
                lecture["transcribed_pages"] = len(transcript["pages"])
                lecture["topics"] = transcript_topics(transcript)
            lectures.append(lecture)
        elif "syllabus" in types:
            syllabus.append(brief)
        elif "reference" in types:
            reference.append({**brief, "folder": f.get("folder")})
        elif "notes" in types:
            notes.append({**brief, "folder": f.get("folder")})
        else:
            other += 1
    lectures.sort(
        key=lambda b: (lecture_number(b["name"] or ""), _natural(b["name"] or ""))
    )
    schedule = exam_schedule(snapshot, now, str(course["id"]), False, file_text)
    videos = course_videos(course, captions)
    groups: dict[str, list[dict[str, Any]]] = {}
    for lecture in lectures:
        groups.setdefault(lecture_key(lecture["name"] or ""), []).append(lecture)
    up_next = [
        exam for exam in schedule["exams"] if exam["applies_to_student"] is not False
    ]
    if detail == "compact":
        return {
            "course": course.get("course_code"),
            "name": course.get("name"),
            "syllabus_files": syllabus,
            "upcoming_exams": [
                {
                    **{
                        k: exam.get(k)
                        for k in (
                            "title",
                            "date",
                            "start_at",
                            "end_at",
                            "applies_to_student",
                            "applicable_sections",
                            "confidence",
                        )
                    },
                    "location": exam.get("location"),
                    "source": exam.get("primary_source") or exam["sources"][0],
                }
                for exam in up_next[:5]
            ],
            "lecture_count": len(groups),
            "lecture_file_count": len(lectures),
            "recent_lectures": [
                {
                    "name": variants[0]["name"],
                    "files": [
                        {k: item[k] for k in ("name", "file_id")} for item in variants
                    ],
                }
                for variants in [
                    v for v in groups.values() if v[0].get("lecture_number") is not None
                ][-5:]
            ],
            "coverage": {
                **file_coverage(course),
                "videos": len(videos),
                "videos_with_transcripts": sum(bool(v["transcript"]) for v in videos),
            },
            "hint": "Use detail=full for the complete inventory or search_course_materials for a topic.",
        }
    return {
        "course": course.get("course_code"),
        "name": course.get("name"),
        "syllabus": {
            "canvas_syllabus": bool(html_to_text(course.get("syllabus_html")).strip()),
            "files": syllabus,
        },
        "upcoming_exams": up_next,
        "lectures": lectures,
        "exams": _paired(papers["exam"]),
        "homework": _paired(papers["homework"]),
        "notes": notes,
        "reference": reference,
        "media_files": media,
        "other_files": other,
        "videos": videos,
        "coverage": {
            **file_coverage(course),
            "files": len(seen),
            "cached": cached,
            "logical_lectures": len(groups),
            "text_extracted": extracted,
            "extracted_pages": pages,
            "transcribed_pages": transcribed,
            "pages": len(course.get("pages", [])),
            "videos": len(videos),
            "videos_with_transcripts": sum(bool(v["transcript"]) for v in videos),
        },
        "hint": (
            "Read files with read_course_file and lecture recordings with "
            "read_video_transcript; filter search_course_materials "
            "with resource_types and exclude_types (e.g. exclude 'solution'). "
            "Lecture topics come from machine transcriptions of handwritten "
            "pages: a guide to where things are, not an exact record."
        ),
    }


def _paired(groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"title": key.split("|", 1)[1], **group}
        for key, group in sorted(
            groups.items(), key=lambda kv: (kv[1]["practice"], _natural(kv[0]))
        )
    ]


def find_file(
    snapshot: dict[str, Any], file_id: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    for c in snapshot.get("courses", []):
        for f in c.get("files", []):
            if f["id"] == file_id:
                return c, f
    raise CanvasLookupError(f"no cached file with id {file_id}")


def find_page(course: dict[str, Any], page: str) -> dict[str, Any]:
    wanted = page.strip().lower()
    front = course.get("front_page")
    for item in course.get("pages", []) + ([front] if front else []):
        if wanted in {item.get("url", "").lower(), (item.get("title") or "").lower()}:
            return item
    titles = [p.get("title") for p in course.get("pages", [])]
    raise CanvasLookupError(
        f"no page {page!r} in {course.get('course_code')}; pages: {titles}"
    )


def video_summary(
    video: dict[str, Any], captions: Captions | None = None
) -> dict[str, Any]:
    """One video for a listing: what it is, where it was found, and whether
    its words are readable with read_video_transcript."""
    out: dict[str, Any] = {
        "video_id": video["video_id"],
        "title": video_title(video),
        "provider": video["provider"],
    }
    if video.get("duration"):
        out["duration"] = clock(video["duration"])
    if video.get("created_at"):
        out["recorded_at"] = _central(video["created_at"])
    out["found_in"] = video.get("found_in", [])
    record = captions(video) if captions else None
    if record:
        out["transcript"] = {
            "source": (record.get("caption") or {}).get("label"),
            "cues": len(record["cues"]),
        }
    elif video["provider"] == "lti":
        out["transcript"] = None
        out["note"] = video.get("captions_error") or (
            "embedded through an LTI tool; Canvas does not reveal to students "
            "which video it shows, so its captions cannot be fetched"
        )
    else:
        out["transcript"] = None
        out["note"] = video.get("captions_error") or "captions not fetched yet"
    out["url"] = video.get("url")
    return out


def course_videos(
    course: dict[str, Any], captions: Captions | None = None
) -> list[dict[str, Any]]:
    """Videos in recording order where known, then in order of discovery."""
    listed = [video_summary(v, captions) for v in course.get("videos", [])]
    return sorted(
        listed, key=lambda v: (v.get("recorded_at") is None, v.get("recorded_at") or "")
    )


def find_video(course: dict[str, Any], query: str) -> dict[str, Any]:
    wanted = query.strip().lower()
    videos = course.get("videos", [])
    for video in videos:
        if wanted in {
            video["video_id"].lower(),
            (video.get("entry_id") or ""),
            *video.get("embed_ids", []),
        }:
            return video
    matches = [v for v in videos if wanted in video_title(v).lower()]
    if len(matches) == 1:
        return matches[0]
    names = [f"{v['video_id']}: {video_title(v)}" for v in (matches or videos)][:40]
    raise CanvasLookupError(
        f"{'several videos match' if matches else 'no video'} {query!r} in "
        f"{course.get('course_code')}; videos: {names}"
    )


MAX_TRANSCRIPT_CHARS = 60_000


def video_transcript(
    course: dict[str, Any],
    video: dict[str, Any],
    captions: Captions,
    start: Any = None,
    end: Any = None,
) -> dict[str, Any]:
    """Timestamped caption lines for a time range of one video."""
    record = captions(video)
    if not record:
        summary = video_summary(video, captions)
        raise CanvasLookupError(
            f"no transcript for {summary['title']!r}: {summary.get('note')}"
        )
    low = parse_clock(start) if start not in (None, "") else 0.0
    high = parse_clock(end) if end not in (None, "") else math.inf
    lines: list[str] = []
    size = 0
    resume = None
    cues = record["cues"]
    for begin, _, text in cues:
        seconds = begin / 1000
        if seconds < low:
            continue
        if seconds > high:
            break
        line = f"[{clock(seconds)}] {text}"
        if size + len(line) > MAX_TRANSCRIPT_CHARS:
            resume = clock(seconds)
            break
        lines.append(line)
        size += len(line) + 1
    out = {
        "course": course.get("course_code"),
        "video_id": video["video_id"],
        "title": video_title(video),
        "duration": clock(video["duration"]) if video.get("duration") else None,
        "source": (record.get("caption") or {}).get("label"),
        "captioned": f"{clock(cues[0][0] / 1000)}-{clock(cues[-1][1] / 1000)}",
        "note": CAPTION_NOTE,
        "text": "\n".join(lines),
        "url": video.get("url"),
    }
    if resume:
        out["continue_from"] = resume
    return out


def page_url(snapshot: dict[str, Any], course: dict[str, Any], slug: str) -> str:
    base = snapshot.get("base_url") or DEFAULT_BASE_URL
    return f"{base}/courses/{course['id']}/pages/{slug}"


def file_url(snapshot: dict[str, Any], course: dict[str, Any], file_id: int) -> str:
    base = snapshot.get("base_url") or DEFAULT_BASE_URL
    return f"{base}/courses/{course['id']}/files/{file_id}"


def syllabus_detail(snapshot: dict[str, Any], course: dict[str, Any]) -> dict[str, Any]:
    """Syllabus text plus its links; linked Canvas files carry cache status."""
    files = {f["id"]: f for f in course.get("files", [])}
    links = []
    for link in html_links(course.get("syllabus_html")):
        entry = files.get(link["file_id"]) if link["file_id"] else None
        links.append(
            {
                **link,
                "file_name": entry.get("display_name") if entry else None,
                "cached": bool(entry and entry.get("local_path")),
            }
        )
    linked = {link["file_id"] for link in links if link["file_id"]}
    # A syllabus is often only a PDF in Files; offer those by name too.
    named = [
        {
            "file_id": f["id"],
            "file_name": f.get("display_name"),
            "cached": bool(f.get("local_path")),
        }
        for f in course.get("files", [])
        if "syllab" in (f.get("display_name") or "").lower() and f["id"] not in linked
    ]
    return {
        "course": course.get("course_code"),
        "text": html_to_text(course.get("syllabus_html")),
        "links": links,
        "images": html_images(course.get("syllabus_html"), course),
        "syllabus_files": named,
        "hint": "Read a linked or named syllabus file with read_course_file(file_id).",
    }


def recent_changes(
    snapshot: dict[str, Any],
    now: dt.datetime,
    days: int,
    course: str | None = None,
    include_other: bool = False,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Everything in the cache created, edited, posted or graded recently:
    in the last `days`, or after `since` (an ISO timestamp) for polling."""
    start = now - dt.timedelta(days=days)
    if since:
        moment = parse_time(since)
        if moment is None:
            raise CanvasLookupError("since must be an ISO 8601 timestamp")
        start = moment
    rows: list[dict[str, Any]] = []

    def add(c: dict[str, Any], kind: str, at: str | None, **fields: Any) -> None:
        moment = parse_time(at)
        if moment is not None and start < moment <= now + dt.timedelta(days=1):
            # Stable per event: the same change has the same id on every poll.
            identity = next(
                (
                    fields[k]
                    for k in (
                        "file_id",
                        "assignment_id",
                        "topic_id",
                        "announcement_id",
                        "page",
                        "url",
                    )
                    if fields.get(k) is not None
                ),
                fields.get("title"),
            )
            event = (
                f"{c['id']}|{kind}|{identity}|{moment.astimezone(dt.UTC).isoformat()}"
            )
            rows.append(
                {
                    "id": hashlib.sha1(event.encode()).hexdigest()[:12],
                    "course": c.get("course_code"),
                    "kind": kind,
                    "at": at,
                    **fields,
                }
            )

    for c in _courses(snapshot, course, include_other):
        for change in c.get("deadline_changes", []):
            add(c, "deadline changed", **change)
        for p in c.get("pages", []):
            add(
                c,
                "page updated",
                p.get("updated_at"),
                title=p.get("title"),
                page=p.get("url"),
                url=page_url(snapshot, c, p.get("url", "")),
            )
        for f in c.get("files", []):
            add(
                c,
                "file updated",
                f.get("updated_at"),
                title=f.get("display_name"),
                file_id=f["id"],
                url=file_url(snapshot, c, f["id"]),
            )
        for group, a in _assignments(c):
            kind = (
                "assignment updated"
                if a.get("created_at") != a.get("updated_at")
                else "assignment posted"
            )
            add(
                c,
                kind,
                a.get("updated_at"),
                title=a["name"],
                assignment_id=a.get("id"),
                due_at=a.get("due_at"),
                url=a.get("html_url"),
            )
            submission = a.get("submission") or {}
            add(
                c,
                "graded",
                submission.get("graded_at"),
                title=a["name"],
                assignment_id=a.get("id"),
                score=submission.get("score"),
                points_possible=a.get("points_possible"),
                url=a.get("html_url"),
            )
        for item in c.get("announcements", []):
            add(
                c,
                "announcement",
                item.get("posted_at"),
                title=item.get("title"),
                announcement_id=item.get("id"),
                url=item.get("html_url"),
            )
        for topic in c.get("discussions", []):
            add(
                c,
                "discussion reply",
                topic.get("last_reply_at"),
                title=topic.get("title"),
                topic_id=topic.get("id"),
                url=topic.get("html_url"),
            )
    return sorted(rows, key=lambda r: parse_time(r["at"]) or now, reverse=True)


def documents(
    snapshot: dict[str, Any],
    course: dict[str, Any],
    file_text: FileText | None,
    transcripts: Transcripts | None = None,
    captions: Captions | None = None,
) -> list[tuple[str, str, str, dict[str, Any]]]:
    """(kind, title, text, reference) for everything searchable in one course."""
    docs: list[tuple[str, str, str, dict[str, Any]]] = [
        ("syllabus", "Syllabus", html_to_text(course.get("syllabus_html")), {})
    ]
    docs += [
        (
            "page",
            p.get("title") or p.get("url", ""),
            html_to_text(p.get("body")),
            {"page": p.get("url"), "url": page_url(snapshot, course, p.get("url", ""))},
        )
        for p in course.get("pages", [])
    ]
    docs += [
        (
            "assignment",
            a["name"],
            html_to_text(a.get("description")),
            {"assignment_id": a.get("id"), "url": a.get("html_url")},
        )
        for _, a in _assignments(course)
    ]
    docs += [
        (
            "announcement",
            a.get("title") or "",
            html_to_text(a.get("message")),
            {"url": a.get("html_url")},
        )
        for a in course.get("announcements", [])
    ]
    front = course.get("front_page")
    if front:
        docs.append(
            (
                "front page",
                front.get("title") or "Front page",
                html_to_text(front.get("body")),
                {},
            )
        )
    for topic in course.get("discussions", []):
        thread = "\n".join(
            [html_to_text(topic.get("message"))]
            + [html_to_text(e.get("message")) for e in topic.get("entries", [])]
        )
        docs.append(
            (
                "discussion",
                topic.get("title") or "",
                thread,
                {"topic_id": topic.get("id"), "url": topic.get("html_url")},
            )
        )
    docs += [
        (
            "module item",
            f"{m.get('name')}: {i.get('title')}",
            "",
            {
                k: i[k]
                for k in ("type", "content_id", "page_url", "html_url")
                if i.get(k)
            },
        )
        for m in course.get("modules", [])
        for i in m.get("items", [])
    ]
    for f in course.get("files", []):
        reference = {"file_id": f["id"], "url": file_url(snapshot, course, f["id"])}
        name = f.get("display_name") or ""
        docs.append(("file", name, f.get("folder") or "", reference))
        # Extracted document text, one entry per page so hits cite a page.
        for number, text in enumerate((file_text(f) if file_text else None) or [], 1):
            docs.append(
                (
                    "file text",
                    f"{name} p.{number}",
                    text,
                    {**reference, "page_number": number},
                )
            )
        transcript = (transcripts(f) if transcripts else None) or {}
        for number, text in sorted(transcript.get("pages", {}).items()):
            docs.append(
                (
                    "transcription",
                    f"{name} p.{number}",
                    text,
                    {
                        **reference,
                        "page_number": number,
                        "transcribed_by": transcript.get("model"),
                    },
                )
            )
    for video in course.get("videos", []):
        title = video_title(video)
        reference = {"video_id": video["video_id"], "url": video.get("url")}
        places = " ".join(p.get("title") or "" for p in video.get("found_in", []))
        docs.append(("video", title, f"{video.get('label') or ''} {places}", reference))
        record = (captions(video) if captions else None) or {}
        for start, end, text in caption_segments(record):
            docs.append(
                (
                    "video",
                    f"{title} @ {clock(start)}",
                    text,
                    {**reference, "start": clock(start), "end": clock(end)},
                )
            )
    return docs


# (query, course ids, limit) -> [(similarity, chunk info)], best first.
SemanticSearch = Callable[[str, set[int], int], list[tuple[float, dict[str, Any]]]]
RRF_K = 60


def _hit_key(hit: dict[str, Any]) -> tuple[Any, ...]:
    # No file_id: one PDF cached twice (Files tab and a module link) has the
    # same name and pages, so its hits merge and the copy goes to also_in.
    if hit.get("video_id"):
        return (hit["course"], hit["kind"], hit["video_id"], hit.get("start"))
    return (hit["course"], hit["kind"], hit["title"], hit.get("page_number"))


# Explicit, inspectable vocabulary bridges. Never lower the embedding threshold.
_CONCEPTS = {
    "central limit theorem": (
        r"\b(?:averages?|sums?|means?)\b",
        r"\b(?:independent|samples?|observations?)\b",
        r"\b(?:normal(?:ly)?|gaussian|bell[ -]shaped)\b",
    ),
    "law of large numbers": (
        r"\b(?:mean|average)\b",
        r"\bconverg\w*",
        r"\b(?:expectation|expected|population)\b",
    ),
    "bayes theorem": (
        r"\bprior\b",
        r"\b(?:update|posterior)\b",
        r"\b(?:data|evidence|probability)\b",
    ),
}


# Mathematical objects that share vocabulary with other objects. A query that
# names one only matches text showing that object, so "sample variance" does
# not match a question about Var(X) of one variable.
_SUM_DENSITY = re.compile(
    r"\b(?:density|distribution|mass function|pdf|pmf)\b[^.?!]{0,65}"
    r"(?:\bsum of\b|\b[A-Z]\s*\+\s*[A-Z]\b)",
    re.IGNORECASE,
)
_MATH_OBJECTS: dict[str, tuple[re.Pattern[str], Any]] = {
    "sample mean": (
        re.compile(r"\bsample (?:mean|average)s?\b|\bx[ -]?bar\b", re.IGNORECASE),
        re.compile(
            r"\bsample (?:mean|average)s?\b|\b[xy][ -]?bar\b|[XY]\u0304"
            r"|\\(?:bar|overline)\s*\{?\s*[XY]"
            r"|\\frac\s*\{\s*1\s*\}\s*\{\s*n\s*\}\s*\\sum|\(1/n\)\s*(?:\\sum|∑|Σ)",
            re.IGNORECASE,
        ),
    ),
    "sample variance": (
        re.compile(r"\bsample variances?\b", re.IGNORECASE),
        re.compile(
            r"\bsample variances?\b|\bS\s*(?:\^\s*\{?\s*2|²)|\bS_n\s*\^\s*\{?2"
            r"|\\frac\s*\{\s*1\s*\}\s*\{\s*n\s*-\s*1\s*\}|\b1\s*/\s*\(\s*n\s*-\s*1\s*\)",
        ),
    ),
    "moment generating function": (
        re.compile(r"\bmoment[- ]generating\b|\bm\.?g\.?f\.?s?\b", re.IGNORECASE),
        re.compile(
            r"\bmoment[- ]generating\b|\bm\.?g\.?f\b|\bM_\{?[XYZ]"
            r"|\bE\s*[\[(]\s*e\s*\^\s*\{?\s*t",
            re.IGNORECASE,
        ),
    ),
    "covariance": (
        re.compile(r"\bcovariances?\b", re.IGNORECASE),
        re.compile(r"\bcovariances?\b|\bcov\s*[\[(]", re.IGNORECASE),
    ),
    "correlation": (
        re.compile(r"\bcorrelat\w*", re.IGNORECASE),
        re.compile(r"\bcorrelat\w*|\bcorr\s*[\[(]|\\rho\b|ρ\s*[\[(]", re.IGNORECASE),
    ),
    "exchangeability": (
        re.compile(r"\bexchangeab\w*", re.IGNORECASE),
        re.compile(r"\bexchangeab\w*", re.IGNORECASE),
    ),
    "indicator method": (
        re.compile(r"\bindicators?\b", re.IGNORECASE),
        re.compile(
            r"\bindicators?\b|\b(?:I|1)_\s*\{?\s*[A-Z]|𝟙|\\mathbb\s*\{?\s*1",
            re.IGNORECASE,
        ),
    ),
    "convolution": (
        re.compile(r"\bconvol(?:ve|ution)\w*", re.IGNORECASE),
        lambda text: bool(
            re.search(r"\bconvol(?:ve|ution)\w*", text, re.IGNORECASE)
            or (
                re.search(r"\bindependent\b", text, re.IGNORECASE)
                and _SUM_DENSITY.search(text)
            )
        ),
    ),
}


def math_objects(query: str) -> list[str]:
    """Mathematical objects a query names explicitly, in registry order."""
    return [name for name, (named, _) in _MATH_OBJECTS.items() if named.search(query)]


def shows_math_object(name: str, text: str) -> bool:
    """Whether text states or uses the object itself, not only shared words."""
    evidence = _MATH_OBJECTS[name][1]
    text = " ".join(text.split())
    if callable(evidence):
        return bool(evidence(text))
    return bool(evidence.search(text))


def concept_query(query: str) -> str | None:
    for concept, conditions in _CONCEPTS.items():
        if all(re.search(pattern, query, re.IGNORECASE) for pattern in conditions):
            return concept
    return None


def bibliography(text: str) -> bool:
    return bool(
        re.search(r"(?im)^\s*(bibliography|references|works cited)\s*$", text)
        or len(re.findall(r"\b(?:19|20)\d\d[a-z]?\b", text)) >= 4
        or len(re.findall(r"\((?:19|20)\d\d[a-z]?\)\.", text)) >= 2
        or len(re.findall(r"(?:doi\.org/|arxiv\.org/abs/)", text, re.IGNORECASE)) >= 2
    )


def _role(hit: dict[str, Any]) -> str:
    title = hit["title"].lower()
    excerpt = hit.get("excerpt", "")
    if hit.get("page_role") == "bibliography" or bibliography(excerpt):
        return "bibliography"
    if "syllabus" in title or hit["kind"] == "syllabus":
        return "administrative"
    if re.search(r"\b(?:worked example|example \d+)\b", excerpt, re.IGNORECASE):
        return "worked_example"
    if "solution" in hit["types"]:
        return "solution"
    if "exam" in hit["types"]:
        return "problem_statement"
    if "handout" in title or "lecture" in hit["types"]:
        return "instructional_content"
    return "unknown"


def search_materials(
    snapshot: dict[str, Any],
    query: str,
    course: str | None = None,
    limit: int = 20,
    include_other: bool = False,
    file_text: FileText | None = None,
    semantic: SemanticSearch | None = None,
    mode: str = "hybrid",
    resource_types: list[str] | None = None,
    exclude_types: list[str] | None = None,
    folder: str | None = None,
    transcripts: Transcripts | None = None,
    captions: Captions | None = None,
) -> list[dict[str, Any]]:
    """Keyword, semantic or hybrid (reciprocal-rank fusion of both) search.

    Without a semantic index every mode falls back to keywords; each hit
    says how it matched. resource_types and exclude_types filter by the
    labels of file_types (or a hit's kind for pages, assignments and posts),
    and folder keeps files whose folder contains it.
    """
    if mode not in {"hybrid", "keyword", "semantic"}:
        raise CanvasLookupError("mode must be hybrid, keyword or semantic")
    check_types(resource_types, exclude_types)
    courses = _courses(snapshot, course, include_other)
    files = {f["id"]: (f, c) for c in courses for f in c.get("files", [])}
    filtered = bool(resource_types or exclude_types or folder)

    expanded = concept_query(query) if mode != "keyword" else None

    def rerank(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
        reference_query = re.search(
            r"\b(?:bibliography|references|syllabus|schedule|policy)\b",
            query,
            re.IGNORECASE,
        )

        def priority(pair: tuple[int, dict[str, Any]]) -> float:
            rank, hit = pair
            role = hit["page_role"]
            penalty = (
                0
                if reference_query
                else {
                    "administrative": 8,
                    "bibliography": 15,
                    "instructional_content": -1.5,
                }.get(role, 0)
            )
            if (expanded or query).lower() in hit.get("excerpt", "").lower():
                penalty -= 2
            return rank + penalty

        return [hit for _, hit in sorted(enumerate(hits), key=priority)][:limit]

    def keep(hit: dict[str, Any]) -> bool:
        match = files.get(hit.get("file_id"))
        if match is None:
            entry = None
            hit["types"] = ["page" if hit["kind"] == "front page" else hit["kind"]]
        else:
            entry, owner = match
            hit["types"] = file_types(entry, owner)
            if entry.get("cache_stale"):
                hit["cache_stale"] = True
        hit["page_role"] = _role(hit)
        if hit["kind"] == "transcription":
            hit["verify_with_image"] = True
        if folder and (
            entry is None or folder.lower() not in (entry.get("folder") or "").lower()
        ):
            return False
        return _wanted(hit["types"], resource_types, exclude_types)

    def lexical() -> list[dict[str, Any]]:
        return _distinct(
            [
                h
                for h in _keyword_hits(
                    courses,
                    snapshot,
                    query,
                    file_text,
                    transcripts,
                    captions,
                    relaxed=mode != "keyword",
                )
                if keep(h)
            ]
        )

    keyword = [] if mode == "semantic" and semantic else lexical()
    if expanded:
        additional = [
            {**hit, "expanded_query": expanded}
            for hit in _keyword_hits(
                courses, snapshot, expanded, file_text, transcripts, captions
            )
            if keep(hit)
        ]
        keyword = _distinct([*additional, *keyword])
    if semantic is None or mode == "keyword":
        return rerank(keyword)
    by_id = {c["id"]: c for c in courses}
    meaning = []
    # Filters drop candidates, so they draw from a deeper semantic ranking.
    depth = 400 if filtered else max(limit, 50)
    for similarity, info in semantic(expanded or query, set(by_id), depth):
        c = by_id[info["course_id"]]
        hit = {
            "course": c.get("course_code"),
            "kind": info["kind"],
            "title": info["title"],
            "similarity": round(similarity, 3),
            "confidence": info.get("confidence"),
            "excerpt": info.get("excerpt", ""),
            **{
                k: info[k]
                for k in (
                    "file_id",
                    "page_number",
                    "page",
                    "assignment_id",
                    "video_id",
                    "start",
                    "end",
                    "url",
                    "also_in",
                )
                if info.get(k) is not None
            },
        }
        if hit.get("file_id") and not hit.get("url"):
            hit["url"] = file_url(snapshot, c, hit["file_id"])
        if keep(hit):
            meaning.append(hit)
    if mode == "semantic":
        if meaning:
            if expanded:
                return rerank(
                    _distinct(
                        [
                            *keyword,
                            *[
                                {**h, "match": "semantic", "expanded_query": expanded}
                                for h in meaning
                            ],
                        ]
                    )
                )
            return rerank([{**h, "match": "semantic"} for h in meaning])
        return rerank(keyword or lexical())
    fused: dict[tuple[Any, ...], dict[str, Any]] = {}
    for source, hits in (("keyword", keyword), ("semantic", meaning)):
        for rank, hit in enumerate(hits):
            entry = fused.setdefault(_hit_key(hit), {**hit, "rrf": 0.0, "matched": []})
            if source in entry["matched"]:
                if hit.get("file_id") != entry.get("file_id"):
                    copies = entry.setdefault("also_in", [])
                    copy = {
                        k: hit[k]
                        for k in ("title", "file_id", "page_number", "url")
                        if hit.get(k) is not None
                    }
                    if copy not in copies:
                        copies.append(copy)
                continue  # a lower-ranked copy adds no rank of its own
            entry["rrf"] += 1 / (RRF_K + rank + 1)
            entry["matched"].append(source)
            if source == "semantic":
                entry["similarity"] = hit["similarity"]
                entry["confidence"] = hit.get("confidence")
    ranked = rerank(
        _distinct(sorted(fused.values(), key=lambda h: h["rrf"], reverse=True))
    )
    for hit in ranked:
        matched = hit.pop("matched")
        hit["match"] = "both" if len(set(matched)) == 2 else matched[0]
        hit["rrf"] = round(hit["rrf"], 4)
    return ranked


def _distinct(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse hits showing the same text (a lecture and the combined deck
    that contains it) into the best-ranked one, listing the rest in also_in."""
    kept: dict[str, dict[str, Any]] = {}
    out = []
    for hit in hits:
        excerpt = " ".join(hit.get("excerpt", "").lower().split())[:240]
        key = (
            f"{hit['video_id']}|{hit.get('start')}|{excerpt}"
            if hit.get("video_id")
            else excerpt
        )
        if key and key in kept:
            kept[key].setdefault("also_in", []).append(
                {
                    k: hit[k]
                    for k in ("title", "file_id", "page_number", "page", "url")
                    if hit.get(k) is not None
                }
            )
            continue
        if key:
            kept[key] = hit
        out.append(hit)
    return out


_SEARCH_STOPWORDS = frozenset(
    "a about an and are as at be by can did do does for from had has have how i in is it "  # noqa: SIM905
    "many of on or should so than that the their them they this to use was what when "
    "where which who why will with would you your".split()
)


def _keyword_hits(
    courses: list[dict[str, Any]],
    snapshot: dict[str, Any],
    query: str,
    file_text: FileText | None,
    transcripts: Transcripts | None = None,
    captions: Captions | None = None,
    *,
    relaxed: bool = False,
) -> list[dict[str, Any]]:
    terms = dict.fromkeys(t for t in re.findall(r"\w+", query.lower()) if len(t) > 1)
    if relaxed:
        significant = {term: None for term in terms if term not in _SEARCH_STOPWORDS}
        terms = significant or terms
    if not terms:
        raise CanvasLookupError("search needs at least one word")
    minimum_matches = (
        len(terms)
        if not relaxed
        else max(min(2, len(terms)), math.ceil(len(terms) / 2))
    )
    frequencies: Counter[str] = Counter()
    candidates = []
    count = total_words = 0
    for course in courses:
        for kind, title, text, reference in documents(
            snapshot, course, file_text, transcripts, captions
        ):
            words = re.findall(r"\w+", text.lower())
            heading = Counter(re.findall(r"\w+", title.lower()))
            body = Counter(word for word in words if word in terms)
            matched = {
                term: body[term] + 3 * heading[term]
                for term in terms
                if body[term] or heading[term]
            }
            frequencies.update(matched.keys())
            count += 1
            total_words += len(words)
            if len(matched) >= minimum_matches:
                candidates.append(
                    (course, kind, title, text, reference, matched, len(words))
                )
    avg_words = max(total_words / max(count, 1), 1)
    hits = []
    for course, kind, title, text, reference, matched, length in candidates:
        norm = 1.2 * (0.25 + 0.75 * length / avg_words)
        score = sum(
            math.log1p((count - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
            * (freq * 2.2 / (freq + norm))
            for term, freq in matched.items()
        )
        score *= len(matched) / len(terms)
        first = min(
            (
                m.start()
                for m in re.finditer(r"\w+", text.lower())
                if m.group() in matched
            ),
            default=-1,
        )
        start = max(first - 120, 0)
        hits.append(
            {
                "course": course.get("course_code"),
                "kind": kind,
                "title": title,
                "score": round(score, 5),
                "excerpt": (
                    text[start : start + 360] if first >= 0 else text[:240]
                ).strip(),
                "match": "keyword",
                **(
                    {"page_role": "bibliography"}
                    if kind == "file text" and bibliography(text)
                    else {}
                ),
                **reference,
            }
        )
    return sorted(hits, key=lambda hit: hit["score"], reverse=True)


def list_discussions(course: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "topic_id": t.get("id"),
            "title": t.get("title"),
            "author": t.get("author"),
            "posted_at": t.get("posted_at"),
            "last_reply_at": t.get("last_reply_at"),
            "replies": len(t.get("entries", [])),
            "locked": bool(t.get("locked")),
            "url": t.get("html_url"),
        }
        for t in sorted(
            course.get("discussions", []),
            key=lambda t: t.get("last_reply_at") or t.get("posted_at") or "",
            reverse=True,
        )
    ]


def discussion_detail(course: dict[str, Any], topic: str | int) -> dict[str, Any]:
    text = str(topic).strip()
    topics = course.get("discussions", [])
    found = next((t for t in topics if str(t.get("id")) == text), None)
    if found is None:
        wanted = _norm(text)
        matches = [
            t for t in topics if wanted and wanted in _norm(t.get("title") or "")
        ]
        if len(matches) != 1:
            names = ", ".join(
                f"{t.get('title')} ({t.get('id')})" for t in (matches or topics)[:20]
            )
            raise CanvasLookupError(
                f"no single discussion matches {text!r}; topics: {names}"
            )
        found = matches[0]
    return {
        "topic_id": found.get("id"),
        "title": found.get("title"),
        "author": found.get("author"),
        "posted_at": found.get("posted_at"),
        "text": html_to_text(found.get("message")),
        "images": html_images(found.get("message"), course),
        "replies": [
            {
                "id": e.get("id"),
                "parent_id": e.get("parent_id"),
                "author": e.get("author"),
                "created_at": e.get("created_at"),
                "text": html_to_text(e.get("message")),
                "images": html_images(e.get("message"), course),
            }
            for e in found.get("entries", [])
        ],
        "url": found.get("html_url"),
    }


def inbox(
    snapshot: dict[str, Any], unread_only: bool = False, limit: int = 20
) -> list[dict[str, Any]]:
    rows = []
    for c in snapshot.get("inbox", []):
        if unread_only and c.get("workflow_state") != "unread":
            continue
        last = (c.get("messages") or [{}])[0]
        rows.append(
            {
                "conversation_id": c.get("id"),
                "subject": c.get("subject"),
                "course": c.get("context_name"),
                "participants": c.get("participants"),
                "unread": c.get("workflow_state") == "unread",
                "last_message_at": c.get("last_message_at"),
                "messages": c.get("message_count"),
                "preview": html_to_text(last.get("body"))[:200],
            }
        )
    return rows[:limit]


def conversation_detail(
    snapshot: dict[str, Any], conversation_id: int
) -> dict[str, Any]:
    for c in snapshot.get("inbox", []):
        if c.get("id") == conversation_id:
            return {
                "conversation_id": c.get("id"),
                "subject": c.get("subject"),
                "course": c.get("context_name"),
                "participants": c.get("participants"),
                "messages": [
                    {
                        "author": m.get("author"),
                        "created_at": m.get("created_at"),
                        "text": html_to_text(m.get("body")),
                    }
                    for m in c.get("messages", [])
                ],
                "note": "Read from the cache; Canvas still shows it unread if it was (never marked read).",
            }
    raise CanvasLookupError(f"no cached conversation {conversation_id}")


def quizzes(
    snapshot: dict[str, Any],
    now: dt.datetime,
    course: str | None = None,
    include_past: bool = False,
) -> list[dict[str, Any]]:
    rows = []
    for c in _courses(snapshot, course):
        for q in c.get("quizzes", []):
            due = parse_time(q.get("due_at"))
            if not include_past and due is not None and due < now:
                continue
            allowed = q.get("allowed_attempts")
            used = q.get("attempts_used") or 0
            rows.append(
                {
                    "course": c.get("course_code"),
                    "quiz_id": q.get("id"),
                    "title": q.get("title"),
                    "due_at": q.get("due_at"),
                    "unlock_at": q.get("unlock_at"),
                    "lock_at": q.get("lock_at"),
                    "time_limit_minutes": q.get("time_limit"),
                    "points_possible": q.get("points_possible"),
                    "questions": q.get("question_count"),
                    "attempts_used": used,
                    # Canvas uses -1 for unlimited attempts.
                    "attempts_remaining": None
                    if allowed in (None, -1)
                    else max(allowed - used, 0),
                    "kept_score": q.get("kept_score"),
                    "url": q.get("html_url"),
                }
            )
    return sorted(rows, key=lambda r: r["due_at"] or "9999")


def todo_items(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    by_id = {c["id"]: c.get("course_code") for c in snapshot.get("courses", [])}
    return [
        {
            "course": by_id.get(item.get("course_id"), item.get("course_id")),
            "kind": "peer review"
            if item.get("type") == "reviewing"
            else item.get("type"),
            "name": item.get("name"),
            "due_at": item.get("due_at"),
            "points_possible": item.get("points_possible"),
            "url": item.get("html_url"),
        }
        for item in snapshot.get("todo", [])
    ]


def recent_activity(
    snapshot: dict[str, Any], now: dt.datetime, days: int
) -> list[dict[str, Any]]:
    start = now - dt.timedelta(days=days)
    by_id = {c["id"]: c.get("course_code") for c in snapshot.get("courses", [])}
    rows = []
    for item in snapshot.get("activity", []):
        moment = parse_time(item.get("updated_at") or item.get("created_at"))
        if moment is None or moment < start:
            continue
        rows.append(
            {
                "course": by_id.get(item.get("course_id"), item.get("course_id")),
                "type": item.get("type"),
                "title": item.get("title"),
                "text": html_to_text(item.get("message"))[:500],
                "at": item.get("updated_at") or item.get("created_at"),
                "unread": item.get("read_state") is False,
                "url": item.get("html_url"),
            }
        )
    return sorted(rows, key=lambda r: r["at"], reverse=True)


def course_staff(course: dict[str, Any]) -> dict[str, Any]:
    return {
        "course": course.get("course_code"),
        "staff": course.get("staff", []),
        "note": "Emails appear only where Canvas shows them to students; office hours are usually in the syllabus.",
    }


def front_page(snapshot: dict[str, Any], course: dict[str, Any]) -> dict[str, Any]:
    page = course.get("front_page")
    if not page:
        raise CanvasLookupError(
            f"{course.get('course_code')} has no front page (or it is hidden)"
        )
    return {
        "title": page.get("title"),
        "updated_at": page.get("updated_at"),
        "text": html_to_text(page.get("body")),
        "links": html_links(page.get("body")),
        "images": html_images(page.get("body"), course),
        "url": page_url(snapshot, course, page["url"]) if page.get("url") else None,
    }
