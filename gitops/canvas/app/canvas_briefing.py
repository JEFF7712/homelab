"""Compose a read-only briefing from one consistent Canvas snapshot."""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import canvas_data as data

Row = dict[str, Any]


def _movement(change: Row) -> str:
    before = data.parse_time(change["previous_due_at"])
    after = data.parse_time(change["due_at"])
    if after is None:
        return "cleared"
    if before is None:
        return "added"
    return "earlier" if after < before else "later"


def _tasks(
    course: Row,
    missing: dict[int, Row],
    now: dt.datetime,
    end: dt.datetime,
    zone: dt.tzinfo,
) -> list[Row]:
    changes = {
        e["assignment_id"]: e
        for e in course.get("deadline_changes", [])
        if now - dt.timedelta(days=7) < dt.datetime.fromisoformat(e["at"]) <= now
    }
    # Prefer the full assignment, but retain missing work from hidden tabs.
    items = {key: ("", value) for key, value in missing.items()}
    for group in course.get("assignment_groups", []):
        for a in group["assignments"]:
            items[a["id"]] = (group.get("name") or "", a)
    rows = []
    for key, (group_name, a) in items.items():
        status = data.work_status(a, now, course)
        submission = a.get("submission") or {}
        flagged = key in missing or submission.get("missing")
        if status["state"] in {"excused", "unpublished", "submitted_ungraded"}:
            continue
        # An automatic zero can coexist with Canvas's missing flag.
        if status["completion"] == "done" and (
            not flagged or submission.get("submitted_at")
        ):
            continue
        change = changes.get(key)
        due = data.parse_time(a.get("due_at"))
        exam = bool(data.EXAM.search(a["name"]) or data.EXAM.search(group_name))
        if not flagged and not change:
            if (
                not due
                or due >= end
                or due.astimezone(zone).date() < now.astimezone(zone).date()
            ):
                continue
            if status["requires_student_action"] is False and not exam:
                continue
        reasons = []
        if flagged:
            reasons.append("Canvas marks missing")
        if change:
            reasons.append("deadline " + _movement(change))
        if due and due < now:
            reasons.append("past due")
        elif due and due <= now + dt.timedelta(hours=24):
            reasons.append("due within 24h")
        if exam:
            reasons.append("exam deadline")
        verify = (
            status["completion"] != "not_done"
            or status["requires_student_action"] is not True
        )
        action = "complete"
        if flagged or (due and due < now):
            action = "follow up"
        if verify or not due:
            action = "verify"
        row = {
            "course": course.get("course_code"),
            "course_id": course["id"],
            "assignment_id": key,
            "title": a["name"],
            "url": a.get("html_url") or missing.get(key, {}).get("html_url"),
            "due_at": due.astimezone(zone).isoformat() if due else None,
            "reasons": reasons or ["upcoming"],
            "action": action,
            "submission_platform": status["submission_platform"],
            "completion": "unknown"
            if status["completion"] == "done"
            else status["completion"],
        }
        if change:
            before = data.parse_time(change["previous_due_at"])
            row["previous_due_at"] = (
                before.astimezone(zone).isoformat() if before else None
            )
            row["observed_at"] = (
                dt.datetime.fromisoformat(change["at"]).astimezone(zone).isoformat()
            )
        rows.append(row)
    return rows


def _exam_priorities(
    events: list[Row],
    tasks: list[Row],
    now: dt.datetime,
    today: dt.date,
    zone: dt.tzinfo,
) -> list[Row]:
    """Exams within three days need preparation even with no task in Canvas."""
    # An exam that Canvas lists as an assignment is already a task.
    listed = {
        (t["course"], t["due_at"][:10])
        for t in tasks
        if "exam deadline" in t["reasons"] and t.get("due_at")
    }
    rows = []
    for event in events:
        if event.get("kind") != "exam":
            continue
        start = data.parse_time(event.get("start_at"))
        day = start.astimezone(zone).date() if start else None
        if day is None and event.get("date"):
            day = dt.date.fromisoformat(event["date"])
        if day is None or (day - today).days > 2:
            continue
        if (event.get("course"), day.isoformat()) in listed:
            continue
        soon = start <= now + dt.timedelta(hours=24) if start else day <= today
        rows.append(
            {
                "course": event.get("course"),
                "event_id": event["id"],
                "title": event.get("title"),
                "url": event.get("url"),
                "start_at": event.get("start_at"),
                "date": day.isoformat(),
                "location": event.get("location"),
                "reasons": ["exam within 24h" if soon else "exam within 3 days"],
                "action": "prepare",
            }
        )
    return rows


def _priority(row: Row) -> tuple[int, dt.datetime]:
    reasons = row["reasons"]
    if "Canvas marks missing" in reasons or "past due" in reasons:
        rank = 0
    elif "due within 24h" in reasons or "exam within 24h" in reasons:
        rank = 1
    elif "deadline earlier" in reasons or "exam within 3 days" in reasons:
        rank = 2
    else:
        rank = 3
    when = row.get("due_at") or row.get("start_at") or row.get("date")
    return rank, data.parse_time(when) or dt.datetime.max.replace(tzinfo=dt.UTC)


def _conflicts(events: list[Row]) -> list[Row]:
    """Return overlapping timed intervals. Adjacent meetings are compatible."""
    active = []
    conflicts = []
    for event in events:
        start = data.parse_time(event.get("start_at"))
        stop = data.parse_time(event.get("end_at"))
        if not start or not stop or stop <= start or event.get("all_day"):
            continue
        active = [(end, other) for end, other in active if end > start]
        for end, other in active:
            conflicts.append(
                {
                    "events": [other["id"], event["id"]],
                    "start_at": event["start_at"],
                    "end_at": (other if end < stop else event)["end_at"],
                }
            )
        active.append((stop, event))
    return conflicts


def briefing(
    snapshot: Row,
    now: dt.datetime,
    days: int = 7,
    course: str | None = None,
    timezone: str | None = None,
    file_text: data.FileText | None = None,
    prioritize: bool = True,
) -> Row:
    if not isinstance(prioritize, bool):
        raise data.CanvasLookupError("prioritize must be boolean")
    if type(days) is not int or not 1 <= days <= 30:
        raise data.CanvasLookupError("days must be an integer from 1 to 30")
    try:
        zone = data.CENTRAL if timezone is None else ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise data.CanvasLookupError(
            "Use an IANA timezone such as America/Chicago"
        ) from None
    now = now.astimezone(dt.UTC)
    today = now.astimezone(zone).date()
    end = dt.datetime.combine(
        today + dt.timedelta(days=days), dt.time(), zone
    ).astimezone(dt.UTC)
    courses = (
        [data.find_course(snapshot, course)]
        if course
        else [
            c
            for c in snapshot["courses"]
            if data.is_academic(c) and not c.get("archived")
        ]
    )
    tasks, events, coverage = [], [], []
    for c in courses:
        if c.get("archived"):
            raise data.CanvasLookupError("Choose an active course for the briefing")
        cid = c["id"]
        missing = {
            a["id"]: a for a in snapshot.get("missing", []) if a.get("course_id") == cid
        }
        tasks.extend(_tasks(c, missing, now, end, zone))
        exams = data.exam_schedule(
            snapshot, now, str(cid), include_past=True, file_text=file_text
        )
        coverage.append(
            {
                "course": c.get("course_code"),
                "course_id": cid,
                "errors": c.get("errors", {}),
                "exam_sources": exams["coverage"][0]["searched"],
            }
        )
        # Calendar and assignment exams are represented directly so their IDs
        # survive and two events on the same day aren't collapsed.
        contexts = data.exam_contexts(exams["exams"])
        for event in c.get("calendar", []):
            context = contexts.get(("calendar", event["id"]), {})
            title = event.get("title") or ""
            sections = data.exam_sections(title) if data.EXAM.search(title) else []
            if sections and data.exam_applies_to_student(c, sections) is not True:
                continue
            start = data.parse_time(event.get("start_at"))
            stop = data.parse_time(event.get("end_at") or context.get("end_at"))
            if not start or start >= end or (stop or start) <= now:
                continue
            events.append(
                {
                    **context,
                    "id": data.calendar_id(cid, event["id"]),
                    "event_id": data.calendar_id(cid, event["id"]),
                    "course": c.get("course_code"),
                    "kind": "exam"
                    if data.EXAM.search(event.get("title") or "")
                    else "event",
                    "title": event.get("title"),
                    "url": event.get("html_url") or context.get("url"),
                    "location": event.get("location_name") or context.get("location"),
                    "all_day": bool(event.get("all_day")),
                    "start_at": start.astimezone(zone).isoformat(),
                    "end_at": stop.astimezone(zone).isoformat() if stop else None,
                }
            )
        for exam in exams["exams"]:
            if (
                exam.get("applicable_sections")
                and exam.get("applies_to_student") is not True
            ):
                continue
            if exam["confidence"] == "canvas":
                # A Canvas assignment can have a closing time and a separate
                # sitting time inferred from the syllabus on the same day.
                if not exam["start_at"] or any(
                    s["kind"] == "calendar" for s in exam["sources"]
                ):
                    continue
                exam = {**exam, "confidence": "syllabus text"}
            start = data.parse_time(exam["start_at"])
            stop = data.parse_time(exam["end_at"])
            if start:
                if start >= end or (stop or start) <= now:
                    continue
            elif (
                not today.isoformat()
                <= exam["date"]
                < (today + dt.timedelta(days=days)).isoformat()
            ):
                continue
            events.append(
                {
                    "id": exam["event_id"],
                    **exam,
                    "sources": [exam["primary_source"]],
                    "date": start.astimezone(zone).date().isoformat()
                    if start
                    else exam["date"],
                    "start_at": start.astimezone(zone).isoformat() if start else None,
                    "end_at": stop.astimezone(zone).isoformat() if stop else None,
                }
            )
    events.sort(
        key=lambda e: (
            data.parse_time(e.get("start_at"))
            or dt.datetime.fromisoformat(e["date"])
            .replace(tzinfo=zone)
            .astimezone(dt.UTC)
        )
    )
    if prioritize:
        tasks += _exam_priorities(events, tasks, now, today, zone)
    else:
        for task in tasks:
            task.pop("action")
    return {
        "timezone": str(zone),
        "through": (today + dt.timedelta(days=days - 1)).isoformat(),
        "priorities" if prioritize else "tasks": sorted(tasks, key=_priority)
        if prioritize
        else tasks,
        "agenda": events,
        "conflicts": _conflicts(events),
        "coverage": coverage,
    }
