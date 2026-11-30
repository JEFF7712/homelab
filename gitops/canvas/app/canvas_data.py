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
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

SCHEMA = 1
# UW–Madison letter scale; individual syllabi may set their own cutoffs.
DEFAULT_TARGETS = {"A": 93.0, "AB": 88.0, "B": 83.0, "BC": 78.0, "C": 70.0}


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

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in {"script", "style"}:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def html_to_text(markup: str | None) -> str:
    if not markup:
        return ""
    parser = _Text()
    parser.feed(markup)
    parser.close()
    text = html.unescape("".join(parser.parts))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    return dt.datetime.fromisoformat(value)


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
                    "submitted": _submitted(submission),
                    "url": assignment.get("html_url"),
                }
            )
    return sorted(rows, key=lambda row: row["due_at"])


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
    course: dict[str, Any], targets: dict[str, float] | None = None
) -> dict[str, Any]:
    """Current percentage and the average needed on ungraded work.

    Assumes every remaining counted assignment earns the same fraction of
    its points. Drop-lowest rules and extra credit are not modelled; the
    result says so when the course uses them.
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
    if not any(g["remaining"] for g in groups):
        notes.append("No ungraded counted work remains in Canvas.")
    return {
        "course": course.get("course_code"),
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


def _documents(course: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(kind, title, text) for everything searchable in one course."""
    docs = [("syllabus", "Syllabus", html_to_text(course.get("syllabus_html")))]
    docs += [
        ("page", p.get("title") or p.get("url", ""), html_to_text(p.get("body")))
        for p in course.get("pages", [])
    ]
    docs += [
        ("assignment", a["name"], html_to_text(a.get("description")))
        for _, a in _assignments(course)
    ]
    docs += [
        ("announcement", a.get("title") or "", html_to_text(a.get("message")))
        for a in course.get("announcements", [])
    ]
    docs += [
        ("module item", f"{m.get('name')}: {i.get('title')}", "")
        for m in course.get("modules", [])
        for i in m.get("items", [])
    ]
    docs += [
        ("file", f.get("display_name") or "", f.get("folder") or "")
        for f in course.get("files", [])
    ]
    return docs


def search_materials(
    snapshot: dict[str, Any],
    query: str,
    course: str | None = None,
    limit: int = 20,
    include_other: bool = False,
) -> list[dict[str, Any]]:
    terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 1]
    if not terms:
        raise CanvasLookupError("search needs at least one word")
    hits = []
    for c in _courses(snapshot, course, include_other):
        for kind, title, text in _documents(c):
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
                    }
                )
    return sorted(hits, key=lambda h: h["score"], reverse=True)[:limit]
