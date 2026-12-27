"""Push notifications for what Canvas itself does not send.

Canvas already notifies about grades, announcements, submission comments,
due date changes and new content, so those are deliberately absent. This
adds a morning digest of unsubmitted work due within 48 hours, work newly
marked missing, a course crossing a letter-grade cutoff, and exam reminders
seven days and one day ahead, exam dates included when only the syllabus
lists them.

Decisions (`plan`) are pure; `deliver` posts to ntfy and keeps undelivered
messages queued in notify.json for the next cycle.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import canvas_data as data

DIGEST_HOUR = 8
DIGEST_WINDOW = dt.timedelta(hours=48)
EXAM_REMINDERS = (7, 1)
LETTERS = (
    ("A", 93.0),
    ("AB", 88.0),
    ("B", 83.0),
    ("BC", 78.0),
    ("C", 70.0),
    ("D", 60.0),
)
MAX_QUEUE = 50


def scale(course: dict[str, Any]) -> list[tuple[str, float]]:
    """The course's own cutoffs from its syllabus, else the default scale."""
    stored = ((course.get("grading_policy") or {}).get("targets") or {}).get("value")
    if not stored:
        return list(LETTERS)
    return sorted(
        ((str(name), float(cutoff)) for name, cutoff in stored.items()),
        key=lambda band: band[1],
        reverse=True,
    )


def letter(score: float | None, bands: Any = LETTERS) -> str | None:
    if score is None:
        return None
    return next((name for name, cutoff in bands if score >= cutoff), "F")


def _local(moment: dt.datetime) -> dt.datetime:
    return moment.astimezone(data.CENTRAL)


def _when(value: str) -> str:
    local = _local(data.parse_time(value) or dt.datetime.now(dt.UTC))
    return local.strftime("%a %-I:%M %p")


def plan(
    snapshot: dict[str, Any],
    state: dict[str, Any],
    now: dt.datetime,
    exams: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Messages to send and the state to keep. The first run only records
    baselines for missing work and letters, so it does not replay history."""
    first = not state.get("initialized")
    messages: list[dict[str, Any]] = []
    courses = [
        c
        for c in snapshot.get("courses", [])
        if data.is_academic(c) and not c.get("archived")
    ]
    local = _local(now)

    today = local.date().isoformat()
    if local.hour >= DIGEST_HOUR and state.get("digest_date") != today:
        due = []
        for c in courses:
            for _, a in data._assignments(c):
                when = data.parse_time(a.get("due_at"))
                status = data.work_status(a, now)
                # Work outside Canvas stays in the digest: Canvas cannot see
                # whether it is done, so hiding it would hide real deadlines.
                if (
                    when
                    and now <= when <= now + DIGEST_WINDOW
                    and status["requires_student_action"] is not False
                    and status["completion"] != "done"
                ):
                    due.append((when, c, a, status))
        if due:
            lines = []
            for _, c, a, status in sorted(due, key=lambda item: item[0]):
                where = ""
                if status["completion"] == "unknown":
                    platform = status["submission_platform"] or "outside Canvas"
                    where = f" ({platform}; check it is done)"
                lines.append(
                    f"{_when(a['due_at'])} · {data.short_code(c)} · {a['name']}{where}"
                )
            messages.append(
                {
                    "title": f"{len(due)} due in the next 48 hours",
                    "message": "\n".join(lines),
                    "tags": "books",
                    "priority": "default",
                }
            )
        state["digest_date"] = today

    seen_missing = set(state.get("missing", []))
    by_id = {c["id"]: c for c in courses}
    current_missing = []
    for item in snapshot.get("missing", []):
        current_missing.append(item.get("id"))
        course = by_id.get(item.get("course_id"))
        if first or item.get("id") in seen_missing or course is None:
            continue
        messages.append(
            {
                "title": f"Missing: {item.get('name')}",
                "message": f"{data.short_code(course)} marked it missing (was due {_when(item['due_at']) if item.get('due_at') else 'earlier'}).",
                "tags": "warning",
                "priority": "high",
                "click": item.get("html_url"),
            }
        )
    state["missing"] = current_missing

    bands = dict(state.get("bands", {}))
    for c in courses:
        score = (c.get("score") or {}).get("current_score")
        cutoffs = scale(c)
        now_letter = letter(score, cutoffs)
        before = bands.get(str(c["id"]))
        rank = [name for name, _ in cutoffs] + ["F"]
        if now_letter is None:
            continue
        if not first and before in rank and before != now_letter:
            down = rank.index(now_letter) > rank.index(before)
            messages.append(
                {
                    "title": f"{data.short_code(c)}: {before} -> {now_letter}",
                    "message": f"Current score is {score:.2f}% ({'below' if down else 'above'} the {now_letter if not down else before} cutoff).",
                    "tags": "chart_with_downwards_trend"
                    if down
                    else "chart_with_upwards_trend",
                    "priority": "default",
                }
            )
        bands[str(c["id"])] = now_letter
    state["bands"] = bands

    sent = set(state.get("exam_sent", []))
    for exam in exams:
        if exam.get("kind") == "makeup exam" and data.MAKEUP.search(exam["title"]):
            continue  # judged by its own title: nearby words only suggest a makeup
        if (
            exam.get("applicable_sections")
            and exam.get("applies_to_student") is not True
        ):
            continue
        days = (dt.date.fromisoformat(exam["date"]) - local.date()).days
        for ahead in EXAM_REMINDERS:
            key = f"{exam['course']}|{exam['date']}|{ahead}"
            if 0 <= days <= ahead and key not in sent:
                sent.add(key)
                if ahead == EXAM_REMINDERS[0] and days <= EXAM_REMINDERS[1]:
                    continue  # the closer reminder covers it
                when = (
                    "tomorrow"
                    if days == 1
                    else "today"
                    if days == 0
                    else f"in {days} days"
                )
                source = (
                    ""
                    if exam["confidence"] == "canvas"
                    else " (date from the syllabus; confirm it)"
                )
                time = f" at {exam['time']}" if exam.get("time") else ""
                messages.append(
                    {
                        "title": f"{exam['course_short']} exam {when}",
                        "message": f"{exam['date']}{time}: {exam['title'][:160]}{source}",
                        "tags": "pencil",
                        "priority": "high" if days <= 1 else "default",
                        "click": exam.get("url"),
                    }
                )
    state["exam_sent"] = sorted(sent)
    state["initialized"] = True
    return messages, state


def header_text(text: str) -> str:
    """HTTP headers are Latin-1; ntfy decodes RFC 2047 for anything else."""
    if text.isascii():
        return text
    return f"=?UTF-8?B?{base64.b64encode(text.encode()).decode()}?="


def publish(url: str, token: str, message: dict[str, Any], timeout: float = 15) -> None:
    headers = {
        "Authorization": f"Bearer {token}",
        "Title": header_text(message["title"]),
        "Tags": message.get("tags", ""),
        "Priority": message.get("priority", "default"),
    }
    if message.get("click"):
        headers["Click"] = message["click"]
    request = urllib.request.Request(
        url, data=message["message"].encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read(4096)


def deliver(
    state: dict[str, Any], messages: list[dict[str, Any]], url: str, token: str
) -> int:
    """Send queued then new messages in order; keep what fails for next time."""
    queue = (state.get("pending", []) + messages)[-MAX_QUEUE:]
    sent = 0
    while queue:
        try:
            publish(url, token, queue[0])
        except (OSError, urllib.error.URLError, ValueError) as error:
            print(f"ntfy delivery failed ({error}); {len(queue)} queued", flush=True)
            break
        queue.pop(0)
        sent += 1
    state["pending"] = queue
    return sent


def run(
    data_dir: Path,
    snapshot: dict[str, Any],
    now: dt.datetime,
    url: str,
    token_file: Path,
) -> int:
    if not url:
        return 0  # notifications not configured
    try:
        token = token_file.read_text().strip()
    except FileNotFoundError:
        return 0
    path = data_dir / "notify.json"
    try:
        state = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        state = {}
    exams = data.exam_schedule(
        snapshot, now, file_text=data.file_text_loader(data_dir)
    )["exams"]
    for exam in exams:
        course = next(
            (
                c
                for c in snapshot.get("courses", [])
                if c.get("course_code") == exam["course"]
            ),
            None,
        )
        exam["course_short"] = data.short_code(course) if course else exam["course"]
    messages, state = plan(snapshot, state, now, exams)
    sent = deliver(state, messages, url, token)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps(state, sort_keys=True))
    temporary.replace(path)
    return sent
