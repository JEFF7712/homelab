"""Canvas cache worker: pull read-only data on a schedule, serve metrics.

    python canvas_sync.py serve   # loop forever, metrics on CANVAS_METRICS_PORT
    python canvas_sync.py once    # one sync, then exit
    python canvas_sync.py transcribe [N]  # one pass of vision transcription

The token is re-read from the mounted Secret every cycle, so rotating it
needs no restart. A rejected token keeps the last snapshot and only
flips the token metrics; Alertmanager tells the operator to rotate.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import canvas_data as data
import canvas_kaltura
import canvas_notify
import canvas_pdf
import canvas_policy
import canvas_semantic as semantic_index
import canvas_vision
import canvas_youtube
from canvas_client import CanvasAuthError, CanvasClient, CanvasHTTPError
from canvas_data import (
    SCHEMA,
    VERSION,
    html_to_text,
    linked_file_ids,
    linked_page_slugs,
    parse_time,
)

ASSIGNMENT_KEYS = (
    "id",
    "name",
    "due_at",
    "lock_at",
    "unlock_at",
    "points_possible",
    "html_url",
    "description",
    "submission_types",
    "omit_from_final_grade",
    "published",
    "allowed_attempts",
    "rubric",
    "created_at",
    "updated_at",
)
SUBMISSION_KEYS = (
    "score",
    "attempt",
    "grade",
    "submitted_at",
    "graded_at",
    "workflow_state",
    "excused",
    "missing",
    "late",
)
SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")
# Files reached through a module item or a link rather than the Files tab.
LINKED = {"module", "linked"}
MAX_TEXT_PAGES = 400
# Pages reached only through links, fetched per course per sync.
MAX_LINKED_PAGES = 200
MAX_PAGE_CHARS = 20_000


def extract_text(path: Path, content_type: str, deps: Path) -> list[str]:
    """Text per page for PDFs; a single page for plain text and HTML."""
    if content_type == "application/pdf":
        reader = canvas_pdf.load(deps, "pypdf").PdfReader(str(path))
        return [
            (page.extract_text() or "")[:MAX_PAGE_CHARS]
            for page in reader.pages[:MAX_TEXT_PAGES]
        ]
    text = path.read_text(errors="replace")
    if "html" in content_type:
        text = html_to_text(text)
    return [text[: MAX_PAGE_CHARS * 10]]


def extractable(entry: dict[str, Any]) -> bool:
    content_type = entry.get("content_type") or ""
    return bool(entry.get("local_path")) and (
        content_type == "application/pdf" or content_type.startswith("text/")
    )


def env(name: str, default: str) -> str:
    return os.environ.get(name, default)


class Config:
    def __init__(self) -> None:
        self.base_url = env("CANVAS_BASE_URL", "https://canvas.wisc.edu")
        self.credentials = Path(env("CANVAS_CREDENTIALS", "/credentials"))
        self.data = Path(env("CANVAS_DATA", "/data"))
        self.interval = int(env("CANVAS_SYNC_INTERVAL", "1800"))
        self.max_file_bytes = int(env("CANVAS_MAX_FILE_MB", "50")) * 2**20
        self.cache_submissions = env("CANVAS_CACHE_SUBMISSIONS", "0") == "1"
        self.files_budget = int(env("CANVAS_FILES_BUDGET_GB", "8")) * 2**30
        self.metrics_port = int(env("CANVAS_METRICS_PORT", "9464"))
        self.announcement_days = int(env("CANVAS_ANNOUNCEMENT_DAYS", "120"))
        self.deps = Path(env("CANVAS_DEPS", "/deps"))
        # Notifications are opt-in: an ntfy topic URL and a token file.
        self.ntfy_url = env("CANVAS_NTFY_URL", "")
        self.ntfy_token = Path(env("CANVAS_NTFY_TOKEN_FILE", "/ntfy/token"))
        self.model = Path(env("CANVAS_MODEL", "/data/models/potion-base-8M"))
        # Kaltura partner for MediaSpace links, which do not name one
        # (UW-Madison's); empty skips captions for those links.
        self.kaltura_partner = env("CANVAS_KALTURA_PARTNER", "1660902")
        self.lti_video_map = Path(
            env("CANVAS_LTI_VIDEO_MAP", str(self.data / "lti-videos.json"))
        )
        # Local (emptyDir) so the serve loop and a manual `once` share it.
        self.lock = Path(env("CANVAS_LOCK", "/tmp/canvas-sync.lock"))


def read_token(credentials: Path) -> str | None:
    try:
        token = (credentials / "token").read_text().strip()
    except FileNotFoundError:
        return None
    return token or None


def read_expiry(credentials: Path) -> float | None:
    """Expiry date entered at rotation (YYYY-MM-DD), as a UTC timestamp."""
    try:
        text = (credentials / "expires").read_text().strip()
    except FileNotFoundError:
        return None
    try:
        day = dt.date.fromisoformat(text)
    except ValueError:
        return None
    return dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp()


def pick(item: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: item.get(key) for key in keys if key in item}


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, separators=(",", ":"), sort_keys=True))
    temporary.replace(path)


def _section(course: dict[str, Any], name: str, fetch: Any) -> Any:
    """Run one per-course fetch; a 403/404 (tab hidden) is recorded, not fatal."""
    try:
        return fetch()
    except CanvasHTTPError as error:
        course.setdefault("errors", {})[name] = f"HTTP {error.status}"
        return None


MAX_DISCUSSION_ENTRIES = 300


def _thread(view: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a discussion view's nested replies, keeping parent ids."""
    names = {p.get("id"): p.get("display_name") for p in view.get("participants") or []}
    entries: list[dict[str, Any]] = []
    pending = [(item, None) for item in view.get("view") or []]
    while pending and len(entries) < MAX_DISCUSSION_ENTRIES:
        item, parent = pending.pop(0)
        if item.get("deleted"):
            continue
        entries.append(
            {
                "id": item.get("id"),
                "parent_id": parent,
                "author": names.get(item.get("user_id")),
                "created_at": item.get("created_at"),
                "message": item.get("message"),
            }
        )
        # Replies come right after their parent, as Canvas shows them.
        pending[:0] = [(reply, item.get("id")) for reply in item.get("replies") or []]
    return entries


def _score(raw: dict[str, Any]) -> dict[str, Any] | None:
    for enrollment in raw.get("enrollments") or []:
        if enrollment.get("type") in {"student", "StudentEnrollment"}:
            return {
                "current_score": enrollment.get("computed_current_score"),
                "final_score": enrollment.get("computed_final_score"),
                "current_grade": enrollment.get("computed_current_grade"),
                "final_grade": enrollment.get("computed_final_grade"),
            }
    return None


def _tracked(course: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Only instructor-defined fields. Never retain personal submission data here."""
    fields = (
        "name",
        "due_at",
        "lock_at",
        "unlock_at",
        "points_possible",
        "allowed_attempts",
    )
    result = {}
    for group in course.get("assignment_groups", []):
        for a in group["assignments"]:
            if "id" not in a:
                continue
            row = pick(a, fields)
            if "description" in a:
                row["instructions"] = html_to_text(a["description"])
            if "rubric" in a:
                row["rubric"] = json.dumps(
                    a["rubric"] or [], sort_keys=True, ensure_ascii=False
                )
            result[str(a["id"])] = row
    return result


def _diff_text(before: str, after: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bound history size. Show context around the first changed character."""
    offset = next(
        (i for i, (a, b) in enumerate(zip(before, after)) if a != b),
        min(len(before), len(after)),
    )
    start = max(0, offset - 120)

    def snippet(value: str) -> dict[str, Any]:
        return {
            "excerpt": value[start : start + 480],
            "start": start,
            "length": len(value),
        }

    return snippet(before), snippet(after)


def record_history(
    course: dict[str, Any], old: dict[str, Any], now: dt.datetime
) -> None:
    cutoff = now - dt.timedelta(days=120)
    for kind in ("deadline_changes", "assignment_history"):
        course[kind] = [
            e for e in old.get(kind, []) if dt.datetime.fromisoformat(e["at"]) >= cutoff
        ]
    baseline = old.get("assignment_baseline")
    if baseline is None:
        baseline = _tracked(old)
        for key, due in old.get("deadline_baseline", {}).items():
            baseline.setdefault(key, {})["due_at"] = due
    if "assignments" in course.get("errors", {}):
        course["assignment_baseline"] = baseline
        return
    current = _tracked(course)
    for group in course["assignment_groups"]:
        for a in group["assignments"]:
            key = str(a.get("id"))
            if key not in baseline:
                continue
            previous = baseline[key]
            for field, after in current[key].items():
                if field not in previous:
                    continue
                before = previous[field]
                if before == after or (
                    field.endswith("_at") and parse_time(before) == parse_time(after)
                ):
                    continue
                common = {"at": now.isoformat(), "url": a.get("html_url")}
                if field == "due_at":
                    course["deadline_changes"].append(
                        {
                            **common,
                            "assignment_id": a["id"],
                            "title": a["name"],
                            "previous_due_at": before,
                            "due_at": after,
                        }
                    )
                    continue
                if field in {"instructions", "rubric", "name"}:
                    before, after = _diff_text(before or "", after or "")
                course["assignment_history"].append(
                    {
                        **common,
                        "id": a["id"],
                        "name": a["name"],
                        "field": field,
                        "before": before,
                        "after": after,
                    }
                )


class Syncer:
    def __init__(
        self,
        client: CanvasClient,
        config: Config,
        now: dt.datetime,
        captions: canvas_kaltura.Captions | None = None,
        youtube: canvas_youtube.Captions | None = None,
    ) -> None:
        self.client = client
        self.config = config
        self.now = now
        self.captions = captions
        self.youtube = youtube
        self.file_bytes = 0
        self.downloads = 0
        self.extracted = 0
        self.lti_denied: dict[int, int] = {}
        try:
            self.lti_mapping = json.loads(config.lti_video_map.read_text())
        except FileNotFoundError:
            self.lti_mapping = {}
        except (OSError, ValueError) as error:
            print(f"Could not load LTI video mappings: {error}", flush=True)
            self.lti_mapping = {}
        if not isinstance(self.lti_mapping, dict):
            self.lti_mapping = {}

    def run(self, previous: dict[str, Any] | None) -> dict[str, Any]:
        profile = self.client.get("/users/self/profile")
        if previous and (
            previous.get("base_url", self.config.base_url).rstrip("/")
            != self.config.base_url.rstrip("/")
            or previous.get("profile", {}).get("id", profile["id"]) != profile["id"]
        ):
            raise ValueError(
                "Canvas account or site changed. Use a separate data directory."
            )
        old = {c["id"]: c for c in (previous or {}).get("courses", [])}
        account: dict[str, Any] = {}
        enrolled: dict[int, set[int]] = {}
        user_id = profile.get("id")
        if user_id is not None:
            enrollments = _section(
                account,
                "enrollments",
                lambda: list(
                    self.client.paginate(
                        f"/users/{user_id}/enrollments",
                        {"type[]": "StudentEnrollment", "state[]": "active"},
                    )
                ),
            )
            for enrollment in enrollments or []:
                if enrollment.get("course_id") and enrollment.get("course_section_id"):
                    enrolled.setdefault(enrollment["course_id"], set()).add(
                        enrollment["course_section_id"]
                    )
        courses = []
        for raw in self.client.paginate(
            "/courses",
            {
                "enrollment_state": "active",
                "include[]": ["total_scores", "syllabus_body", "term"],
            },
        ):
            if raw.get("access_restricted_by_date") or not raw.get("name"):
                continue
            course = self.course(raw, old.get(raw["id"]))
            course_id = raw["id"]
            record_history(course, old.get(course_id) or {}, self.now)
            section_ids = enrolled.get(course_id)
            if section_ids:
                course["student_section_ids"] = sorted(section_ids)
                sections = _section(
                    course,
                    "sections",
                    lambda course_id=course_id: list(
                        self.client.paginate(f"/courses/{course_id}/sections")
                    ),
                )
                codes = {
                    section["id"]: data.section_code(section.get("name"))
                    for section in sections or []
                    if section.get("id") in section_ids
                }
                course["student_section_codes"] = sorted(
                    {code for code in codes.values() if code}
                )
                course["sections_complete"] = all(
                    codes.get(section_id) for section_id in section_ids
                )
            course["grading_policy_version"] = canvas_policy.POLICY_VERSION
            course["grading_policy"] = canvas_policy.extract(
                {"base_url": self.config.base_url},
                course,
                data.file_text_loader(self.config.data),
            )
            courses.append(course)
        current = {c["id"] for c in courses}
        # Courses leave the active list when a term ends; keep their last
        # copy so the archive outlives Canvas access.
        for course_id, course in old.items():
            if course_id not in current:
                courses.append({**course, "archived": True})
        missing = [
            pick(
                item,
                ("id", "name", "due_at", "points_possible", "html_url", "course_id"),
            )
            for item in self.client.paginate("/users/self/missing_submissions")
        ]
        return {
            "schema": SCHEMA,
            "version": VERSION,
            "base_url": self.config.base_url,
            "synced_at": self.now.isoformat(),
            "profile": pick(profile, ("id", "name", "short_name", "primary_email")),
            "courses": courses,
            "missing": missing,
            "todo": self.todo(account),
            "activity": self.activity(account),
            "inbox": self.inbox(account, (previous or {}).get("inbox", [])),
            "errors": account.get("errors", {}),
        }

    def todo(self, account: dict[str, Any]) -> list[dict[str, Any]]:
        """Canvas's own To Do list (submissions and peer reviews it expects)."""
        items = _section(
            account,
            "todo",
            lambda: list(self.client.paginate("/users/self/todo", limit=100)),
        )
        rows = []
        for item in items or []:
            assignment = item.get("assignment") or item.get("quiz") or {}
            rows.append(
                {
                    "type": item.get("type"),
                    "course_id": item.get("course_id"),
                    "name": assignment.get("name") or assignment.get("title"),
                    "due_at": assignment.get("due_at"),
                    "points_possible": assignment.get("points_possible"),
                    "html_url": item.get("html_url") or assignment.get("html_url"),
                }
            )
        return rows

    def activity(self, account: dict[str, Any]) -> list[dict[str, Any]]:
        """The recent activity stream: grades, comments, replies, messages."""
        items = _section(
            account,
            "activity",
            lambda: list(
                self.client.paginate("/users/self/activity_stream", limit=100)
            ),
        )
        return [
            pick(
                item,
                (
                    "id",
                    "type",
                    "title",
                    "message",
                    "created_at",
                    "updated_at",
                    "course_id",
                    "html_url",
                    "read_state",
                ),
            )
            for item in items or []
        ]

    def inbox(
        self, account: dict[str, Any], old: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Recent conversations with their messages, never marked as read.

        Listing does not change read state; each conversation is fetched with
        auto_mark_as_read=false, and only when its last message is new.
        """
        listed = _section(
            account,
            "inbox",
            lambda: list(
                self.client.paginate("/conversations", {"scope": "inbox"}, limit=50)
            ),
        )
        if listed is None:
            return old
        cached = {c["id"]: c for c in old}
        conversations = []
        for raw in listed:
            entry = {
                **pick(
                    raw,
                    (
                        "id",
                        "subject",
                        "last_message_at",
                        "message_count",
                        "workflow_state",
                        "context_name",
                    ),
                ),
                "participants": [p.get("name") for p in raw.get("participants") or []],
            }
            previous = cached.get(raw["id"])
            if (
                previous
                and previous.get("messages")
                and previous.get("last_message_at") == raw.get("last_message_at")
            ):
                entry["messages"] = previous["messages"]
            else:
                full = _section(
                    account,
                    f"conversation {raw['id']}",
                    lambda cid=raw["id"]: self.client.get(
                        f"/conversations/{cid}", {"auto_mark_as_read": "false"}
                    ),
                )
                if full is None and previous:
                    # Keep the old thread under its old stamp so the next sync retries.
                    entry["last_message_at"] = previous.get("last_message_at")
                    entry["messages"] = previous.get("messages", [])
                    conversations.append(entry)
                    continue
                names = {
                    p.get("id"): p.get("name")
                    for p in (full or {}).get("participants") or []
                }
                entry["messages"] = [
                    {
                        "author": names.get(m.get("author_id")),
                        "created_at": m.get("created_at"),
                        "body": m.get("body"),
                    }
                    for m in (full or {}).get("messages") or []
                ][:50]
            conversations.append(entry)
        return conversations

    def course(self, raw: dict[str, Any], old: dict[str, Any] | None) -> dict[str, Any]:
        course_id = raw["id"]
        course: dict[str, Any] = {
            "id": course_id,
            "name": raw["name"],
            "course_code": raw.get("course_code"),
            "term": (raw.get("term") or {}).get("name"),
            "start_at": raw.get("start_at"),
            "end_at": raw.get("end_at"),
            "apply_group_weights": bool(raw.get("apply_assignment_group_weights")),
            "syllabus_html": raw.get("syllabus_body"),
            "score": _score(raw),
            "inaccessible_files": {},
        }
        base = f"/courses/{course_id}"
        groups = _section(
            course,
            "assignments",
            lambda: list(
                self.client.paginate(
                    f"{base}/assignment_groups",
                    {"include[]": ["assignments", "submission"]},
                )
            ),
        )
        course["assignments_synced_at"] = (
            self.now.isoformat()
            if groups is not None
            else (old or {}).get("assignments_synced_at")
        )
        course["assignment_groups"] = (
            [
                {
                    **pick(group, ("id", "name", "group_weight", "position")),
                    "rules": group.get("rules") or {},
                    "assignments": [
                        {
                            **pick(a, ASSIGNMENT_KEYS),
                            "submission": pick(
                                a.get("submission") or {}, SUBMISSION_KEYS
                            ),
                        }
                        for a in group.get("assignments") or []
                    ],
                }
                for group in groups or []
            ]
            if groups is not None
            else (old or {}).get("assignment_groups", [])
        )
        modules = _section(
            course,
            "modules",
            lambda: list(
                self.client.paginate(f"{base}/modules", {"include[]": "items"})
            ),
        )
        course["modules"] = [
            {
                **pick(m, ("id", "name", "position", "unlock_at")),
                "items": [
                    pick(
                        i,
                        (
                            "title",
                            "type",
                            "page_url",
                            "content_id",
                            "html_url",
                            "external_url",
                        ),
                    )
                    for i in m.get("items") or []
                ],
            }
            for m in modules or []
        ]
        course["pages"] = self.pages(course, base, (old or {}).get("pages", []))
        start = self.now - dt.timedelta(days=self.config.announcement_days)
        announcements = _section(
            course,
            "announcements",
            lambda: list(
                self.client.paginate(
                    "/announcements",
                    {
                        "context_codes[]": f"course_{course_id}",
                        "start_date": start.date().isoformat(),
                    },
                )
            ),
        )
        course["announcements"] = [
            {
                **pick(a, ("id", "title", "posted_at", "message", "html_url")),
                "author": (a.get("author") or {}).get("display_name"),
            }
            for a in announcements or []
        ]
        front = _section(
            course, "front page", lambda: self.client.get(f"{base}/front_page")
        )
        course["front_page"] = (
            pick(front, ("url", "title", "updated_at", "body")) if front else None
        )
        course["navigation"] = self.navigation(course, base, old or {})
        course["files"] = self.files(course, base, (old or {}).get("files", []))
        self.module_items(course, base, old or {})
        self.linked_pages(course, base, old or {})
        self.linked_files(course, base, old or {})
        course["videos"] = self.videos(course)
        for entry in course["files"]:
            self.ensure_text(entry)
        course["calendar"] = self.calendar(course, course_id)
        self.feedback(course, base)
        course["discussions"] = self.discussions(
            course, base, (old or {}).get("discussions", [])
        )
        course["quizzes"] = self.quizzes(course, base)
        staff = _section(
            course,
            "staff",
            lambda: list(
                self.client.paginate(
                    f"{base}/users",
                    {
                        "enrollment_type[]": ["teacher", "ta"],
                        "include[]": ["email", "enrollments"],
                    },
                )
            ),
        )
        course["staff"] = [
            {
                "name": person.get("name"),
                "email": person.get("email"),
                "role": sorted(
                    {
                        e.get("type")
                        for e in person.get("enrollments") or []
                        if e.get("type")
                    }
                ),
            }
            for person in staff or []
        ]
        return course

    def calendar(self, course: dict[str, Any], course_id: int) -> list[dict[str, Any]]:
        """Course calendar events (exams, review sessions) for the term."""
        start = self.now - dt.timedelta(days=self.config.announcement_days)
        events = _section(
            course,
            "calendar",
            lambda: list(
                self.client.paginate(
                    "/calendar_events",
                    {
                        "type": "event",
                        "context_codes[]": f"course_{course_id}",
                        "start_date": start.date().isoformat(),
                        "end_date": (self.now + dt.timedelta(days=200))
                        .date()
                        .isoformat(),
                    },
                )
            ),
        )
        return [
            pick(
                e,
                (
                    "id",
                    "title",
                    "start_at",
                    "end_at",
                    "all_day",
                    "location_name",
                    "description",
                    "html_url",
                ),
            )
            for e in events or []
        ]

    def discussions(
        self, course: dict[str, Any], base: str, old: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Discussion topics and their reply threads, refetched only when a
        topic has a new reply. The view endpoint does not mark entries read."""
        topics = _section(
            course,
            "discussions",
            lambda: list(
                self.client.paginate(
                    f"{base}/discussion_topics",
                    {"order_by": "recent_activity"},
                    limit=100,
                )
            ),
        )
        if topics is None:
            return old
        cached = {t["id"]: t for t in old}
        out = []
        for raw in topics:
            entry = {
                **pick(
                    raw,
                    (
                        "id",
                        "title",
                        "message",
                        "posted_at",
                        "last_reply_at",
                        "html_url",
                        "locked",
                        "discussion_subentry_count",
                    ),
                ),
                "author": (raw.get("author") or {}).get("display_name"),
            }
            previous = cached.get(raw["id"])
            if (
                previous
                and previous.get("last_reply_at") == raw.get("last_reply_at")
                and "entries" in previous
            ):
                entry["entries"] = previous["entries"]
            else:
                view = _section(
                    course,
                    f"discussion {raw['id']}",
                    lambda tid=raw["id"]: self.client.get(
                        f"{base}/discussion_topics/{tid}/view"
                    ),
                )
                if view is not None:
                    entry["entries"] = _thread(view)
                elif previous:
                    # Keep the old thread under its old stamp so the next sync retries.
                    entry["last_reply_at"] = previous.get("last_reply_at")
                    if "entries" in previous:
                        entry["entries"] = previous["entries"]
            out.append(entry)
        return out

    def quizzes(self, course: dict[str, Any], base: str) -> list[dict[str, Any]]:
        """Classic quizzes with attempts used and remaining. New Quizzes are
        assignments in Canvas and appear with the other assignments."""
        listed = _section(
            course,
            "quizzes",
            lambda: list(self.client.paginate(f"{base}/quizzes", limit=200)),
        )
        out = []
        for raw in listed or []:
            entry = pick(
                raw,
                (
                    "id",
                    "title",
                    "due_at",
                    "unlock_at",
                    "lock_at",
                    "allowed_attempts",
                    "time_limit",
                    "points_possible",
                    "question_count",
                    "quiz_type",
                    "html_url",
                    "published",
                ),
            )
            mine = _section(
                course,
                f"quiz {raw['id']} attempts",
                lambda qid=raw["id"]: self.client.get(
                    f"{base}/quizzes/{qid}/submission"
                ),
            )
            submissions = (mine or {}).get("quiz_submissions") or []
            if submissions:
                latest = submissions[0]
                entry["attempts_used"] = latest.get("attempt")
                entry["kept_score"] = latest.get("kept_score")
                entry["workflow_state"] = latest.get("workflow_state")
            out.append(entry)
        return out

    def submission_attachment(
        self, course: dict[str, Any], raw: dict[str, Any], source: str
    ) -> dict[str, Any]:
        """Only cache PDFs linked by the scoped self-submissions response."""
        meta = {
            **pick(raw, ("id", "display_name", "size", "content-type")),
            "source": source,
            "cached": False,
        }
        file_id = raw.get("id")
        if (
            not self.config.cache_submissions
            or type(file_id) is not int
            or file_id <= 0
            or raw.get("locked_for_user")
            or raw.get("content-type") != "application/pdf"
        ):
            return meta
        url = raw.get("url") or ""
        path = url.partition("?")[0]
        if path not in {
            f"{self.client.base}/files/{file_id}/download",
            f"{self.client.base}/courses/{course['id']}/files/{file_id}/download",
        }:
            return meta
        files = course.setdefault("submission_files", [])
        if not any(f["id"] == file_id for f in files):
            try:
                cached = self.cached_file(course["id"], raw, None, private=True)
            except (CanvasAuthError, OSError, ValueError):
                # Signed URLs must never be logged, including in exceptions.
                return meta
            if not cached:
                return meta
            files.append(
                {
                    **pick(raw, ("id", "display_name", "size", "updated_at")),
                    **cached,
                    "content_type": "application/pdf",
                    "private_submission": True,
                }
            )
        meta["cached"] = True
        return meta

    def feedback(self, course: dict[str, Any], base: str) -> None:
        """Attach submission comments and rubric scores to each assignment."""
        submissions = _section(
            course,
            "feedback",
            lambda: list(
                self.client.paginate(
                    f"{base}/students/submissions",
                    {
                        "student_ids[]": "self",
                        "include[]": ["submission_comments", "rubric_assessment"],
                    },
                )
            ),
        )
        by_assignment = {s.get("assignment_id"): s for s in submissions or []}
        for group in course["assignment_groups"]:
            for assignment in group["assignments"]:
                submission = by_assignment.get(assignment.get("id"))
                if not submission:
                    continue
                # Never persist signed attachment URLs or promote private submissions to course files.
                attachments = [
                    self.submission_attachment(course, f, "submission")
                    for f in submission.get("attachments") or []
                ]
                for comment in submission.get("submission_comments") or []:
                    attachments.extend(
                        self.submission_attachment(course, f, "comment")
                        for f in comment.get("attachments") or []
                    )
                if attachments:
                    assignment["submission_attachments"] = attachments
                comments = [
                    {
                        "author": c.get("author_name"),
                        "comment": c.get("comment"),
                        "created_at": c.get("created_at"),
                    }
                    for c in submission.get("submission_comments") or []
                ]
                rubric = submission.get("rubric_assessment") or {}
                if comments or rubric:
                    assignment["feedback"] = {"comments": comments, "rubric": rubric}

    def pages(
        self, course: dict[str, Any], base: str, old: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        listed = _section(
            course,
            "pages",
            lambda: list(self.client.paginate(f"{base}/pages", limit=300)),
        )
        if listed is None:
            # Pages tab hidden: module-linked pages are refetched below.
            return [p for p in old if p.get("source") not in LINKED]
        bodies = {p["url"]: p for p in old if p.get("body") is not None}
        pages = []
        for page in listed:
            if page.get("locked_for_user"):
                continue
            entry = pick(page, ("url", "title", "updated_at"))
            cached = bodies.get(page["url"])
            if cached and cached.get("updated_at") == page.get("updated_at"):
                entry["body"] = cached["body"]
            else:
                full = _section(
                    course,
                    f"page:{page['url']}",
                    lambda url=page["url"]: self.client.get(f"{base}/pages/{url}"),
                )
                entry["body"] = (full or {}).get("body")
            pages.append(entry)
        return pages

    def files(
        self, course: dict[str, Any], base: str, old: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        listed = _section(
            course, "files", lambda: list(self.client.paginate(f"{base}/files"))
        )
        previous = {f["id"]: f for f in old}
        if listed is None:
            return [f for f in old if f.get("source") not in LINKED]
        folders: dict[int, str] = {}
        folder_list = _section(
            course, "folders", lambda: list(self.client.paginate(f"{base}/folders"))
        )
        for folder in folder_list or []:
            folders[folder["id"]] = folder.get("full_name") or ""
        files = []
        for raw in listed:
            entry = {
                **pick(
                    raw, ("id", "display_name", "content-type", "size", "updated_at")
                ),
                "folder": folders.get(raw.get("folder_id"), ""),
            }
            entry["content_type"] = entry.pop("content-type", None)
            entry.update(
                self.cached_file(course["id"], raw, previous.get(raw["id"]))
                or {"local_path": None}
            )
            files.append(entry)
        # Files removed from Canvas keep their cached copy.
        current = {f["id"] for f in files}
        files += [
            f
            for f in old
            if f["id"] not in current
            and f.get("local_path")
            and f.get("source") not in LINKED
        ]
        return files

    def module_items(
        self, course: dict[str, Any], base: str, old: dict[str, Any]
    ) -> None:
        """Fetch pages and files that modules link to but the tab lists hide.

        Instructors often hide the Files and Pages tabs while linking the
        same items from modules, where students can still open them.
        """
        page_urls = {p["url"] for p in course["pages"]}
        file_ids = {f["id"] for f in course["files"]}
        old_files = {f["id"]: f for f in old.get("files", [])}
        refused = 0
        for module in course["modules"]:
            for item in module["items"]:
                if item.get("type") == "Page" and item.get("page_url") not in page_urls:
                    url = item["page_url"]
                    try:
                        page = self.client.get(f"{base}/pages/{url}")
                    except CanvasHTTPError:
                        refused += 1
                        continue
                    page_urls.add(url)
                    course["pages"].append(
                        {
                            **pick(page, ("url", "title", "updated_at", "body")),
                            "source": "module",
                        }
                    )
                elif (
                    item.get("type") == "File"
                    and item.get("content_id") not in file_ids
                ):
                    file_id = item["content_id"]
                    try:
                        raw = self.client.get(f"{base}/files/{file_id}")
                    except CanvasHTTPError as error:
                        refused += 1
                        course.setdefault("inaccessible_files", {})[str(file_id)] = (
                            error.status
                        )
                        continue
                    file_ids.add(file_id)
                    entry = {
                        **pick(raw, ("id", "display_name", "size", "updated_at")),
                        "content_type": raw.get("content-type"),
                        "folder": f"module: {module.get('name')}",
                        "source": "module",
                    }
                    entry.update(
                        self.cached_file(course["id"], raw, old_files.get(file_id))
                        or {"local_path": None}
                    )
                    course["files"].append(entry)
        # A module file that became unreachable keeps its cached copy.
        course["files"] += [
            f
            for f in old.get("files", [])
            if f.get("source") == "module"
            and f["id"] not in file_ids
            and f.get("local_path")
        ]
        if refused:
            course.setdefault("errors", {})["module items"] = (
                f"{refused} not accessible"
            )

    def navigation(
        self, course: dict[str, Any], base: str, old: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Sidebar tabs that redirect to a URL, such as "Policies and Grading".

        Courses hide the Pages tab and add Redirect Tool tabs that point at
        pages nothing else links to. The tool's custom url field is the target.
        """
        try:
            tabs = self.client.get(f"{base}/tabs")
        except CanvasHTTPError:
            return old.get("navigation", [])
        previous = {t.get("tab_id"): t for t in old.get("navigation", [])}
        out = []
        for tab in tabs or []:
            tab_id = str(tab.get("id") or "")
            if tab.get("type") != "external" or tab.get("hidden"):
                continue
            tool_id = tab_id.removeprefix("context_external_tool_")
            if not tool_id.isdigit():
                continue
            try:
                tool = self.client.get(f"{base}/external_tools/{tool_id}")
            except CanvasHTTPError:
                if tab_id in previous:
                    out.append(previous[tab_id])
                continue
            url = ((tool or {}).get("custom_fields") or {}).get("url")
            if isinstance(url, str) and url.startswith("https://"):
                out.append({"tab_id": tab_id, "label": tab.get("label"), "url": url})
        return out

    def linked_pages(
        self, course: dict[str, Any], base: str, old: dict[str, Any]
    ) -> None:
        """Fetch pages that other course text links to, following links in
        the pages found, when no listing or module includes them.

        With the Pages tab hidden and no modules, a course's home page
        linking "Lecture notes and recordings" is the only way in.
        """
        known = {p["url"].lower() for p in course["pages"]}
        front = (course.get("front_page") or {}).get("url")
        if front:
            known.add(front.lower())  # served by get_front_page
        previous = {
            p["url"].lower(): p
            for p in old.get("pages", [])
            if p.get("source") == "linked"
        }
        queue = [
            slug
            for _, markup, _ in data.course_markup(course)
            for slug in linked_page_slugs(markup, course["id"])
        ]
        refused = fetched = 0
        while queue and fetched < MAX_LINKED_PAGES:
            slug = queue.pop(0)
            if slug in known:
                continue
            known.add(slug)
            fetched += 1
            try:
                page = self.client.get(
                    f"{base}/pages/{urllib.parse.quote(slug, safe='')}"
                )
            except CanvasHTTPError as error:
                refused += 1
                if error.status >= 500 and slug in previous:
                    course["pages"].append(previous[slug])
                continue
            if page.get("locked_for_user") or page.get("body") is None:
                refused += 1
                continue
            entry = {
                **pick(page, ("url", "title", "updated_at", "body")),
                "source": "linked",
            }
            known.add((entry.get("url") or slug).lower())
            entry.setdefault("url", slug)
            course["pages"].append(entry)
            queue += linked_page_slugs(entry["body"], course["id"])
        problems = []
        if refused:
            problems.append(f"{refused} not accessible")
        if queue:
            problems.append(f"stopped after {MAX_LINKED_PAGES}")
        if problems:
            course.setdefault("errors", {})["linked pages"] = "; ".join(problems)

    def videos(self, course: dict[str, Any]) -> list[dict[str, Any]]:
        """Videos the course's text embeds or links, with caption status."""
        found: dict[str, dict[str, Any]] = {}
        lti: dict[str, dict[str, Any]] = {}
        for label, markup, slug in data.course_markup(course):
            for video in data.html_videos(markup):
                embed_id = video["video_id"] if video["provider"] == "lti" else None
                if embed_id:
                    if embed_id not in lti:
                        lti[embed_id] = self.lti_video(course["id"], video)
                    video = lti[embed_id]
                entry = found.setdefault(video["video_id"], {**video, "found_in": []})
                if embed_id and video["provider"] != "lti":
                    aliases = entry.setdefault("embed_ids", [])
                    if embed_id not in aliases:
                        aliases.append(embed_id)
                if video.get("label") and not entry.get("label"):
                    entry["label"] = video["label"]
                place = {"title": label, **({"page": slug} if slug else {})}
                if place not in entry["found_in"] and len(entry["found_in"]) < 5:
                    entry["found_in"].append(place)
        for video in found.values():
            if video["provider"] == "kaltura" and not video.get("partner"):
                video["partner"] = self.config.kaltura_partner or None
            if video["provider"] == "youtube":
                record = self.youtube.ensure(video) if self.youtube else None
            else:
                record = self.captions.ensure(video) if self.captions else None
            if record is None:
                continue
            for key in ("name", "duration", "created_at"):
                if record.get(key) is not None:
                    video[key] = record[key]
            if record.get("cues"):
                video["captions"] = {
                    "label": (record.get("caption") or {}).get("label"),
                    "cues": len(record["cues"]),
                }
            elif record.get("error"):
                video["captions_error"] = record["error"]
            else:
                video["captions_error"] = "no captions published"
        return list(found.values())

    def lti_video(self, course_id: int, video: dict[str, Any]) -> dict[str, Any]:
        uuid = video["video_id"].removeprefix("lti-")
        mappings = self.lti_mapping.get(str(course_id))
        url = mappings.get(uuid) if isinstance(mappings, dict) else None
        link: dict[str, Any] = {}
        if url is None:
            status = self.lti_denied.get(course_id)
            if status:
                return {
                    **video,
                    "captions_error": f"LTI metadata unavailable (HTTP {status})",
                }
            try:
                link = self.client.get(
                    f"/courses/{course_id}/lti_resource_links/lookup_uuid:{uuid}"
                )
            except CanvasHTTPError as error:
                if error.status == 403:
                    self.lti_denied[course_id] = error.status
                return {
                    **video,
                    "captions_error": f"LTI metadata unavailable (HTTP {error.status})",
                }
            url = link.get("url")
        direct = None
        if isinstance(url, str):
            try:
                parts = urllib.parse.urlsplit(url)
                host = parts.hostname or ""
            except ValueError:
                parts = urllib.parse.SplitResult("", "", "", "", "")
                host = ""
            canvas_host = urllib.parse.urlsplit(self.config.base_url).hostname or ""
            if parts.scheme == "https" and (
                host in {"youtu.be", "youtube.com", "youtube-nocookie.com"}
                or host.endswith(
                    (".youtube.com", ".youtube-nocookie.com", ".kaltura.com")
                )
                or host == f"mediaspace.{canvas_host.removeprefix('canvas.')}"
            ):
                direct = data.video_ref(data.clean_url(url))
        if direct:
            return {**direct, "label": video.get("label") or link.get("title")}
        return {
            **video,
            "captions_error": "LTI metadata has no supported direct recording URL",
        }

    def linked_files(
        self, course: dict[str, Any], base: str, old: dict[str, Any]
    ) -> None:
        """Fetch Canvas files that course text (syllabus, front page, pages,
        assignments, announcements) links to.

        A syllabus is often a one-line link to a PDF in a hidden Files tab.
        """
        sources = [(label, markup) for label, markup, _ in data.course_markup(course)]
        file_ids = {f["id"] for f in course["files"]}
        old_files = {f["id"]: f for f in old.get("files", [])}
        refused = 0
        for label, markup in sources:
            for file_id in linked_file_ids(markup):
                if file_id in file_ids:
                    continue
                file_ids.add(file_id)
                try:
                    raw = self.client.get(f"{base}/files/{file_id}")
                except CanvasHTTPError as error:
                    refused += 1
                    course.setdefault("inaccessible_files", {})[str(file_id)] = (
                        error.status
                    )
                    old_file = old_files.get(file_id) or {}
                    if old_file.get("local_path"):
                        course["files"].append({**old_file, "cache_stale": True})
                    continue
                (course.get("inaccessible_files") or {}).pop(str(file_id), None)
                entry = {
                    **pick(raw, ("id", "display_name", "size", "updated_at")),
                    "content_type": raw.get("content-type"),
                    "folder": f"linked from {label}",
                    "source": "linked",
                }
                entry.update(
                    self.cached_file(course["id"], raw, old_files.get(file_id))
                    or {"local_path": None}
                )
                course["files"].append(entry)
        course["files"] += [
            f
            for f in old.get("files", [])
            if f.get("source") == "linked"
            and f["id"] not in file_ids
            and f.get("local_path")
        ]
        if refused:
            course.setdefault("errors", {})["linked files"] = (
                f"{refused} not accessible"
            )

    def ensure_text(self, entry: dict[str, Any]) -> None:
        """Extract searchable text once per file version into text/<id>.json."""
        if not extractable(entry):
            return
        target = self.config.data / "text" / f"{entry['id']}.json"
        try:
            existing = json.loads(target.read_text())
        except (FileNotFoundError, ValueError):
            existing = {}
        identity = data.file_cache_identity(entry)
        if all(existing.get(k) == v for k, v in identity.items()) and target.exists():
            return
        record: dict[str, Any] = dict(identity)
        try:
            record["pages"] = extract_text(
                self.config.data / entry["local_path"],
                entry["content_type"],
                self.config.deps,
            )
        except Exception as error:  # noqa: BLE001 - a broken PDF must not stop the sync
            # Recorded so an unreadable file is not retried every cycle.
            record["error"] = f"{type(error).__name__}: {error}"[:300]
        write_json(target, record)
        self.extracted += 1

    def cached_file(
        self,
        course_id: int,
        raw: dict[str, Any],
        old: dict[str, Any] | None,
        *,
        private: bool = False,
    ) -> dict[str, Any] | None:
        name = SAFE_NAME.sub("_", raw.get("display_name") or str(raw["id"]))[:120]
        version = raw.get("updated_at")
        revision = hashlib.sha256(json.dumps(version).encode()).hexdigest()[:16]
        directory = f"submission-{course_id}" if private else str(course_id)
        relative = f"files/{directory}/{raw['id']}-{revision}-{name}"
        target = self.config.data / relative
        old = old or {}
        old_path = old.get("local_path")
        fallback = None
        fallback_size = 0
        previous_file = self.config.data / old_path if old_path else None
        if previous_file is not None and previous_file.is_file():
            fallback_size = previous_file.stat().st_size
            fallback = {
                "local_path": old_path,
                "cached_updated_at": old.get(
                    "cached_updated_at", old.get("updated_at")
                ),
                "cache_stale": True,
            }
        current = {
            "local_path": relative,
            "cached_updated_at": version,
            "cache_stale": False,
        }
        if target.is_file():
            self.file_bytes += target.stat().st_size
            return current
        url = raw.get("url")
        size = int(raw.get("size") or 0)
        self.file_bytes += fallback_size
        if (
            not url
            or raw.get("locked_for_user")
            or size > self.config.max_file_bytes
            or self.file_bytes + size > self.config.files_budget
        ):
            return fallback
        try:
            self.file_bytes += self.client.download(
                url, target, self.config.max_file_bytes
            )
        except CanvasHTTPError as error:
            print(f"Skipped file {raw['id']}: HTTP {error.status}", flush=True)
            return fallback
        self.downloads += 1
        return current


_VERSIONED_FILE = re.compile(r"^\d+-[0-9a-f]{16}-")


def prune_cached_versions(
    data_dir: Path, previous: dict[str, Any] | None, snapshot: dict[str, Any]
) -> None:
    protected = {
        f["local_path"]
        for generation in (previous or {}, snapshot)
        for course in generation.get("courses", [])
        for f in [*course.get("files", []), *course.get("submission_files", [])]
        if f.get("local_path")
    }
    cutoff = time.time() - 24 * 60 * 60
    for path in (data_dir / "files").glob("*/*"):
        if (
            _VERSIONED_FILE.match(path.name)
            and str(path.relative_to(data_dir)) not in protected
        ):
            try:
                if path.is_file() and path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError as error:
                print(f"Could not prune old cached file: {error}", flush=True)


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.values: dict[str, float] = {
            "canvas_token_configured": 0,
            "canvas_token_valid": 0,
            "canvas_sync_last_attempt_timestamp_seconds": 0,
            "canvas_sync_last_success_timestamp_seconds": 0,
            "canvas_sync_last_duration_seconds": 0,
            "canvas_cache_courses": 0,
            "canvas_cache_file_bytes": 0,
            "canvas_sync_requests": 0,
        }
        self.heartbeat = time.time()

    def update(self, **values: float | None) -> None:
        with self.lock:
            for key, value in values.items():
                name = f"canvas_{key}"
                if value is None:
                    self.values.pop(name, None)
                else:
                    self.values[name] = float(value)
            self.heartbeat = time.time()

    def render(self) -> str:
        with self.lock:
            lines = []
            for name, value in sorted(self.values.items()):
                lines += [f"# TYPE {name} gauge", f"{name} {value:.17g}"]
            return "\n".join(lines) + "\n"


def sync_once(config: Config, state: State, now: dt.datetime | None = None) -> bool:
    """One cycle; returns True when a fresh snapshot was written."""
    started = time.time()
    token = read_token(config.credentials)
    state.update(
        token_configured=1 if token else 0,
        token_expires_timestamp_seconds=read_expiry(config.credentials),
        sync_last_attempt_timestamp_seconds=started,
    )
    status_path = config.data / "status.json"
    status: dict[str, Any] = {
        "attempted_at": dt.datetime.now(dt.UTC).isoformat(),
        "sync_worker_version": VERSION,
    }
    try:
        previous_status = json.loads(status_path.read_text())
    except (FileNotFoundError, ValueError):
        previous_status = {}
    status["last_success_at"] = previous_status.get("last_success_at")
    if not token:
        status["state"] = "token missing"
        state.update(token_valid=0)
        write_json(status_path, status)
        print("No Canvas token mounted; waiting for the Secret", flush=True)
        return False
    snapshot_path = config.data / "snapshot.json"
    try:
        previous = json.loads(snapshot_path.read_text())
        if previous.get("schema") != SCHEMA:
            previous = None
    except (FileNotFoundError, ValueError):
        previous = None
    client = CanvasClient(config.base_url, token)
    moment = now or dt.datetime.now(dt.UTC)
    captions = canvas_kaltura.Captions(config.data, canvas_kaltura.Client(), moment)
    youtube = canvas_youtube.Captions(config.data, canvas_youtube.Client(), moment)
    syncer = Syncer(client, config, moment, captions, youtube)
    try:
        snapshot = syncer.run(previous)
    except CanvasAuthError:
        status["state"] = "token rejected"
        state.update(token_valid=0, sync_requests=client.requests)
        write_json(status_path, status)
        print("Canvas rejected the token; keeping the last snapshot", flush=True)
        return False
    except (CanvasHTTPError, OSError, ValueError) as error:
        status["state"] = f"sync failed: {error}"
        state.update(sync_requests=client.requests)
        write_json(status_path, status)
        print(f"Sync failed: {error}", flush=True)
        return False
    write_json(snapshot_path, snapshot)
    prune_cached_versions(config.data, previous, snapshot)
    try:
        notified = canvas_notify.run(
            config.data,
            snapshot,
            syncer.now,
            config.ntfy_url,
            config.ntfy_token,
        )
        if notified:
            print(f"Sent {notified} notifications", flush=True)
    except Exception:  # noqa: BLE001 - notifications must never fail a sync
        traceback.print_exc()
    try:
        semantic_index.build(config.data, snapshot, config.model)
    except Exception:  # noqa: BLE001 - search falls back to keywords
        traceback.print_exc()
    fetch_dependencies(config)
    finished = time.time()
    status.update(
        state="partial"
        if any(
            (c.get("errors") or {}).get("assignments")
            for c in snapshot["courses"]
            if not c.get("archived")
        )
        else "ok",
        last_success_at=snapshot["synced_at"],
        courses=len(snapshot["courses"]),
        downloads=syncer.downloads,
    )
    write_json(status_path, status)
    state.update(
        token_valid=1,
        sync_last_success_timestamp_seconds=finished,
        sync_last_duration_seconds=finished - started,
        cache_courses=len(snapshot["courses"]),
        cache_file_bytes=syncer.file_bytes,
        sync_requests=client.requests,
    )
    print(
        f"Synced {len(snapshot['courses'])} courses, {syncer.downloads} new files, "
        f"{syncer.extracted} texts extracted, "
        f"{captions.fetched + youtube.fetched} captions fetched "
        f"({captions.client.requests} Kaltura, {youtube.client.requests} YouTube requests), "
        f"{client.requests} requests in {finished - started:.0f} s",
        flush=True,
    )
    return True


def serve_metrics(state: State, port: int, stale_after: float) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/metrics":
                body, code = state.render().encode(), 200
            elif self.path == "/healthz":
                alive = time.time() - state.heartbeat < stale_after
                body, code = (b"ok\n", 200) if alive else (b"stalled\n", 503)
            else:
                body, code = b"not found\n", 404
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


@contextlib.contextmanager
def sync_lock(path: Path) -> Iterator[None]:
    """One sync at a time: a manual `once` waits for the serve loop's cycle."""
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def fetch_dependencies(config: Config) -> None:
    try:
        canvas_pdf.fetch(config.deps, config.data / "deps")
    except Exception:  # noqa: BLE001 - files fall back to extracted text
        traceback.print_exc()


def main(argv: list[str]) -> int:
    config = Config()
    state = State()
    command = argv[1] if len(argv) > 1 else "serve"
    if command == "once":
        with sync_lock(config.lock):
            return 0 if sync_once(config, state) else 1
    vision = canvas_vision.Settings.from_env()
    if command == "transcribe":
        # One bounded pass, e.g. to try a model: canvas-sync transcribe 20
        if vision is None:
            print("CANVAS_VISION_URL is not set", file=sys.stderr)
            return 2
        limit = int(argv[2]) if len(argv) > 2 else None
        transcriber = canvas_vision.Transcriber(vision, config.data, config.deps)
        print(f"Transcribed {transcriber.run_once(limit=limit)} pages", flush=True)
        return 0
    if command != "serve":
        print(__doc__, file=sys.stderr)
        return 2
    serve_metrics(state, config.metrics_port, stale_after=3 * config.interval + 900)
    # Before the first sync, which can take minutes, so page images work
    # from the start on a fresh data volume; each sync retries a failure.
    fetch_dependencies(config)
    if vision is not None:
        transcriber = canvas_vision.Transcriber(vision, config.data, config.deps)
        threading.Thread(
            target=transcriber.serve,
            args=(threading.Event(),),
            name="transcriber",
            daemon=True,
        ).start()
    while True:
        try:
            with sync_lock(config.lock):
                sync_once(config, state)
        except Exception:  # noqa: BLE001 - one bad cycle must not kill the loop
            traceback.print_exc()
        time.sleep(config.interval)


def cli() -> None:
    """Console entry point (`canvas-sync once|serve`)."""
    sys.exit(main(sys.argv))


if __name__ == "__main__":
    cli()
