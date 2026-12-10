"""Read-only exam study guides assembled from cached course evidence."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import canvas_data as data

MAX_TOPICS = 3
MAX_EXCERPT_CHARS = 280
EXAM_LABEL = re.compile(
    r"\b(final|midterm|exam)(?:\s+(?:exam\s+)?(\d+))?\b", re.IGNORECASE
)
SCOPE_LINE = re.compile(
    r"^\s*[-•]?\s*(?:(?P<exam>final(?: exam)?|midterm(?: exam)?(?: \d+)?|exam \d+)\s+)?"
    r"(?P<label>scope|topics(?: covered)?|material covered|covers|coverage)\s*"
    r"(?:[:–—-]\s*|(?<=covers)\s+)(?P<text>.*)$",
    re.IGNORECASE,
)
BULLET = re.compile(r"^\s*[-•]\s+(\S.*)$")


def _exam_label(title: str) -> tuple[str, str | None] | None:
    match = EXAM_LABEL.search(title)
    return (match[1].lower(), match[2]) if match else None


def _source_text(
    course: dict[str, Any], source: dict[str, Any], file_text: data.FileText | None
) -> str:
    kind = source["kind"]
    if kind == "syllabus":
        return data.html_to_text(course.get("syllabus_html"))
    if kind == "page":
        page = next(
            (p for p in course.get("pages", []) if p.get("url") == source.get("page")),
            None,
        )
        return data.html_to_text((page or {}).get("body"))
    if kind == "assignment":
        assignment = next(
            (
                a
                for group in course.get("assignment_groups", [])
                for a in group.get("assignments", [])
                if a.get("id") == source.get("assignment_id")
            ),
            None,
        )
        return data.html_to_text((assignment or {}).get("description"))
    if kind == "file" and file_text:
        entry = next(
            (f for f in course.get("files", []) if f["id"] == source.get("file_id")),
            None,
        )
        if entry and not entry.get("cache_stale"):
            pages = file_text(entry) or []
            page_number = source.get("page_number", 0)
            if 1 <= page_number <= len(pages):
                return pages[page_number - 1]
    return ""


def _stated_scope(
    course: dict[str, Any], exam: dict[str, Any], file_text: data.FileText | None
) -> list[dict[str, Any]]:
    selected = _exam_label(exam["title"])
    if selected is None and exam.get("exam_type") == "final":
        selected = ("final", None)
    if selected is None:
        return []
    findings: dict[str, dict[str, Any]] = {}
    for source in exam["sources"]:
        lines = [
            line.strip()
            for line in _source_text(course, source, file_text).splitlines()
            if line.strip()
        ]
        context = _exam_label(source.get("title") or "")
        if context is not None and context[0] == "exam" and context[1] is None:
            context = None
        for i, line in enumerate(lines):
            match = SCOPE_LINE.match(line)
            if not match:
                heading = _exam_label(line)
                if heading and re.match(
                    r"^(?:final|midterm|exam)\b", line, re.IGNORECASE
                ):
                    context = heading
                continue
            label = _exam_label(match["exam"]) if match["exam"] else context
            if label != selected:
                continue
            snippet = match["text"].strip()
            candidates = [snippet] if snippet else []
            if not snippet:
                for next_line in lines[i + 1 : i + 1 + MAX_TOPICS]:
                    bullet = BULLET.match(next_line)
                    if not bullet:
                        break
                    candidates.append(bullet[1])
            for text in candidates:
                if text.casefold() not in findings and len(findings) < MAX_TOPICS:
                    findings[text.casefold()] = {
                        "text": text[:MAX_EXCERPT_CHARS],
                        "source": source,
                    }
    return list(findings.values())


def _study_citations(
    snapshot: dict[str, Any],
    course: dict[str, Any],
    query: str,
    types: list[str],
    maximum: int,
    file_text: data.FileText | None,
    semantic: data.SemanticSearch | None,
    transcripts: data.Transcripts | None,
    captions: data.Captions | None,
) -> list[dict[str, Any]]:
    hits = data.search_materials(
        snapshot,
        query,
        str(course["id"]),
        limit=maximum * 4,
        file_text=file_text,
        semantic=semantic,
        transcripts=transcripts,
        captions=captions,
        resource_types=types,
        exclude_types=["solution"],
    )
    citations = []
    for hit in hits:
        if not hit.get("page_number") and not hit.get("start"):
            continue
        citation = {
            key: hit[key]
            for key in (
                "title",
                "url",
                "file_id",
                "page_number",
                "video_id",
                "start",
                "end",
                "kind",
                "match",
                "cache_stale",
            )
            if hit.get(key) is not None
        }
        citation["excerpt"] = hit.get("excerpt", "")[:MAX_EXCERPT_CHARS]
        citations.append(citation)
        if len(citations) == maximum:
            break
    return citations


def exam_study_guide(
    snapshot: dict[str, Any],
    course: dict[str, Any],
    now: dt.datetime,
    *,
    exam: str | None = None,
    topics: list[str] | None = None,
    file_text: data.FileText | None = None,
    semantic: data.SemanticSearch | None = None,
    transcripts: data.Transcripts | None = None,
    captions: data.Captions | None = None,
) -> dict[str, Any]:
    schedule = data.exam_schedule(snapshot, now, str(course["id"]), file_text=file_text)
    upcoming = [
        row
        for row in schedule["exams"]
        if not row["applicable_sections"] or row["applies_to_student"] is True
    ]
    if exam:
        requested = exam.strip().casefold()
        upcoming = [
            row
            for row in upcoming
            if requested == row["date"]
            or requested in row["title"].casefold()
            or requested == row.get("exam_type")
        ]
        if len(upcoming) != 1:
            raise data.CanvasLookupError(
                "Choose one upcoming exam by title or date from get_exam_schedule."
            )
    else:
        upcoming = [row for row in upcoming if row["kind"] != "makeup exam"]
    videos = course.get("videos", [])
    result: dict[str, Any] = {
        "course": course.get("course_code"),
        "exam": upcoming[0] if upcoming else None,
        "coverage": {
            **data.file_coverage(course),
            "exam_sources": schedule["coverage"][0]["searched"],
            "videos": len(videos),
            "videos_with_transcripts": sum(bool(captions(video)) for video in videos)
            if captions
            else 0,
        },
    }
    if not upcoming:
        result["note"] = "No applicable upcoming exam was found in the cached sources."
        return result
    if topics is not None and (
        not isinstance(topics, list)
        or len(topics) > MAX_TOPICS
        or any(
            not isinstance(topic, str) or not topic.strip() or len(topic) > 160
            for topic in topics
        )
    ):
        raise data.CanvasLookupError(
            "Provide up to three topics of 1 to 160 characters each."
        )
    selected = upcoming[0]
    scope = _stated_scope(course, selected, file_text)
    result["instructor_scope"] = {
        "status": "stated" if scope else "unknown",
        "statements": scope,
    }
    queries = [(topic.strip(), "requested") for topic in topics or []]
    if not queries:
        queries = [(row["text"], "instructor scope") for row in scope]
    groups = []
    for query, basis in dict.fromkeys(queries):
        if not re.search(r"\w{2,}", query):
            continue
        review = _study_citations(
            snapshot,
            course,
            query,
            ["lecture", "notes", "video"],
            4,
            file_text,
            semantic,
            transcripts,
            captions,
        )
        practice = _study_citations(
            snapshot,
            course,
            query,
            ["exam", "practice", "homework"],
            3,
            file_text,
            semantic,
            transcripts,
            captions,
        )
        groups.append(
            {"text": query, "basis": basis, "review": review, "practice": practice}
        )
    kind = selected.get("exam_type")
    papers = []
    for item in data.course_files(
        course, resource_types=["exam"], exclude_types=["solution"]
    ):
        label = _exam_label(item["name"] or "")
        if "practice" in item["types"] and (not kind or (label and label[0] == kind)):
            papers.append(
                {
                    "file_id": item["id"],
                    "title": item["name"],
                    "url": data.file_url(snapshot, course, item["id"]),
                    "cache_stale": item["cache_stale"],
                }
            )
    result.update(
        {
            "topics": groups,
            "historical_practice": papers[:5],
            "note": "Search matches and historical papers are study suggestions. Only instructor_scope states exam coverage.",
        }
    )
    return result
