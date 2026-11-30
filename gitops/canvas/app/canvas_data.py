"""Pure reads over the cached Canvas snapshot.

The sync worker writes one JSON snapshot; everything here takes that
snapshot as a dict and returns plain data, so the MCP server and the
tests share one implementation and never touch the network.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import zoneinfo
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

SCHEMA = 1
# UW–Madison letter scale; individual syllabi may set their own cutoffs.
DEFAULT_TARGETS = {"A": 93.0, "AB": 88.0, "B": 83.0, "BC": 78.0, "C": 70.0}
DEFAULT_BASE_URL = "https://canvas.wisc.edu"
try:
    CENTRAL: dt.tzinfo = zoneinfo.ZoneInfo("America/Chicago")
except zoneinfo.ZoneInfoNotFoundError:  # image without tzdata
    CENTRAL = dt.timezone(dt.timedelta(hours=-6), "CST")
FILE_LINK = re.compile(r"/files/(\d+)")
# Submission types that mean nothing is handed in through Canvas.
NO_SUBMISSION = {"none", "not_graded", "on_paper", "external_tool"}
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


class _Text(HTMLParser):
    BLOCK = frozenset(
        {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.links: list[dict[str, Any]] = []
        self.href: str | None = None
        self.anchor: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in {"script", "style"}:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.anchor = []

    def handle_endtag(self, tag: str) -> None:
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
        if not self.skip:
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
    text = html.unescape("".join(_parse(markup).parts))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def html_links(markup: str | None) -> list[dict[str, Any]]:
    """Links in HTML; file_id is set for links to Canvas files."""
    return _parse(markup).links


def linked_file_ids(markup: str | None) -> list[int]:
    return [int(m) for m in FILE_LINK.findall(markup or "")]


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    moment = dt.datetime.fromisoformat(value)
    # Canvas sends UTC; a bare date or naive time is read as UTC too.
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)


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
    """Normalized names a course answers to exactly: 'chem562', 'cs354', ..."""
    keys = {_norm(course.get("course_code") or "")}
    match = COURSE_CODE.match(course.get("course_code") or "")
    if match:
        subject, number = _norm(match.group(1)), match.group(2)
        keys.add(subject + number)
        keys.update(alias + number for alias in SUBJECT_ALIASES.get(subject, ()))
    return keys - {""}


def short_code(course: dict[str, Any]) -> str:
    """'FA26 COMPSCI 354 002' -> 'COMPSCI 354' for compact messages."""
    code = course.get("course_code") or course.get("name") or ""
    match = COURSE_CODE.match(code)
    return f"{match.group(1)} {match.group(2)}" if match else code


def file_text_loader(data_dir: Path) -> FileText:
    """Reads the per-page text the sync worker extracted into text/<id>.json."""

    def load(entry: dict[str, Any]) -> list[str] | None:
        try:
            record = json.loads(
                (data_dir / "text" / f"{int(entry['id'])}.json").read_text()
            )
        except (FileNotFoundError, ValueError):
            return None
        return record.get("pages")

    return load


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


def requires_submission(assignment: dict[str, Any]) -> bool:
    """False for reminders and in-class or external work with no Canvas upload."""
    types = set(assignment.get("submission_types") or [])
    return bool(types) and not types <= NO_SUBMISSION


def is_graded(assignment: dict[str, Any]) -> bool:
    types = set(assignment.get("submission_types") or [])
    return (assignment.get("points_possible") or 0) > 0 and "not_graded" not in types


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
            submission = assignment.get("submission") or {}
            rows.append(
                {
                    "course": c.get("course_code"),
                    "assignment": assignment["name"],
                    "group": group.get("name"),
                    "due_at": assignment["due_at"],
                    "points_possible": assignment.get("points_possible"),
                    "id": assignment.get("id"),
                    "graded": is_graded(assignment),
                    "requires_submission": requires_submission(assignment),
                    "submitted": _submitted(submission),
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


def assignment_detail(
    course: dict[str, Any], assignment: dict[str, Any]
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
        "graded": is_graded(assignment),
        "requires_submission": requires_submission(assignment),
        "submission_types": assignment.get("submission_types"),
        "allowed_attempts": assignment.get("allowed_attempts"),
        "instructions": html_to_text(assignment.get("description")),
        "links": html_links(assignment.get("description")),
        "rubric": rubric,
        "submission": {
            "submitted": _submitted(submission),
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


def exam_dates_in_text(
    course: dict[str, Any], text: str, now: dt.datetime
) -> list[dict[str, Any]]:
    """Lines that name an exam and a date, e.g. 'Final exam: Thu Dec 17, 5:05-7:05 PM'."""
    found = []
    for line in re.split(r"\n|(?<=[.;])\s+", text):
        if not EXAM.search(line):
            continue
        dates = []
        for match in MONTH_DATE.finditer(line):
            month = MONTHS[match.group(1).lower()[:3]]
            dates.append((month, int(match.group(2)), match.group(3)))
        for match in NUMERIC_DATE.finditer(line):
            dates.append((int(match.group(1)), int(match.group(2)), match.group(3)))
        for month, day, year in dates[:2]:
            if not (1 <= month <= 12 and 1 <= day <= 31):
                continue
            full_year = (
                int(year) + (2000 if year and len(year) == 2 else 0)
                if year
                else _term_year(course, month, day, now)
            )
            try:
                date = dt.date(full_year, month, day)
            except ValueError:
                continue
            time = TIME.search(line)
            found.append(
                {
                    "date": date.isoformat(),
                    "time": time.group(1).strip() if time else None,
                    "text": " ".join(line.split())[:200],
                }
            )
    return found


def exam_schedule(
    snapshot: dict[str, Any],
    now: dt.datetime,
    course: str | None = None,
    include_past: bool = False,
    file_text: FileText | None = None,
) -> list[dict[str, Any]]:
    """Exams from the course calendar, exam assignments and syllabus or page text.

    Calendar events and assignments are Canvas's own dates (confidence
    "canvas"); dates read from text are "syllabus text" and worth confirming.
    """
    today = now.date()
    # One exam per course and day: the syllabus, a page and the calendar
    # describing the same final merge into one entry listing every source.
    entries: dict[tuple[Any, str], dict[str, Any]] = {}

    def add(
        c: dict[str, Any],
        title: str,
        when: str,
        source: str,
        confidence: str,
        **extra: Any,
    ) -> None:
        moment = parse_time(when)
        if moment is None:
            return
        day = moment.astimezone(CENTRAL).date() if "T" in when else moment.date()
        if day < today and not include_past:
            return
        key = (c["id"], day.isoformat())
        existing = entries.get(key)
        if existing and (existing["confidence"] == "canvas" or confidence != "canvas"):
            existing["sources"].append(source)
            if not existing.get("time") and extra.get("time"):
                existing["time"] = extra["time"]
            return
        sources = existing["sources"] if existing else []
        entries[key] = {
            "course": c.get("course_code"),
            "title": title,
            "date": day.isoformat(),
            "start_at": when if "T" in when else None,
            "confidence": confidence,
            "sources": [source, *sources],
            **extra,
        }

    for c in _courses(snapshot, course):
        for event in c.get("calendar", []):
            if EXAM.search(event.get("title") or "") and event.get("start_at"):
                add(
                    c,
                    event["title"],
                    event["start_at"],
                    "calendar",
                    "canvas",
                    end_at=event.get("end_at"),
                    location=event.get("location_name"),
                    url=event.get("html_url"),
                )
        for group, a in _assignments(c):
            named = EXAM.search(a["name"]) or EXAM.search(group.get("name") or "")
            if named and a.get("due_at"):
                add(
                    c,
                    a["name"],
                    a["due_at"],
                    "assignment",
                    "canvas",
                    url=a.get("html_url"),
                )
        texts = [("syllabus", html_to_text(c.get("syllabus_html")))]
        texts += [
            (f"page {p.get('title')}", html_to_text(p.get("body")))
            for p in c.get("pages", [])
        ]
        for f in c.get("files", []):
            if "syllab" in (f.get("display_name") or "").lower() and file_text:
                texts.append(
                    (f"file {f.get('display_name')}", "\n".join(file_text(f) or []))
                )
        for source, text in texts:
            for found in exam_dates_in_text(c, text, now):
                add(
                    c,
                    found["text"],
                    found["date"],
                    source,
                    "syllabus text",
                    time=found["time"],
                )
    return sorted(entries.values(), key=lambda e: (e["date"], e["course"] or ""))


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
    for c in _courses(snapshot, course):
        for event in c.get("calendar", []):
            start = parse_time(event.get("start_at"))
            if start and now <= start <= end:
                rows.append(
                    {
                        "course": c.get("course_code"),
                        "kind": "event",
                        "title": event.get("title"),
                        "at": event["start_at"],
                        "location": event.get("location_name"),
                        "url": event.get("html_url"),
                    }
                )
        for _, a in _assignments(c):
            due = parse_time(a.get("due_at"))
            if due and now <= due <= end:
                rows.append(
                    {
                        "course": c.get("course_code"),
                        "kind": "due",
                        "title": a["name"],
                        "at": a["due_at"],
                        "requires_submission": requires_submission(a),
                        "submitted": _submitted(a.get("submission")),
                        "url": a.get("html_url"),
                    }
                )
    for exam in exam_schedule(snapshot, now, course, file_text=file_text):
        if exam["confidence"] != "canvas" and exam["date"] <= end.date().isoformat():
            # Canvas-dated exams are already listed as events or deadlines.
            rows.append(
                {
                    "course": exam["course"],
                    "kind": "exam (from syllabus text)",
                    "title": exam["title"],
                    "at": exam["date"],
                    "time": exam.get("time"),
                }
            )
    return sorted(rows, key=lambda r: r["at"])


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
    }


def project_grade(
    course: dict[str, Any],
    targets: dict[str, float] | None = None,
    future_work: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Current percentage and the average needed on ungraded work.

    Assumes every remaining counted assignment earns the same fraction of
    its points. A weighted group with no counted assignments yet (a final
    exam not published in Canvas) is remaining work too: it earns that same
    fraction of its weight. future_work adds work Canvas does not list yet,
    read from the syllabus: {"name", "points"} in an unweighted course or
    {"name", "weight"} (percent) in a weighted one. Drop-lowest rules and
    extra credit are not modelled; the result says so when the course uses
    them.
    """
    weighted = bool(course.get("apply_group_weights"))
    groups = []
    for group in course.get("assignment_groups", []):
        earned = possible = remaining = 0.0
        for assignment in group.get("assignments", []):
            if not _counted(assignment):
                continue
            points = float(assignment["points_possible"])
            submission = assignment.get("submission") or {}
            if submission.get("excused"):
                continue
            if submission.get("score") is not None:
                earned += float(submission["score"])
                possible += points
            else:
                remaining += points
        weight = float(group.get("group_weight") or 0) if weighted else 1.0
        groups.append(
            {
                "name": group.get("name"),
                "weight": weight,
                "earned": earned,
                "possible": possible,
                "remaining": remaining,
                "rules": bool(group.get("rules")),
                # Weight with nothing to score yet: future work of unknown size.
                "unpublished": weighted and weight > 0 and possible + remaining == 0,
            }
        )
    for item in future_work or []:
        name = str(item.get("name") or "future work")
        if weighted:
            if not item.get("weight"):
                raise CanvasLookupError(
                    f"{name}: a weighted course needs a weight (percent)"
                )
            weight = float(item["weight"])
            groups.append(
                {
                    "name": name,
                    "weight": weight,
                    "earned": 0.0,
                    "possible": 0.0,
                    "remaining": 0.0,
                    "rules": False,
                    "unpublished": True,
                    "added": True,
                }
            )
        else:
            if not item.get("points"):
                raise CanvasLookupError(f"{name}: an unweighted course needs points")
            groups.append(
                {
                    "name": name,
                    "weight": 1.0,
                    "earned": 0.0,
                    "possible": 0.0,
                    "remaining": float(item["points"]),
                    "rules": False,
                    "unpublished": False,
                    "added": True,
                }
            )

    def percent(fraction: float | None) -> float | None:
        # fraction None scores graded work only (Canvas's "current" score);
        # otherwise every remaining point earns that fraction.
        def part(g: dict[str, Any]) -> tuple[float, float]:
            if fraction is None:
                return g["earned"], g["possible"]
            return g["earned"] + fraction * g["remaining"], g["possible"] + g[
                "remaining"
            ]

        if weighted:
            total = value = 0.0
            for g in groups:
                if g["unpublished"]:
                    if fraction is not None:
                        total += g["weight"]
                        value += g["weight"] * fraction
                    continue
                numerator, denominator = part(g)
                if denominator > 0 and g["weight"] > 0:
                    total += g["weight"]
                    value += g["weight"] * numerator / denominator
            return 100 * value / total if total else None
        parts = [part(g) for g in groups]
        possible = sum(d for _, d in parts)
        return 100 * sum(n for n, _ in parts) / possible if possible else None

    current = percent(None)
    floor = percent(0.0)
    ceiling = percent(1.0)
    needed: dict[str, Any] = {}
    for letter, cutoff in (targets or DEFAULT_TARGETS).items():
        if floor is None or ceiling is None:
            needed[letter] = None
        elif floor >= cutoff:
            needed[letter] = "secured"
        elif ceiling < cutoff:
            needed[letter] = "out of reach"
        else:
            # percent(x) is linear in x between floor and ceiling.
            needed[letter] = round(100 * (cutoff - floor) / (ceiling - floor), 1)
    notes = []
    if any(g["rules"] for g in groups):
        notes.append("Some groups drop scores; the projection ignores drop rules.")
    unpublished = [g for g in groups if g["unpublished"] and not g.get("added")]
    if unpublished:
        listed = ", ".join(f"{g['name']} ({g['weight']:g}%)" for g in unpublished)
        notes.append(
            f"No assignments are published yet in {listed}; the projection counts "
            "that weight as remaining work at the same average."
        )
    added = [g["name"] for g in groups if g.get("added")]
    if added:
        notes.append(f"Includes future work you supplied: {', '.join(added)}.")
    requires_future_work = False
    if not weighted:
        empty = [g["name"] for g in groups if g["possible"] + g["remaining"] == 0]
        if empty:
            notes.append(
                "Groups with no points yet cannot be sized in an unweighted course "
                f"and are left out: {', '.join(map(str, empty))}. Check the syllabus."
            )
        total = sum(g["possible"] + g["remaining"] for g in groups)
        left = sum(g["remaining"] for g in groups)
        low = bool(total) and left / total < 0.15
        if low and not added:
            notes.append(
                f"Only {left:g} of {total:g} points remain in Canvas. If the syllabus "
                "has an exam Canvas does not list yet, pass it as future_work "
                '({"name": "Final", "points": N}) for a realistic projection.'
            )
        # Unsized work, or too little left to be the whole term: the caller
        # must confirm against the syllabus before trusting the letters.
        requires_future_work = not added and (bool(empty) or low)
    if not any(g["remaining"] for g in groups) and not unpublished and not added:
        notes.append("No ungraded counted work remains in Canvas.")
    drop_rules = any(g["rules"] for g in groups)
    return {
        "course": course.get("course_code"),
        # Machine-readable trust: present the letters as definitive only when
        # projection_complete is true; otherwise read the notes first.
        "projection_complete": not requires_future_work and not drop_rules,
        "requires_future_work": requires_future_work,
        "ignores_drop_rules": drop_rules,
        "estimated_unpublished_weight": sum(
            g["weight"] for g in groups if g["unpublished"]
        ),
        "weighted_groups": weighted,
        "current_percent": None if current is None else round(current, 2),
        "if_zero_on_remaining": None if floor is None else round(floor, 2),
        "if_perfect_on_remaining": None if ceiling is None else round(ceiling, 2),
        "needed_average_on_remaining_percent": needed,
        "canvas_current_score": (course.get("score") or {}).get("current_score"),
        "groups": groups,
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
                    "url": item.get("html_url"),
                }
            )
    return sorted(rows, key=lambda r: r["posted_at"], reverse=True)


def course_modules(course: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "module": module.get("name"),
            "items": [
                {
                    key: item.get(key)
                    for key in ("title", "type", "page_url", "content_id", "html_url")
                    if item.get(key) is not None
                }
                for item in module.get("items", [])
            ],
        }
        for module in sorted(
            course.get("modules", []), key=lambda m: m.get("position") or 0
        )
    ]


def course_files(
    course: dict[str, Any], query: str | None = None
) -> list[dict[str, Any]]:
    wanted = (query or "").lower()
    return [
        {
            "id": f["id"],
            "name": f.get("display_name"),
            "folder": f.get("folder"),
            "content_type": f.get("content_type"),
            "size": f.get("size"),
            "updated_at": f.get("updated_at"),
            "cached": bool(f.get("local_path")),
        }
        for f in course.get("files", [])
        if wanted in (f.get("display_name") or "").lower()
        or wanted in (f.get("folder") or "").lower()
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
    for item in course.get("pages", []):
        if wanted in {item.get("url", "").lower(), (item.get("title") or "").lower()}:
            return item
    titles = [p.get("title") for p in course.get("pages", [])]
    raise CanvasLookupError(
        f"no page {page!r} in {course.get('course_code')}; pages: {titles}"
    )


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
        "syllabus_files": named,
        "hint": "Read a linked or named syllabus file with read_course_file(file_id).",
    }


def recent_changes(
    snapshot: dict[str, Any],
    now: dt.datetime,
    days: int,
    course: str | None = None,
    include_other: bool = False,
) -> list[dict[str, Any]]:
    """Everything in the cache created, edited, posted or graded recently."""
    start = now - dt.timedelta(days=days)
    rows: list[dict[str, Any]] = []

    def add(c: dict[str, Any], kind: str, when: str | None, **fields: Any) -> None:
        moment = parse_time(when)
        if moment is not None and start <= moment <= now + dt.timedelta(days=1):
            rows.append(
                {"course": c.get("course_code"), "kind": kind, "at": when, **fields}
            )

    for c in _courses(snapshot, course, include_other):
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
                url=item.get("html_url"),
            )
    return sorted(rows, key=lambda r: r["at"], reverse=True)


def documents(
    snapshot: dict[str, Any], course: dict[str, Any], file_text: FileText | None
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
    return docs


# (query, course ids, limit) -> [(similarity, chunk info)], best first.
SemanticSearch = Callable[[str, set[int], int], list[tuple[float, dict[str, Any]]]]
RRF_K = 60


def _hit_key(hit: dict[str, Any]) -> tuple[Any, ...]:
    return (
        hit["course"],
        hit["kind"],
        hit["title"],
        hit.get("file_id"),
        hit.get("page_number"),
    )


def search_materials(
    snapshot: dict[str, Any],
    query: str,
    course: str | None = None,
    limit: int = 20,
    include_other: bool = False,
    file_text: FileText | None = None,
    semantic: SemanticSearch | None = None,
    mode: str = "hybrid",
) -> list[dict[str, Any]]:
    """Keyword, semantic or hybrid (reciprocal-rank fusion of both) search.

    Without a semantic index every mode falls back to keywords; each hit
    says how it matched.
    """
    if mode not in {"hybrid", "keyword", "semantic"}:
        raise CanvasLookupError("mode must be hybrid, keyword or semantic")
    courses = _courses(snapshot, course, include_other)
    keyword = (
        []
        if mode == "semantic" and semantic
        else _keyword_hits(courses, snapshot, query, file_text)
    )
    if semantic is None or mode == "keyword":
        return keyword[:limit]
    by_id = {c["id"]: c for c in courses}
    meaning = []
    for similarity, info in semantic(query, set(by_id), max(limit, 50)):
        c = by_id[info["course_id"]]
        hit = {
            "course": c.get("course_code"),
            "kind": info["kind"],
            "title": info["title"],
            "similarity": round(similarity, 3),
            "excerpt": info.get("excerpt", ""),
            **{
                k: info[k]
                for k in ("file_id", "page_number", "page", "assignment_id", "url")
                if info.get(k) is not None
            },
        }
        if hit.get("file_id") and not hit.get("url"):
            hit["url"] = file_url(snapshot, c, hit["file_id"])
        meaning.append(hit)
    if mode == "semantic":
        return [{**h, "match": "semantic"} for h in meaning[:limit]]
    fused: dict[tuple[Any, ...], dict[str, Any]] = {}
    for source, hits in (("keyword", keyword), ("semantic", meaning)):
        for rank, hit in enumerate(hits):
            entry = fused.setdefault(_hit_key(hit), {**hit, "rrf": 0.0, "matched": []})
            entry["rrf"] += 1 / (RRF_K + rank + 1)
            entry["matched"].append(source)
            if source == "semantic":
                entry["similarity"] = hit["similarity"]
    ranked = sorted(fused.values(), key=lambda h: h["rrf"], reverse=True)[:limit]
    for hit in ranked:
        matched = hit.pop("matched")
        hit["match"] = "both" if len(set(matched)) == 2 else matched[0]
        hit["rrf"] = round(hit["rrf"], 4)
    return ranked


def _keyword_hits(
    courses: list[dict[str, Any]],
    snapshot: dict[str, Any],
    query: str,
    file_text: FileText | None,
) -> list[dict[str, Any]]:
    terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 1]
    if not terms:
        raise CanvasLookupError("search needs at least one word")
    hits = []
    for c in courses:
        for kind, title, text, reference in documents(snapshot, c, file_text):
            haystack_title = title.lower()
            haystack = text.lower()
            score = 0
            for term in terms:
                in_title = haystack_title.count(term)
                in_text = haystack.count(term)
                if not in_title and not in_text:
                    break
                score += 5 * in_title + in_text
            else:
                first = haystack.find(terms[0])
                start = max(first - 120, 0)
                excerpt = text[start : start + 360] if first >= 0 else text[:240]
                hits.append(
                    {
                        "course": c.get("course_code"),
                        "kind": kind,
                        "title": title,
                        "score": score,
                        "excerpt": excerpt.strip(),
                        **reference,
                    }
                )
    return sorted(hits, key=lambda h: h["score"], reverse=True)
