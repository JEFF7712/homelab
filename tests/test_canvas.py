import base64
import datetime as dt
import fcntl
import hashlib
import importlib
import io
import json
import math
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from typing import Any, ClassVar

import yaml

from scripts import canvas_token

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "gitops/canvas/app"
# The app modules import each other by bare name, as they do from /app.
sys.path.insert(0, str(APP))
canvas_access: Any = importlib.import_module("canvas_access")
canvas_client: Any = importlib.import_module("canvas_client")
canvas_data: Any = importlib.import_module("canvas_data")
canvas_mcp: Any = importlib.import_module("canvas_mcp")
canvas_sync: Any = importlib.import_module("canvas_sync")
canvas_notify: Any = importlib.import_module("canvas_notify")
canvas_semantic: Any = importlib.import_module("canvas_semantic")


NOW = dt.datetime(2026, 11, 29, 18, 0, tzinfo=dt.UTC)


class Response(io.BytesIO):
    def __init__(self, body: Any, headers: dict[str, str] | None = None) -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        super().__init__(raw)
        self.headers = Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value


class Opener:
    """Routes request paths to canned bodies; records every request."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.requests: list[Any] = []

    def open(self, request: Any, timeout: float) -> Response:
        self.requests.append(request)
        parts = urllib.parse.urlsplit(request.full_url)
        key = parts.path + ("?page=2" if "page=2" in parts.query else "")
        route = self.routes.get(key)
        if route is None:
            raise urllib.error.HTTPError(request.full_url, 404, "nf", Message(), None)
        if isinstance(route, int):
            raise urllib.error.HTTPError(
                request.full_url, route, "err", Message(), None
            )
        if isinstance(route, Response):
            return route
        return Response(route)


def client(routes: dict[str, Any]) -> tuple[Any, Opener]:
    opener = Opener(routes)
    return (
        canvas_client.CanvasClient(
            "https://canvas.example.edu", "secret", opener=opener, sleep=lambda _: None
        ),
        opener,
    )


def assignment(
    name: str, points: float, score: float | None, due: str | None = None, **extra: Any
) -> dict[str, Any]:
    return {
        "id": abs(hash(name)) % 10_000,
        "name": name,
        "points_possible": points,
        "due_at": due,
        "published": True,
        "submission": {
            "score": score,
            "submitted_at": "2026-11-01T00:00:00Z" if score is not None else None,
        },
        **extra,
    }


COURSE = {
    "id": 101,
    "name": "Physical Chemistry",
    "course_code": "FA26 CHEM 562 001",
    "term": "Fall 2026-2027",
    "apply_group_weights": True,
    "score": {"current_score": 85.0},
    "assignment_groups": [
        {
            "name": "Homework",
            "group_weight": 40,
            "rules": {},
            "assignments": [
                assignment("HW1", 10, 9),
                assignment("HW2", 10, None, "2026-12-02T05:59:00Z"),
            ],
        },
        {
            "name": "Exams",
            "group_weight": 60,
            "rules": {},
            "assignments": [
                assignment("Midterm", 100, 80),
                assignment("Final", 100, None, "2026-12-15T15:00:00Z"),
            ],
        },
    ],
    "modules": [
        {
            "name": "Week 1",
            "position": 1,
            "items": [
                {"title": "Entropy notes", "type": "Page", "page_url": "entropy"}
            ],
        }
    ],
    "pages": [
        {
            "url": "entropy",
            "title": "Entropy notes",
            "updated_at": "2026-09-01",
            "body": "<p>The <b>Gibbs</b> free energy</p>",
        }
    ],
    "files": [],
    "announcements": [
        {
            "title": "Exam room",
            "posted_at": "2026-11-27T12:00:00Z",
            "message": "<p>Room 1315</p>",
        }
    ],
    "syllabus_html": "<h1>Grading</h1><ul><li>Homework 40%</li></ul>",
}


class ClientTests(unittest.TestCase):
    def test_paginates_and_keeps_the_token_off_redirects(self) -> None:
        first = Response(
            [{"id": 1}],
            {"Link": '<https://canvas.example.edu/api/v1/courses?page=2>; rel="next"'},
        )
        api, opener = client(
            {"/api/v1/courses": first, "/api/v1/courses?page=2": [{"id": 2}]}
        )
        self.assertEqual([c["id"] for c in api.paginate("/courses")], [1, 2])
        for request in opener.requests:
            self.assertEqual(request.method, "GET")
            # Unredirected: urllib drops it when a download redirects off-host.
            self.assertIn("Authorization", request.unredirected_hdrs)
            self.assertNotIn("Authorization", request.headers)

    def test_refuses_to_follow_links_to_other_hosts(self) -> None:
        page = Response(
            [{"id": 1}], {"Link": '<https://evil.example.com/x>; rel="next"'}
        )
        api, _ = client({"/api/v1/courses": page})
        with self.assertRaises(ValueError):
            list(api.paginate("/courses"))

    def test_401_is_an_auth_error_and_403_is_not(self) -> None:
        api, _ = client(
            {"/api/v1/users/self/profile": 401, "/api/v1/courses/1/files": 403}
        )
        with self.assertRaises(canvas_client.CanvasAuthError):
            api.get("/users/self/profile")
        with self.assertRaises(canvas_client.CanvasHTTPError):
            api.get("/courses/1/files")

    def test_rejects_plain_http(self) -> None:
        with self.assertRaises(ValueError):
            canvas_client.CanvasClient("http://canvas.example.edu", "t")


class SyncTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "credentials").mkdir()
        self.config = canvas_sync.Config()
        self.config.credentials = self.root / "credentials"
        self.config.data = self.root / "data"
        self.config.deps = ROOT / "gitops/canvas/vendor"

    def routes(self) -> dict[str, Any]:
        return {
            "/api/v1/users/self/profile": {
                "id": 7,
                "name": "Student",
                "bio": "dropped",
            },
            "/api/v1/courses": [
                {
                    "id": 101,
                    "name": "Physical Chemistry",
                    "course_code": "CHEM 562",
                    "apply_assignment_group_weights": True,
                    "enrollments": [
                        {"type": "student", "computed_current_score": 85.0}
                    ],
                },
                {"id": 102, "access_restricted_by_date": True},
            ],
            "/api/v1/courses/101/assignment_groups": [
                {
                    "id": 1,
                    "name": "Homework",
                    "group_weight": 40,
                    "assignments": [assignment("HW1", 10, 9)],
                }
            ],
            "/api/v1/courses/101/modules": [],
            "/api/v1/courses/101/pages": [
                {"url": "entropy", "title": "Entropy", "updated_at": "2026-09-01"}
            ],
            "/api/v1/courses/101/pages/entropy": {"body": "<p>fresh</p>"},
            "/api/v1/announcements": [],
            "/api/v1/courses/101/files": 403,
            "/api/v1/users/self/missing_submissions": [
                {"id": 5, "name": "Lab", "course_id": 101}
            ],
            "/api/v1/calendar_events": [
                {
                    "id": 9,
                    "title": "Midterm 2",
                    "start_at": "2026-12-10T19:00:00Z",
                    "location_name": "Room 1315",
                }
            ],
            "/api/v1/courses/101/students/submissions": [
                {
                    "assignment_id": abs(hash("HW1")) % 10_000,
                    "submission_comments": [
                        {
                            "author_name": "TA",
                            "comment": "Show units",
                            "created_at": "2026-11-20T00:00:00Z",
                        }
                    ],
                    "rubric_assessment": {
                        "c1": {"points": 4, "comments": "units missing"}
                    },
                }
            ],
        }

    def test_calendar_and_feedback_are_attached(self) -> None:
        api, opener = client(self.routes())
        course = canvas_sync.Syncer(api, self.config, NOW).run(None)["courses"][0]
        self.assertEqual(course["calendar"][0]["title"], "Midterm 2")
        [homework] = course["assignment_groups"][0]["assignments"]
        self.assertEqual(homework["feedback"]["comments"][0]["comment"], "Show units")
        self.assertEqual(homework["feedback"]["rubric"]["c1"]["points"], 4)
        feedback = next(
            r for r in opener.requests if "students/submissions" in r.full_url
        )
        self.assertIn("student_ids%5B%5D=self", feedback.full_url)

    def test_snapshot_records_hidden_tabs_and_archives_old_terms(self) -> None:
        api, _ = client(self.routes())
        previous = {"courses": [{"id": 90, "name": "Old", "course_code": "MATH 234"}]}
        snapshot = canvas_sync.Syncer(api, self.config, NOW).run(previous)
        by_id = {c["id"]: c for c in snapshot["courses"]}
        self.assertEqual(set(by_id), {101, 90})
        self.assertTrue(by_id[90]["archived"])
        self.assertEqual(by_id[101]["errors"], {"files": "HTTP 403"})
        self.assertEqual(by_id[101]["score"]["current_score"], 85.0)
        self.assertEqual(by_id[101]["pages"][0]["body"], "<p>fresh</p>")
        self.assertNotIn("bio", snapshot["profile"])

    def test_module_items_reach_files_and_pages_behind_hidden_tabs(self) -> None:
        routes = self.routes()
        routes["/api/v1/courses/101/pages"] = 403
        routes["/api/v1/courses/101/modules"] = [
            {
                "id": 1,
                "name": "Week 1",
                "items": [
                    {"title": "Notes", "type": "Page", "page_url": "notes"},
                    {"title": "Slides", "type": "File", "content_id": 9},
                    {"title": "Locked", "type": "File", "content_id": 10},
                ],
            }
        ]
        routes["/api/v1/courses/101/pages/notes"] = {
            "url": "notes",
            "title": "Notes",
            "body": "<p>caches</p>",
        }
        routes["/api/v1/courses/101/files/9"] = {
            "id": 9,
            "display_name": "slides.pdf",
            "content-type": "application/pdf",
            "size": 4,
            "url": "https://canvas.example.edu/files/9/download",
        }
        routes["/api/v1/courses/101/files/10"] = 403
        routes["/files/9/download"] = Response(b"%PDF")
        api, _ = client(routes)
        course = canvas_sync.Syncer(api, self.config, NOW).run(None)["courses"][0]
        self.assertEqual([p["url"] for p in course["pages"]], ["notes"])
        [slides] = course["files"]
        self.assertEqual(slides["folder"], "module: Week 1")
        self.assertEqual(
            (self.config.data / slides["local_path"]).read_bytes(), b"%PDF"
        )
        self.assertEqual(course["errors"]["module items"], "1 not accessible")

    def test_unchanged_pages_are_not_refetched(self) -> None:
        routes = self.routes()
        del routes["/api/v1/courses/101/pages/entropy"]
        api, opener = client(routes)
        old = {
            "courses": [
                {
                    "id": 101,
                    "pages": [
                        {
                            "url": "entropy",
                            "updated_at": "2026-09-01",
                            "body": "<p>kept</p>",
                        }
                    ],
                }
            ]
        }
        snapshot = canvas_sync.Syncer(api, self.config, NOW).run(old)
        self.assertEqual(snapshot["courses"][0]["pages"][0]["body"], "<p>kept</p>")
        self.assertFalse(any("pages/entropy" in r.full_url for r in opener.requests))

    def test_missing_token_reports_without_calling_canvas(self) -> None:
        state = canvas_sync.State()
        self.assertFalse(canvas_sync.sync_once(self.config, state))
        self.assertIn("canvas_token_configured 0", state.render())
        status = json.loads((self.config.data / "status.json").read_text())
        self.assertEqual(status["state"], "token missing")

    def test_rejected_token_keeps_the_last_snapshot(self) -> None:
        (self.config.credentials / "token").write_text("expired\n")
        (self.config.credentials / "expires").write_text("2026-12-20")
        self.config.data.mkdir()
        snapshot = self.config.data / "snapshot.json"
        snapshot.write_text(json.dumps({"schema": canvas_data.SCHEMA, "courses": []}))
        original = canvas_sync.CanvasClient

        class Rejecting(original):  # type: ignore[misc, valid-type]
            def __init__(self, base: str, token: str) -> None:
                super().__init__(
                    base, token, opener=Opener({"/api/v1/users/self/profile": 401})
                )

        canvas_sync.CanvasClient = Rejecting
        self.addCleanup(setattr, canvas_sync, "CanvasClient", original)
        state = canvas_sync.State()
        self.assertFalse(canvas_sync.sync_once(self.config, state))
        metrics = state.render()
        self.assertIn("canvas_token_configured 1", metrics)
        self.assertIn("canvas_token_valid 0", metrics)
        self.assertIn("canvas_token_expires_timestamp_seconds 1797724800", metrics)
        self.assertEqual(json.loads(snapshot.read_text())["courses"], [])
        self.assertEqual(
            json.loads((self.config.data / "status.json").read_text())["state"],
            "token rejected",
        )

    def test_sync_lock_serializes_cycles(self) -> None:
        lock = self.root / "sync.lock"
        with (
            canvas_sync.sync_lock(lock),
            lock.open("a") as other,
            self.assertRaises(BlockingIOError),
        ):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with lock.open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_write_json_leaves_no_shared_temp_file(self) -> None:
        target = self.root / "out" / "snapshot.json"
        canvas_sync.write_json(target, {"a": 1})
        canvas_sync.write_json(target, {"a": 2})
        self.assertEqual(json.loads(target.read_text()), {"a": 2})
        self.assertEqual([p.name for p in target.parent.iterdir()], ["snapshot.json"])

    def test_oversized_files_are_listed_but_not_downloaded(self) -> None:
        self.config.max_file_bytes = 10
        api, opener = client({})
        syncer = canvas_sync.Syncer(api, self.config, NOW)
        raw = {
            "id": 3,
            "display_name": "slides.pdf",
            "size": 11,
            "url": "https://canvas.example.edu/files/3/download",
        }
        self.assertIsNone(syncer.cached_file(101, raw, None))
        self.assertEqual(opener.requests, [])

    def test_syllabus_link_reaches_a_file_behind_a_hidden_tab(self) -> None:
        routes = self.routes()
        routes["/api/v1/courses"] = [
            {
                **routes["/api/v1/courses"][0],
                "syllabus_body": '<p><a href="/courses/101/files/77?wrap=1">Syllabus</a></p>',
            }
        ]
        routes["/api/v1/courses/101/files/77"] = {
            "id": 77,
            "display_name": "syllabus.txt",
            "content-type": "text/plain",
            "size": 9,
            "updated_at": "2026-09-01T00:00:00Z",
            "url": "https://canvas.example.edu/files/77/download",
        }
        routes["/files/77/download"] = Response(b"Final 21%")
        api, _ = client(routes)
        syncer = canvas_sync.Syncer(api, self.config, NOW)
        course = syncer.run(None)["courses"][0]
        [syllabus] = course["files"]
        self.assertEqual(
            (syllabus["source"], syllabus["folder"]), ("linked", "linked from syllabus")
        )
        # Text files are indexed for search on the same pass.
        text = json.loads((self.config.data / "text/77.json").read_text())
        self.assertEqual(text["pages"], ["Final 21%"])
        self.assertEqual(syncer.extracted, 1)

    def test_text_is_extracted_once_per_file_version(self) -> None:
        api, _ = client({})
        syncer = canvas_sync.Syncer(api, self.config, NOW)
        local = self.config.data / "files/101/5-notes.txt"
        local.parent.mkdir(parents=True)
        local.write_text("entropy")
        entry = {
            "id": 5,
            "content_type": "text/plain",
            "local_path": "files/101/5-notes.txt",
            "updated_at": "v1",
        }
        syncer.ensure_text(entry)
        syncer.ensure_text(entry)
        self.assertEqual(syncer.extracted, 1)
        syncer.ensure_text({**entry, "updated_at": "v2"})
        self.assertEqual(syncer.extracted, 2)

    def test_pdf_text_comes_from_the_vendored_pypdf(self) -> None:
        pdf = self.config.data / "lecture.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(minimal_pdf("Molecular orbital theory"))
        pages = canvas_sync.extract_text(pdf, "application/pdf", self.config.deps)
        self.assertEqual(len(pages), 1)
        self.assertIn("Molecular orbital theory", pages[0])

    def test_unreadable_pdf_is_recorded_not_retried(self) -> None:
        api, _ = client({})
        syncer = canvas_sync.Syncer(api, self.config, NOW)
        broken = self.config.data / "files/101/6-broken.pdf"
        broken.parent.mkdir(parents=True)
        broken.write_bytes(b"%PDF-1.4 not really")
        entry = {
            "id": 6,
            "content_type": "application/pdf",
            "local_path": "files/101/6-broken.pdf",
            "updated_at": "v1",
        }
        syncer.ensure_text(entry)
        record = json.loads((self.config.data / "text/6.json").read_text())
        self.assertIn("error", record)
        syncer.ensure_text(entry)
        self.assertEqual(syncer.extracted, 1)

    def test_vendored_wheel_digest_is_enforced(self) -> None:
        deps = self.root / "deps"
        deps.mkdir()
        (deps / "fake.whl").write_bytes(b"tampered")
        (deps / "manifest.json").write_text(
            json.dumps([{"filename": "fake.whl", "sha256": "0" * 64}])
        )
        saved = canvas_sync._pypdf
        canvas_sync._pypdf = None
        self.addCleanup(setattr, canvas_sync, "_pypdf", saved)
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            canvas_sync.load_pypdf(deps)


def minimal_pdf(text: str) -> bytes:
    """A one-page PDF with a single line of Helvetica text."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


class DataTests(unittest.TestCase):
    snapshot: ClassVar[dict[str, Any]] = {
        "schema": canvas_data.SCHEMA,
        "synced_at": NOW.isoformat(),
        "courses": [COURSE],
        "missing": [],
    }

    def test_weighted_projection(self) -> None:
        result = canvas_data.project_grade(COURSE)
        # Homework 9/10 at 40%, exams 80/100 at 60% -> 84.
        self.assertEqual(result["current_percent"], 84.0)
        # Zero on the rest: 0.4*9/20 + 0.6*80/200 = 42; perfect: 0.4*19/20 + 0.6*180/200 = 92.
        self.assertEqual(result["if_zero_on_remaining"], 42.0)
        self.assertEqual(result["if_perfect_on_remaining"], 92.0)
        needed = result["needed_average_on_remaining_percent"]
        self.assertEqual(needed["A"], "out of reach")
        self.assertEqual(needed["B"], 82.0)

    def test_unweighted_projection_and_secured_targets(self) -> None:
        course = {**COURSE, "apply_group_weights": False}
        result = canvas_data.project_grade(course, {"pass": 40.0})
        self.assertAlmostEqual(result["current_percent"], 80.91, places=2)
        self.assertEqual(
            result["needed_average_on_remaining_percent"]["pass"], "secured"
        )

    def test_course_lookup_by_code_and_ambiguity(self) -> None:
        other = {**COURSE, "id": 102, "course_code": "FA26 CHEM 563 001", "name": "Lab"}
        snapshot = {"courses": [COURSE, other]}
        self.assertEqual(canvas_data.find_course(snapshot, "chem562")["id"], 101)
        self.assertEqual(canvas_data.find_course(snapshot, "CHEM 562")["id"], 101)
        self.assertEqual(canvas_data.find_course(snapshot, "102")["id"], 102)
        with self.assertRaises(canvas_data.CanvasLookupError):
            canvas_data.find_course(snapshot, "CHEM")

    def test_subject_aliases(self) -> None:
        cs = {**COURSE, "id": 201, "course_code": "FA26 COMPSCI 354 002", "name": "MI"}
        phil = {**COURSE, "id": 202, "course_code": "FA26 PHILOS 551 002", "name": "Z"}
        snapshot = {"courses": [COURSE, cs, phil]}
        self.assertEqual(canvas_data.find_course(snapshot, "CS 354")["id"], 201)
        self.assertEqual(canvas_data.find_course(snapshot, "cs354")["id"], 201)
        self.assertEqual(canvas_data.find_course(snapshot, "Phil 551")["id"], 202)
        self.assertEqual(canvas_data.find_course(snapshot, "354")["id"], 201)

    def test_current_term_wins_over_an_archived_copy(self) -> None:
        old = {**COURSE, "id": 50, "course_code": "SP26 CHEM 562 001", "archived": True}
        snapshot = {"courses": [old, COURSE]}
        self.assertEqual(canvas_data.find_course(snapshot, "CHEM 562")["id"], 101)

    def test_non_credit_shells_are_hidden_unless_asked(self) -> None:
        training = {
            "id": 300,
            "name": "Chemical Safety Training",
            "course_code": "Chemical Safety  Training",
            "term": "Ongoing",
        }
        snapshot = {"courses": [COURSE, training]}
        self.assertEqual([c["id"] for c in canvas_data.course_summary(snapshot)], [101])
        self.assertEqual(
            [c["id"] for c in canvas_data.course_summary(snapshot, True)], [101, 300]
        )
        # Named explicitly, a shell still resolves.
        self.assertEqual(
            canvas_data.find_course(snapshot, "chemical safety")["id"], 300
        )

    def test_upcoming_and_announcements_respect_the_window(self) -> None:
        upcoming = canvas_data.upcoming_assignments(self.snapshot, NOW, 7)
        self.assertEqual([row["assignment"] for row in upcoming], ["HW2"])
        recent = canvas_data.recent_announcements(self.snapshot, NOW, 7)
        self.assertEqual(recent[0]["text"], "Room 1315")

    def test_search_requires_every_term(self) -> None:
        hits = canvas_data.search_materials(self.snapshot, "gibbs energy")
        self.assertEqual(
            [(h["kind"], h["title"]) for h in hits], [("page", "Entropy notes")]
        )
        self.assertEqual(
            canvas_data.search_materials(self.snapshot, "gibbs midterm"), []
        )

    def test_html_to_text(self) -> None:
        self.assertEqual(
            canvas_data.html_to_text(COURSE["syllabus_html"]),
            "Grading\n\n- Homework 40%",
        )

    def test_links_survive_text_extraction(self) -> None:
        markup = '<p>See <a href="/courses/1/files/55/download">the syllabus</a>.</p>'
        self.assertEqual(
            canvas_data.html_to_text(markup),
            "See the syllabus (/courses/1/files/55/download).",
        )
        self.assertEqual(
            canvas_data.html_links(markup),
            [
                {
                    "text": "the syllabus",
                    "url": "/courses/1/files/55/download",
                    "file_id": 55,
                }
            ],
        )

    def test_unpublished_weighted_group_counts_as_remaining_work(self) -> None:
        course = {
            **COURSE,
            "assignment_groups": [
                {
                    "name": "Homework",
                    "group_weight": 50,
                    "assignments": [assignment("HW1", 10, 9)],
                },
                {"name": "Final Exam", "group_weight": 50, "assignments": []},
            ],
        }
        result = canvas_data.project_grade(course)
        # Graded work only: 90%. The final's 50% is open: 45% if zero, 95% if perfect.
        self.assertEqual(result["current_percent"], 90.0)
        self.assertEqual(result["if_zero_on_remaining"], 45.0)
        self.assertEqual(result["if_perfect_on_remaining"], 95.0)
        self.assertEqual(result["needed_average_on_remaining_percent"]["B"], 76.0)
        self.assertTrue(any("Final Exam (50%)" in note for note in result["notes"]))
        self.assertFalse(any("No ungraded" in note for note in result["notes"]))
        self.assertEqual(result["estimated_unpublished_weight"], 50.0)
        self.assertTrue(result["projection_complete"])

    def test_unweighted_empty_group_is_flagged(self) -> None:
        course = {
            **COURSE,
            "apply_group_weights": False,
            "assignment_groups": [
                {"name": "Homework", "assignments": [assignment("HW1", 10, 9)]},
                {"name": "Final", "assignments": []},
            ],
        }
        result = canvas_data.project_grade(course)
        notes = result["notes"]
        self.assertTrue(any("left out: Final" in note for note in notes))
        self.assertTrue(any("future_work" in note for note in notes))
        self.assertEqual(
            (result["projection_complete"], result["requires_future_work"]),
            (False, True),
        )
        # Supplying the exam from the syllabus completes the projection.
        supplied = canvas_data.project_grade(
            course, future_work=[{"name": "Final exam", "points": 50}]
        )
        self.assertEqual(
            (supplied["projection_complete"], supplied["requires_future_work"]),
            (True, False),
        )

    def test_future_work_from_the_syllabus(self) -> None:
        unweighted = {
            **COURSE,
            "apply_group_weights": False,
            "assignment_groups": [
                {"name": "HW", "assignments": [assignment("HW1", 10, 9)]}
            ],
        }
        result = canvas_data.project_grade(
            unweighted, future_work=[{"name": "Final", "points": 90}]
        )
        # 9/10 graded; 0..90 of 90 more points: 9% if zero, 99% if perfect.
        self.assertEqual(result["current_percent"], 90.0)
        self.assertEqual(
            (result["if_zero_on_remaining"], result["if_perfect_on_remaining"]),
            (9.0, 99.0),
        )
        weighted = {
            **COURSE,
            "assignment_groups": [
                {
                    "name": "HW",
                    "group_weight": 70,
                    "assignments": [assignment("HW1", 10, 9)],
                }
            ],
        }
        result = canvas_data.project_grade(
            weighted, future_work=[{"name": "Final", "weight": 30}]
        )
        self.assertEqual(result["if_perfect_on_remaining"], 93.0)
        with self.assertRaises(canvas_data.CanvasLookupError):
            canvas_data.project_grade(
                weighted, future_work=[{"name": "Final", "points": 5}]
            )

    def test_assignment_detail_and_reminders(self) -> None:
        reminder = assignment(
            "Integration reminder",
            0,
            None,
            "2026-12-01T05:59:00Z",
            submission_types=["none"],
        )
        quiz = assignment(
            "Q13 Tries",
            10,
            None,
            "2026-12-02T05:59:00Z",
            id=4242,
            submission_types=["online_quiz"],
            description='<p>Read <a href="https://example.org/tries">notes</a></p>',
            rubric=[
                {
                    "description": "Correct",
                    "points": 10,
                    "ratings": [{"description": "Full", "points": 10}],
                }
            ],
        )
        course = {
            **COURSE,
            "assignment_groups": [
                {"name": "Quizzes", "group_weight": 10, "assignments": [reminder, quiz]}
            ],
        }
        found = canvas_data.find_assignment(course, "q13")
        self.assertIs(found, canvas_data.find_assignment(course, "4242"))
        detail = canvas_data.assignment_detail(course, found, NOW)
        self.assertEqual(detail["group"], "Quizzes")
        self.assertEqual(detail["links"][0]["url"], "https://example.org/tries")
        self.assertEqual(
            detail["rubric"][0]["ratings"], [{"rating": "Full", "points": 10}]
        )
        self.assertTrue(detail["requires_canvas_submission"])
        self.assertEqual(detail["completion"], "not_done")
        snapshot = {"courses": [course]}
        rows = {
            r["assignment"]: r
            for r in canvas_data.upcoming_assignments(snapshot, NOW, 7)
        }
        reminder_row = rows["Integration reminder"]
        self.assertIs(reminder_row["requires_student_action"], False)
        self.assertFalse(reminder_row["counts_toward_grade"])
        self.assertTrue(rows["Q13 Tries"]["counts_toward_grade"])

    def test_work_outside_canvas_is_never_reported_as_no_action(self) -> None:
        # The review's cases: PrairieLearn, Gradescope-style external tool,
        # a Google Form, none of them a Canvas upload.
        prairie = assignment(
            "Q13.Tries",
            2,
            None,
            "2026-12-03T05:59:59Z",
            submission_types=["none"],
            description="<p>Complete the quiz on PrairieLearn.</p>",
        )
        external = assignment(
            "HW10", 10, None, "2026-12-07T05:59:59Z", submission_types=["external_tool"]
        )
        form = assignment(
            "A12",
            0,
            None,
            "2026-12-06T05:59:59Z",
            submission_types=["none"],
            description='<p>Fill out <a href="https://forms.gle/abc">this form</a> and upload a screenshot.</p>',
        )
        unclear = assignment(
            "Lab prep",
            0,
            None,
            "2026-12-04T05:59:59Z",
            submission_types=["none"],
            description="<p>Please submit before lab.</p>",
        )
        statuses = {
            a["name"]: canvas_data.work_status(a, NOW)
            for a in (prairie, external, form, unclear)
        }
        self.assertEqual(statuses["Q13.Tries"]["submission_platform"], "prairielearn")
        self.assertEqual(statuses["HW10"]["submission_platform"], "external tool")
        self.assertEqual(statuses["A12"]["submission_platform"], "google form")
        for name in ("Q13.Tries", "HW10", "A12"):
            self.assertIs(statuses[name]["requires_student_action"], True, name)
            self.assertFalse(statuses[name]["requires_canvas_submission"], name)
            self.assertEqual(statuses[name]["completion"], "unknown", name)
        # Action words with no platform or points: unknown, not "no".
        self.assertIsNone(statuses["Lab prep"]["requires_student_action"])

    def test_assignment_states(self) -> None:
        def state(**submission: Any) -> str:
            item = assignment("X", 10, None, "2026-11-20T00:00:00Z")
            item["submission"] = submission
            return canvas_data.assignment_state(item, NOW)

        self.assertEqual(state(score=8), "graded")
        self.assertEqual(state(workflow_state="graded"), "graded_hidden")
        self.assertEqual(state(workflow_state="pending_review"), "submitted_ungraded")
        self.assertEqual(state(missing=True), "missing")
        self.assertEqual(state(excused=True), "excused")
        self.assertEqual(state(workflow_state="unsubmitted"), "past_due_unknown")
        future = assignment("Y", 10, None, "2026-12-20T00:00:00Z")
        future["submission"] = {"workflow_state": "unsubmitted"}
        self.assertEqual(canvas_data.assignment_state(future, NOW), "upcoming")

    def test_syllabus_resolves_linked_and_named_files(self) -> None:
        course = {
            **COURSE,
            "syllabus_html": '<a href="/courses/101/files/9/download">CHEM562_F2026.pdf</a>',
            "files": [
                {
                    "id": 9,
                    "display_name": "CHEM562_F2026.pdf",
                    "local_path": "files/101/9-x",
                },
                {"id": 10, "display_name": "Syllabus_v2.pdf", "local_path": None},
            ],
        }
        detail = canvas_data.syllabus_detail(
            {"base_url": "https://canvas.example.edu"}, course
        )
        [link] = detail["links"]
        self.assertEqual((link["file_id"], link["cached"]), (9, True))
        self.assertEqual(
            detail["syllabus_files"],
            [{"file_id": 10, "file_name": "Syllabus_v2.pdf", "cached": False}],
        )

    def test_recent_changes_cover_pages_files_grades_and_posts(self) -> None:
        recent = NOW - dt.timedelta(days=2)
        stale = NOW - dt.timedelta(days=30)
        graded = assignment("PS9", 10, 8)
        graded["submission"]["graded_at"] = recent.isoformat()
        graded["created_at"] = graded["updated_at"] = stale.isoformat()
        posted = assignment("PS10", 10, None)
        posted["created_at"] = posted["updated_at"] = recent.isoformat()
        course = {
            **COURSE,
            "pages": [
                {
                    "url": "week-14",
                    "title": "Week 14",
                    "updated_at": recent.isoformat(),
                },
                {"url": "week-1", "title": "Week 1", "updated_at": stale.isoformat()},
            ],
            "files": [
                {"id": 3, "display_name": "L25.pdf", "updated_at": recent.isoformat()}
            ],
            "assignment_groups": [{"name": "PS", "assignments": [graded, posted]}],
            "announcements": [],
        }
        rows = canvas_data.recent_changes({"courses": [course]}, NOW, 7)
        kinds = sorted((r["kind"], r["title"]) for r in rows)
        self.assertEqual(
            kinds,
            [
                ("assignment posted", "PS10"),
                ("file updated", "L25.pdf"),
                ("graded", "PS9"),
                ("page updated", "Week 14"),
            ],
        )
        page = next(r for r in rows if r["kind"] == "page updated")
        self.assertEqual(
            page["url"], "https://canvas.wisc.edu/courses/101/pages/week-14"
        )

    def test_search_reaches_pdf_text_and_cites_the_page(self) -> None:
        course = {**COURSE, "files": [{"id": 25, "display_name": "CHEM562_L25.pdf"}]}

        def file_text(entry: dict[str, Any]) -> list[str] | None:
            return (
                ["Intro", "Molecular orbital theory for diatomics"]
                if entry["id"] == 25
                else None
            )

        hits = canvas_data.search_materials(
            {"courses": [course]}, "orbital theory", file_text=file_text
        )
        [hit] = hits
        self.assertEqual(
            (hit["kind"], hit["file_id"], hit["page_number"]), ("file text", 25, 2)
        )
        self.assertTrue(hit["url"].endswith("/courses/101/files/25"))


class McpTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        files = self.data / "files/101"
        files.mkdir(parents=True)
        (files / "1-notes.txt").write_text("Carnot cycle")
        course = {
            **COURSE,
            "files": [
                {
                    "id": 1,
                    "display_name": "notes.txt",
                    "content_type": "text/plain",
                    "local_path": "files/101/1-notes.txt",
                },
                {
                    "id": 2,
                    "display_name": "escape",
                    "content_type": "text/plain",
                    "local_path": "../../etc/passwd",
                },
            ],
        }
        (self.data / "snapshot.json").write_text(
            json.dumps(
                {
                    "schema": canvas_data.SCHEMA,
                    "synced_at": NOW.isoformat(),
                    "courses": [course],
                    "missing": [],
                }
            )
        )
        self.server = canvas_mcp.Server(self.data, clock=lambda: NOW)

    def exchange(self, *messages: dict[str, Any]) -> list[dict[str, Any]]:
        stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
        stdout = io.StringIO()
        canvas_mcp.serve(self.server, stdin, stdout)
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        [reply] = self.exchange(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return reply["result"]

    def test_handshake_and_tool_list(self) -> None:
        replies = self.exchange(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
        )
        self.assertEqual([r["id"] for r in replies], [1, 2, 3])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        names = {t["name"] for t in replies[1]["result"]["tools"]}
        self.assertIn("project_grade", names)
        self.assertFalse(names & {"submit_assignment", "send_message"})
        self.assertEqual(replies[2]["error"]["code"], -32601)

    def test_tool_results_carry_the_sync_time(self) -> None:
        result = self.call("get_upcoming_assignments", days=7)
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["synced_at"], NOW.isoformat())
        self.assertEqual(payload["result"][0]["assignment"], "HW2")

    def test_errors_are_tool_errors(self) -> None:
        self.assertTrue(self.call("project_grade", course="BIO 101")["isError"])
        self.assertTrue(self.call("project_grade")["isError"])

    def test_reads_cached_files_inside_the_store_only(self) -> None:
        self.assertEqual(
            self.call("read_course_file", file_id=1)["content"][1]["text"],
            "Carnot cycle",
        )
        self.assertTrue(self.call("read_course_file", file_id=2)["isError"])

    def test_read_file_as_text_pages_and_header(self) -> None:
        (self.data / "text").mkdir()
        (self.data / "text/1.json").write_text(
            json.dumps({"pages": ["one", "two", "three"]})
        )
        result = self.call(
            "read_course_file", file_id=1, as_text=True, first_page=2, last_page=3
        )
        header = json.loads(result["content"][0]["text"])
        self.assertEqual(
            (header["synced_at"], header["total_pages"]), (NOW.isoformat(), 3)
        )
        self.assertEqual(
            result["content"][1]["text"], "--- page 2 ---\ntwo\n--- page 3 ---\nthree"
        )
        # Programmatic clients get the pages as structured content.
        self.assertEqual(
            result["structuredContent"]["returned_pages"],
            [{"page_number": 2, "text": "two"}, {"page_number": 3, "text": "three"}],
        )
        for first, last in ((99, 100), (4, 2), (0, 1), (2, 4)):
            bad = self.call(
                "read_course_file",
                file_id=1,
                as_text=True,
                first_page=first,
                last_page=last,
            )
            self.assertTrue(bad["isError"], (first, last))
            self.assertIn("pages 1-3", bad["content"][0]["text"])
        # Without extracted text the tool says so instead of guessing.
        (self.data / "text/1.json").unlink()
        self.assertTrue(
            self.call("read_course_file", file_id=1, as_text=True)["isError"]
        )

    def test_every_json_result_is_also_structured(self) -> None:
        result = self.call("list_courses")
        self.assertEqual(
            result["structuredContent"], json.loads(result["content"][0]["text"])
        )
        self.assertNotIn("_structured", result["content"][0])

    def test_new_tools_are_listed_and_answer(self) -> None:
        result = self.call("get_assignment", course="CHEM 562", assignment="HW2")
        detail = json.loads(result["content"][0]["text"])["result"]
        self.assertEqual(detail["name"], "HW2")
        changes = self.call("get_recent_changes", days=7)
        self.assertFalse(changes.get("isError"))

    def test_no_snapshot_points_at_status(self) -> None:
        (self.data / "snapshot.json").unlink()
        result = self.call("list_courses")
        self.assertTrue(result["isError"])
        self.assertIn("canvas_status", result["content"][0]["text"])


TERM = {"start_at": "2026-09-02T05:00:00Z", "end_at": "2026-12-23T05:00:00Z"}


class ReviewRegressionTests(unittest.TestCase):
    """One test per finding of the 2026-11-30 black-box review."""

    def weighted(self) -> dict[str, Any]:
        return {
            **COURSE,
            "assignment_groups": [
                {
                    "name": "Homework",
                    "group_weight": 79,
                    "assignments": [assignment("HW1", 10, 8)],
                },
                {"name": "Final Exam", "group_weight": 21, "assignments": []},
            ],
        }

    def test_invalid_numbers_are_rejected(self) -> None:
        for bad in (-100, 0, float("nan"), float("inf"), "ten"):
            with self.assertRaises(canvas_data.CanvasLookupError):
                canvas_data.project_grade(
                    COURSE, future_work=[{"name": "bad", "points": bad}], now=NOW
                )
        with self.assertRaises(canvas_data.CanvasLookupError):
            canvas_data.project_grade(COURSE, targets={"A": 150}, now=NOW)
        with self.assertRaises(canvas_data.CanvasLookupError):
            canvas_data.project_grade(
                COURSE,
                future_work=[{"name": "x", "points": 5}, {"name": "X", "points": 5}],
                now=NOW,
            )

    def test_future_work_reconciles_with_an_unposted_group(self) -> None:
        plain = canvas_data.project_grade(self.weighted(), now=NOW)
        same = canvas_data.project_grade(
            self.weighted(), future_work=[{"name": "Final Exam", "weight": 21}], now=NOW
        )
        self.assertEqual(
            same["if_perfect_on_remaining"], plain["if_perfect_on_remaining"]
        )
        self.assertEqual(sum(g["weight"] for g in same["groups"]), 100)
        with self.assertRaisesRegex(canvas_data.CanvasLookupError, "group_weights"):
            canvas_data.project_grade(
                self.weighted(),
                future_work=[{"name": "Final Exam", "weight": 30}],
                now=NOW,
            )
        with self.assertRaisesRegex(canvas_data.CanvasLookupError, "already in Canvas"):
            canvas_data.project_grade(
                self.weighted(), future_work=[{"name": "HW1", "weight": 5}], now=NOW
            )
        with self.assertRaisesRegex(canvas_data.CanvasLookupError, "total"):
            canvas_data.project_grade(
                self.weighted(), future_work=[{"name": "Bonus", "weight": 10}], now=NOW
            )

    def test_hidden_scores_are_unknown_not_remaining(self) -> None:
        midterm = assignment("Midterm 1", 60, None)
        midterm["submission"] = {"workflow_state": "graded"}  # graded, score hidden
        final = assignment("Final", 100, None)
        course = {
            **COURSE,
            "assignment_groups": [
                {"name": "Midterm", "group_weight": 50, "assignments": [midterm]},
                {"name": "Final", "group_weight": 50, "assignments": [final]},
            ],
        }
        result = canvas_data.project_grade(course, now=NOW)
        self.assertFalse(result["projection_complete"])
        self.assertTrue(result["has_unknown_scores"])
        self.assertIsNone(result["needed_average_on_remaining_percent"])
        self.assertEqual(
            result["unknown_work"],
            [
                {
                    "name": "Midterm 1",
                    "group": "Midterm",
                    "points": 60.0,
                    "state": "graded_hidden",
                }
            ],
        )
        self.assertIsNone(result["current_percent"])

    def test_drop_rules_and_syllabus_policy(self) -> None:
        # Unweighted in Canvas; the syllabus says exams 75%, problem sets 25%
        # with the lowest of 3 dropped (the review's CHEM 562 case).
        sets = [assignment("PS1", 10, 5), assignment("PS2", 10, 10)]
        exams = [assignment("Exam 1", 100, 80)]
        course = {
            **COURSE,
            "apply_group_weights": False,
            "assignment_groups": [
                {"name": "Exams", "assignments": exams},
                {"name": "Assignments", "assignments": sets},
            ],
        }
        result = canvas_data.project_grade(
            course,
            group_weights={"Exams": 75, "Assignments": 25},
            group_rules={"Assignments": {"drop_lowest": 1}},
            future_work=[
                {"name": "Exam 2", "points": 100, "group": "Exams"},
                {"name": "PS3", "points": 10, "group": "Assignments"},
            ],
            now=NOW,
        )
        # Perfect on what is left: exams (80+100)/200, sets drop PS1 -> 20/20.
        self.assertEqual(result["if_perfect_on_remaining"], 92.5)
        self.assertTrue(any("drop lowest 1" in note for note in result["notes"]))
        # Without the drop the ceiling is lower: drops are applied, not ignored.
        undropped = canvas_data.project_grade(
            course,
            group_weights={"Exams": 75, "Assignments": 25},
            future_work=[
                {"name": "Exam 2", "points": 100, "group": "Exams"},
                {"name": "PS3", "points": 10, "group": "Assignments"},
            ],
            now=NOW,
        )
        self.assertLess(undropped["if_perfect_on_remaining"], 92.5)
        with self.assertRaisesRegex(canvas_data.CanvasLookupError, "must also weight"):
            canvas_data.project_grade(course, group_weights={"Exams": 100}, now=NOW)

    def test_minimum_never_exceeds_maximum(self) -> None:
        for course in (
            COURSE,
            self.weighted(),
            {**COURSE, "apply_group_weights": False},
        ):
            result = canvas_data.project_grade(course, now=NOW)
            self.assertLessEqual(
                result["if_zero_on_remaining"], result["if_perfect_on_remaining"]
            )

    def test_archived_year_and_weekday_checks(self) -> None:
        course = {**COURSE, **TERM}
        # A 2025 page reused in 2026: its dates stay in 2025.
        [old] = canvas_data.exam_dates_in_text(
            course, "Midterm 1 will be on Oct 22 from 7:30-9:00.", NOW, year_hint=2025
        )
        self.assertEqual(old["date"], "2025-10-22")
        # Oct 22, 2026 is a Thursday: a "Wednesday" line is the old year, so it is dropped.
        self.assertEqual(
            canvas_data.exam_dates_in_text(course, "Midterm 1: Wednesday, Oct 22", NOW),
            [],
        )
        # Lines about other work that mention an exam are not exam events.
        self.assertEqual(
            canvas_data.exam_dates_in_text(
                course, "Homework 5 is due Oct 30 because of the midterm.", NOW
            ),
            [],
        )
        [makeup] = canvas_data.exam_dates_in_text(
            course, "Make-up midterm: Thursday, Oct 15, 6:00 PM", NOW
        )
        self.assertEqual(makeup["kind"], "makeup exam")

    def test_exam_times_become_central_timestamps(self) -> None:
        course = {**COURSE, **TERM}
        [found] = canvas_data.exam_dates_in_text(
            course, "Final Exam: Thursday, December 17, 5:05 PM - 7:05 PM", NOW
        )
        self.assertEqual(found["start_at"], "2026-12-17T17:05:00-06:00")
        self.assertEqual(found["end_at"], "2026-12-17T19:05:00-06:00")
        [range_found] = canvas_data.exam_dates_in_text(
            course, "Final: Saturday, Dec 12, 7:25-9:25 PM", NOW
        )
        self.assertEqual(range_found["start_at"], "2026-12-12T19:25:00-06:00")

    def test_exam_schedule_reports_coverage_and_structured_sources(self) -> None:
        course = {
            **COURSE,
            **TERM,
            "files": [{"id": 8, "display_name": "Syllabus.pdf"}],
            "syllabus_html": "",
            "assignment_groups": [],
        }
        result = canvas_data.exam_schedule(
            {"courses": [course]},
            NOW,
            file_text=lambda f: ["intro", "Final Exam: Dec 15, 2:45 PM"],
        )
        [exam] = result["exams"]
        self.assertEqual(exam["sources"][0]["file_id"], 8)
        self.assertEqual(exam["sources"][0]["page_number"], 2)
        [coverage] = result["coverage"]
        self.assertEqual(
            (coverage["searched"]["syllabus_files"], coverage["exams_found"]), (1, 1)
        )
        self.assertIn("does not mean", result["note"])

    def test_verifier_tokens_are_stripped_from_links(self) -> None:
        markup = '<a href="https://canvas.wisc.edu/files/5/download?verifier=SECRET&wrap=1&x=1">notes</a>'
        [link] = canvas_data.html_links(markup)
        self.assertEqual(link["url"], "https://canvas.wisc.edu/files/5/download?x=1")
        self.assertNotIn("SECRET", canvas_data.html_to_text(markup))

    def test_module_filter_and_summary(self) -> None:
        course = {
            **COURSE,
            "modules": [
                {"name": "Week 13", "position": 13, "items": [{"title": "a"}]},
                {
                    "name": "Week 14",
                    "position": 14,
                    "items": [{"title": "b"}, {"title": "c"}],
                },
            ],
        }
        self.assertEqual(
            canvas_data.course_modules(course, "14", "summary"),
            [{"module": "Week 14", "items": 2}],
        )
        with self.assertRaises(canvas_data.CanvasLookupError):
            canvas_data.course_modules(course, "Week 99")

    def test_recent_changes_poll_with_since_and_stable_ids(self) -> None:
        course = {
            **COURSE,
            "pages": [
                {"url": "w14", "title": "Week 14", "updated_at": "2026-11-29T12:00:00Z"}
            ],
            "files": [],
            "announcements": [],
            "assignment_groups": [],
        }
        snapshot = {"courses": [course]}
        [first] = canvas_data.recent_changes(snapshot, NOW, 7)
        [again] = canvas_data.recent_changes(
            snapshot, NOW, 7, since="2026-11-28T00:00:00Z"
        )
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(
            canvas_data.recent_changes(snapshot, NOW, 7, since="2026-11-29T12:00:00Z"),
            [],
        )


class ScheduleTests(unittest.TestCase):
    def test_exam_dates_in_text(self) -> None:
        course = {**COURSE, **TERM}
        found = canvas_data.exam_dates_in_text(
            course,
            "Final Exam: Thursday, December 17, 5:05 PM - 7:05 PM CT\n"
            "Midterm 2 on 11/5 in class\n"
            "Final project due Dec 9\n"
            "Office hours moved to Dec 3",
            NOW,
        )
        self.assertEqual(
            [(f["date"], f["time"]) for f in found],
            [("2026-12-17", "5:05 PM - 7:05 PM"), ("2026-11-05", None)],
        )

    def test_year_comes_from_the_term(self) -> None:
        # A January date in a spring course is next year, not this one.
        spring = {
            **COURSE,
            "start_at": "2027-01-19T06:00:00Z",
            "end_at": "2027-05-15T05:00:00Z",
        }
        [found] = canvas_data.exam_dates_in_text(spring, "Midterm: Feb 25", NOW)
        self.assertEqual(found["date"], "2027-02-25")

    def test_sources_merge_and_canvas_dates_win(self) -> None:
        course = {
            **COURSE,
            **TERM,
            "syllabus_html": "<p>Final exam: Dec 17, 5:05 PM</p>",
            "pages": [
                {
                    "url": "home",
                    "title": "Home",
                    "body": "<p>Final Exam: 12/17 5:05 PM</p>",
                }
            ],
            "calendar": [
                {
                    "title": "Final Exam",
                    "start_at": "2026-12-17T23:05:00Z",
                    "location_name": "Room 1",
                }
            ],
            "assignment_groups": [],
        }
        [exam] = canvas_data.exam_schedule({"courses": [course]}, NOW)["exams"]
        self.assertEqual(exam["confidence"], "canvas")
        self.assertEqual(exam["location"], "Room 1")
        self.assertEqual(
            sorted(s["kind"] for s in exam["sources"]), ["calendar", "page", "syllabus"]
        )

    def test_syllabus_pdf_text_is_read(self) -> None:
        course = {
            **COURSE,
            **TERM,
            "files": [{"id": 8, "display_name": "Syllabus.pdf"}],
        }
        exams = canvas_data.exam_schedule(
            {"courses": [course]},
            NOW,
            file_text=lambda f: ["Final Exam: Saturday December 12, 7:25 - 9:25 PM"],
        )
        # COURSE's own "Final" assignment (Dec 15) is a Canvas-dated exam too.
        self.assertEqual(
            [(e["date"], e["confidence"], e.get("time")) for e in exams["exams"]],
            [
                ("2026-12-12", "syllabus text", "7:25 - 9:25 PM"),
                ("2026-12-15", "canvas", None),
            ],
        )

    def test_calendar_timeline(self) -> None:
        course = {
            **COURSE,
            **TERM,
            "calendar": [
                {"title": "Review session", "start_at": "2026-12-03T23:00:00Z"}
            ],
            "syllabus_html": "<p>Final exam Dec 5</p>",
        }
        rows = canvas_data.schedule({"courses": [course]}, NOW, 7)
        self.assertEqual(
            [r["kind"] for r in rows], ["due", "event", "exam (from syllabus text)"]
        )

    def test_feedback_and_rubric_scores(self) -> None:
        homework = assignment(
            "PS9",
            10,
            7,
            rubric=[{"id": "c1", "description": "Units", "points": 5}],
            feedback={
                "comments": [
                    {
                        "author": "TA",
                        "comment": "Show units",
                        "created_at": "2026-11-28T00:00:00Z",
                    }
                ],
                "rubric": {"c1": {"points": 2, "comments": "missing units"}},
            },
        )
        homework["submission"]["graded_at"] = "2026-11-28T00:00:00Z"
        course = {
            **COURSE,
            "assignment_groups": [{"name": "PS", "assignments": [homework]}],
        }
        [row] = canvas_data.recent_feedback({"courses": [course]}, NOW, 7)
        self.assertEqual(row["comments"][0]["comment"], "Show units")
        self.assertEqual(row["rubric_notes"], ["missing units"])
        detail = canvas_data.assignment_detail(course, homework, NOW)
        self.assertEqual(
            (detail["rubric"][0]["earned"], detail["rubric"][0]["grader_comment"]),
            (2, "missing units"),
        )


class NotifyTests(unittest.TestCase):
    MORNING = dt.datetime(2026, 11, 30, 15, 0, tzinfo=dt.UTC)  # 9 AM Central

    def snapshot(
        self, score: float = 85.0, missing: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        due = assignment(
            "PS10", 10, None, "2026-12-01T19:00:00Z", submission_types=["online_upload"]
        )
        done = assignment(
            "HW2", 10, 9, "2026-12-01T19:00:00Z", submission_types=["online_upload"]
        )
        reminder = assignment(
            "Reminder", 0, None, "2026-12-01T19:00:00Z", submission_types=["none"]
        )
        later = assignment(
            "PS11", 10, None, "2026-12-09T19:00:00Z", submission_types=["online_upload"]
        )
        course = {
            **COURSE,
            **TERM,
            "score": {"current_score": score},
            "assignment_groups": [
                {"name": "PS", "assignments": [due, done, reminder, later]}
            ],
        }
        return {"courses": [course], "missing": missing or []}

    def test_first_run_records_baselines_without_replaying(self) -> None:
        messages, state = canvas_notify.plan(
            self.snapshot(missing=[{"id": 1, "name": "Lab", "course_id": 101}]),
            {},
            self.MORNING,
            [],
        )
        self.assertEqual([m["title"] for m in messages], ["1 due in the next 48 hours"])
        self.assertIn("PS10", messages[0]["message"])
        self.assertNotIn("HW2", messages[0]["message"])  # submitted
        self.assertNotIn("Reminder", messages[0]["message"])  # nothing to hand in
        self.assertEqual(state["missing"], [1])
        self.assertEqual(state["bands"], {"101": "B"})

    def test_digest_once_a_day_and_only_after_eight(self) -> None:
        early = dt.datetime(2026, 11, 30, 12, 0, tzinfo=dt.UTC)  # 6 AM Central
        messages, state = canvas_notify.plan(
            self.snapshot(), {"initialized": True}, early, []
        )
        self.assertEqual(messages, [])
        messages, state = canvas_notify.plan(self.snapshot(), state, self.MORNING, [])
        self.assertEqual(len(messages), 1)
        messages, state = canvas_notify.plan(
            self.snapshot(), state, self.MORNING + dt.timedelta(hours=3), []
        )
        self.assertEqual(messages, [])

    def test_new_missing_work_and_letter_changes(self) -> None:
        state = {
            "initialized": True,
            "digest_date": "2026-11-30",
            "missing": [],
            "bands": {"101": "AB"},
        }
        missing = [
            {"id": 2, "name": "Lab 4", "course_id": 101, "html_url": "https://x/2"}
        ]
        messages, state = canvas_notify.plan(
            self.snapshot(84.2, missing), state, self.MORNING, []
        )
        titles = [m["title"] for m in messages]
        self.assertEqual(titles, ["Missing: Lab 4", "CHEM 562: AB -> B"])
        self.assertEqual(messages[0]["click"], "https://x/2")
        again, _ = canvas_notify.plan(
            self.snapshot(84.2, missing), state, self.MORNING, []
        )
        self.assertEqual(again, [])

    def test_exam_reminders_week_and_day_before_once_each(self) -> None:
        exam = {
            "course": "FA26 CHEM 562 001",
            "course_short": "CHEM 562",
            "date": "2026-12-04",
            "title": "Exam 3",
            "time": "5:05 PM",
            "confidence": "syllabus text",
        }
        state: dict[str, Any] = {"initialized": True, "digest_date": "2026-11-30"}
        messages, state = canvas_notify.plan(
            self.snapshot(), state, self.MORNING, [exam]
        )
        self.assertEqual([m["title"] for m in messages], ["CHEM 562 exam in 4 days"])
        self.assertIn("confirm it", messages[0]["message"])
        messages, state = canvas_notify.plan(
            self.snapshot(), state, self.MORNING, [exam]
        )
        self.assertEqual(messages, [])
        day_before = dt.datetime(2026, 12, 3, 15, 0, tzinfo=dt.UTC)
        state["digest_date"] = "2026-12-03"
        messages, state = canvas_notify.plan(self.snapshot(), state, day_before, [exam])
        self.assertEqual([m["title"] for m in messages], ["CHEM 562 exam tomorrow"])
        self.assertEqual(messages[0]["priority"], "high")

    def test_failed_delivery_stays_queued(self) -> None:
        sent: list[str] = []
        original = canvas_notify.publish

        def flaky(
            url: str, token: str, message: dict[str, Any], timeout: float = 15
        ) -> None:
            if message["title"] == "b":
                raise OSError("ntfy down")
            sent.append(message["title"])

        canvas_notify.publish = flaky
        self.addCleanup(setattr, canvas_notify, "publish", original)
        state: dict[str, Any] = {}
        messages = [{"title": t, "message": t} for t in ("a", "b", "c")]
        self.assertEqual(
            canvas_notify.deliver(state, messages, "http://ntfy/canvas", "tk"), 1
        )
        self.assertEqual([m["title"] for m in state["pending"]], ["b", "c"])

    def test_digest_keeps_work_done_outside_canvas(self) -> None:
        quiz = assignment(
            "Q13.Tries",
            2,
            None,
            "2026-12-01T05:59:59Z",
            submission_types=["none"],
            description="<p>Complete it on PrairieLearn.</p>",
        )
        course = {
            **COURSE,
            **TERM,
            "assignment_groups": [{"name": "Q", "assignments": [quiz]}],
        }
        messages, _ = canvas_notify.plan(
            {"courses": [course]}, {"initialized": True}, self.MORNING, []
        )
        [digest] = messages
        self.assertIn("Q13.Tries (prairielearn; check it is done)", digest["message"])

    def test_non_latin_titles_are_rfc2047_encoded(self) -> None:
        self.assertEqual(canvas_notify.header_text("Missing: Lab"), "Missing: Lab")
        encoded = canvas_notify.header_text("Missing: Résumé ✓")
        self.assertTrue(encoded.startswith("=?UTF-8?B?") and encoded.isascii())


def tiny_model(root: Path, rows: dict[str, list[float]]) -> Path:
    """A model2vec-shaped model: WordPiece tokenizer.json + F32 safetensors."""
    vocab = {token: i for i, token in enumerate(rows)}
    (root / "tokenizer.json").write_text(
        json.dumps(
            {
                "model": {
                    "type": "WordPiece",
                    "unk_token": "[UNK]",
                    "continuing_subword_prefix": "##",
                    "max_input_chars_per_word": 100,
                    "vocab": vocab,
                }
            }
        )
    )
    dims = len(next(iter(rows.values())))
    table = b"".join(struct.pack(f"<{dims}f", *values) for values in rows.values())
    header = json.dumps(
        {
            "embeddings": {
                "dtype": "F32",
                "shape": [len(rows), dims],
                "data_offsets": [0, len(table)],
            }
        }
    ).encode()
    (root / "model.safetensors").write_bytes(
        struct.pack("<Q", len(header)) + header + table
    )
    return root


class SemanticTests(unittest.TestCase):
    ROWS: ClassVar[dict[str, list[float]]] = {
        "[UNK]": [0, 0, 0],
        "orbital": [1, 0, 0],
        "electron": [0.9, 0.1, 0],
        "##s": [0, 0, 0.1],
        "signal": [0, 1, 0],
        "handler": [0, 0.9, 0.1],
        "resume": [0, 0, 1],
        "un": [0.5, 0.5, 0],
        "##aff": [0, 0.5, 0.5],
        "##able": [0.5, 0, 0.5],
        ",": [0.1, 0.1, 0.1],
    }

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.model_dir = (
            tiny_model(self.root / "model", self.ROWS)
            if (self.root / "model").mkdir() is None
            else None
        )
        assert self.model_dir is not None
        files = {
            name: hashlib.sha256((self.model_dir / name).read_bytes()).hexdigest()
            for name in ("model.safetensors", "tokenizer.json")
        }
        original = canvas_semantic.FILES
        canvas_semantic.FILES = files
        self.addCleanup(setattr, canvas_semantic, "FILES", original)

    def test_wordpiece_accents_and_punctuation(self) -> None:
        model = canvas_semantic.Model(self.model_dir)
        vocab = {i: t for t, i in model.tokenizer.vocab.items()}
        ids = model.tokenizer.ids("Unaffable, RÉSUMÉ orbitals zzz")
        self.assertEqual(
            [vocab[i] for i in ids],
            ["un", "##aff", "##able", ",", "resume", "orbital", "##s"],
        )

    def test_embedding_is_the_normalized_mean(self) -> None:
        model = canvas_semantic.Model(self.model_dir)
        vector = model.embed("orbital orbital signal")
        expected = [2 / math.sqrt(5), 1 / math.sqrt(5), 0]
        for got, want in zip(vector, expected, strict=True):
            self.assertAlmostEqual(got, want, places=5)
        self.assertIsNone(model.embed("zzz qqq"))  # only unknown words

    def test_build_and_search_by_meaning(self) -> None:
        data_dir = self.root / "data"
        (data_dir / "text").mkdir(parents=True)
        (data_dir / "text/7.json").write_text(
            json.dumps({"pages": ["electron orbital electron", "signal handler"]})
        )
        course = {
            **COURSE,
            "files": [{"id": 7, "display_name": "L21.pdf", "updated_at": "v1"}],
            "pages": [],
            "announcements": [],
            "assignment_groups": [],
        }
        snapshot = {"courses": [course]}
        self.assertEqual(canvas_semantic.build(data_dir, snapshot, self.model_dir), 2)
        self.assertEqual(
            canvas_semantic.build(data_dir, snapshot, self.model_dir), 0
        )  # unchanged
        index = canvas_semantic.Index(data_dir, self.model_dir)
        [(similarity, info)] = index.search("orbital", {101}, 1)
        self.assertEqual((info["file_id"], info["page_number"]), (7, 1))
        self.assertGreater(similarity, 0.9)
        hits = canvas_data.search_materials(
            snapshot, "signal handler", semantic=index.search, mode="hybrid"
        )
        self.assertEqual(hits[0]["page_number"], 2)
        self.assertEqual(hits[0]["match"], "semantic")  # no keyword text loader given
        self.assertEqual(index.search("orbital", {999}, 5), [])  # other course

    def test_abstains_on_unknown_words_and_collapses_duplicates(self) -> None:
        data_dir = self.root / "data"
        (data_dir / "text").mkdir(parents=True)
        same = "electron orbital electron"
        (data_dir / "text/7.json").write_text(json.dumps({"pages": [same]}))
        (data_dir / "text/8.json").write_text(json.dumps({"pages": ["signal", same]}))
        course = {
            **COURSE,
            "files": [
                {"id": 7, "display_name": "L21.pdf", "updated_at": "v1"},
                {"id": 8, "display_name": "L16-L29.pdf", "updated_at": "v1"},
            ],
            "pages": [],
            "announcements": [],
            "assignment_groups": [],
        }
        canvas_semantic.build(data_dir, {"courses": [course]}, self.model_dir)
        index = canvas_semantic.Index(data_dir, self.model_dir)
        self.assertEqual(index.search("zzzxqv qqq", {101}, 5), [])
        hits = index.search("orbital", {101}, 5)
        self.assertEqual(len(hits), 1)
        _, info = hits[0]
        self.assertEqual(info["confidence"], "high")
        self.assertEqual(
            [d["file_id"] for d in info["also_in"]], [8 if info["file_id"] == 7 else 7]
        )

    def test_model_with_another_digest_is_refused(self) -> None:
        canvas_semantic.FILES = {"tokenizer.json": "0" * 64}
        original = canvas_semantic.urllib.request.urlopen
        canvas_semantic.urllib.request.urlopen = lambda url, timeout: io.BytesIO(
            b"tampered"
        )
        self.addCleanup(setattr, canvas_semantic.urllib.request, "urlopen", original)
        with self.assertRaisesRegex(RuntimeError, "digest check"):
            canvas_semantic.ensure_model(self.model_dir)


class TokenScriptTests(unittest.TestCase):
    def test_secret_shape(self) -> None:
        secret = json.loads(canvas_token.render_secret("abc", dt.date(2026, 12, 29)))
        self.assertEqual(
            secret["metadata"], {"name": "canvas-api-token", "namespace": "canvas"}
        )
        self.assertEqual(
            secret["stringData"], {"token": "abc", "expires": "2026-12-29"}
        )

    def test_kustomization_listing_is_idempotent(self) -> None:
        text = "kind: Kustomization\nresources:\n  - a.yaml\n  - b.yaml\n"
        once = canvas_token.list_secret(text, "canvas-api-token.sops.yaml")
        self.assertTrue(once.endswith("  - b.yaml\n  - canvas-api-token.sops.yaml\n"))
        self.assertEqual(
            canvas_token.list_secret(once, "canvas-api-token.sops.yaml"), once
        )

    def test_expiry_defaults_to_the_policy_cap(self) -> None:
        today = dt.date(2026, 11, 29)
        self.assertEqual(canvas_token.parse_expiry("", today), dt.date(2026, 12, 29))
        with self.assertRaises(ValueError):
            canvas_token.parse_expiry("2026-11-01", today)


class ManifestTests(unittest.TestCase):
    def test_configmap_ships_every_app_module(self) -> None:
        kustomization = yaml.safe_load(
            (ROOT / "gitops/canvas/kustomization.yaml").read_text()
        )
        generators = {g["name"]: g for g in kustomization["configMapGenerator"]}
        shipped = {Path(f).name for f in generators["canvas-code"]["files"]}
        self.assertEqual(shipped, {p.name for p in APP.glob("*.py")})
        # Every vendored wheel is listed in the manifest with its digest.
        vendor = ROOT / "gitops/canvas/vendor"
        manifest = json.loads((vendor / "manifest.json").read_text())
        deps = {Path(f).name for f in generators["canvas-dependencies"]["files"]}
        self.assertEqual(deps, {"manifest.json"} | {d["filename"] for d in manifest})
        for dependency in manifest:
            digest = hashlib.sha256((vendor / dependency["filename"]).read_bytes())
            self.assertEqual(digest.hexdigest(), dependency["sha256"])

    def test_pod_has_no_api_access_and_only_metrics_ingress(self) -> None:
        docs = list(
            yaml.safe_load_all((ROOT / "gitops/canvas/workload.yaml").read_text())
        )
        [deployment] = [d for d in docs if d["kind"] == "Deployment"]
        self.assertFalse(
            deployment["spec"]["template"]["spec"]["automountServiceAccountToken"]
        )
        policy = yaml.safe_load(
            (ROOT / "gitops/canvas/network-policy.yaml").read_text()
        )
        metrics, mcp = policy["spec"]["ingress"]
        self.assertEqual(metrics["ports"], [{"protocol": "TCP", "port": 9464}])
        self.assertEqual(mcp["ports"], [{"protocol": "TCP", "port": 8080}])
        # The tunnel pods only: the LAN gateway shares their namespace.
        [source] = mcp["from"]
        self.assertEqual(source["podSelector"], {"matchLabels": {"app": "cloudflared"}})

    def test_http_mcp_container_cannot_write_the_cache(self) -> None:
        docs = list(
            yaml.safe_load_all((ROOT / "gitops/canvas/workload.yaml").read_text())
        )
        [deployment] = [d for d in docs if d["kind"] == "Deployment"]
        containers = deployment["spec"]["template"]["spec"]["containers"]
        [http] = [c for c in containers if c["name"] == "mcp-http"]
        mounts = {m["name"]: m for m in http["volumeMounts"]}
        self.assertTrue(mounts["data"]["readOnly"])
        self.assertNotIn("credentials", mounts)


# Throwaway 1024-bit test key (e = 65537); it signs fixtures only.
TEST_N = 0x841CC08A18E6F3149373262234AC4316416FF12E6E4A86D3DA59770A4311125358DE34372EFDAF211CE153FDB1287B1A71303F34F09DBF2950B70FCBD9B1997F28A263783A81EBB218470A6BE7B89795B4AB54D0FCA1A59DFC47B5E5A032CF575BE585A7E25FD68D47BF25CFFC0683D371C44B3B1EEE55AA6134A6DDA5F24541
TEST_D = 0x7421FA36EB1109998ACC6C37216A5446DA1B173E2381ABE7CB475DD74D815244A6181E7A6BFA60DA90D29ACCA5D0D9F6328DA0E25EA9AC831B0AF0FDD74DC189AFA940EB5E3EBB9DAD9358369466936250A0986480A618DFB67F5CD4DB133FD30B1F5320B3D2DD8AE0F2161A87CF36510E2D8AEF78D2A662B78A4827B6394801
TEAM = "team.example.com"
OWNER = "owner@example.org"
CLOCK = 1_800_000_000.0


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def access_token(claims: dict[str, Any], kid: str = "k1", d: int = TEST_D) -> str:
    """Sign like Access does: RS256, PKCS#1 v1.5 over SHA-256."""
    header = _b64(json.dumps({"alg": "RS256", "kid": kid}).encode())
    payload = _b64(json.dumps(claims).encode())
    size = (TEST_N.bit_length() + 7) // 8
    digest = (
        canvas_access.SHA256_PREFIX
        + hashlib.sha256(f"{header}.{payload}".encode()).digest()
    )
    block = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    signature = pow(int.from_bytes(block, "big"), d, TEST_N).to_bytes(size, "big")
    return f"{header}.{payload}.{_b64(signature)}"


def owner_claims(**overrides: Any) -> dict[str, Any]:
    return {
        "iss": f"https://{TEAM}",
        "aud": ["app-aud"],
        "email": OWNER,
        "exp": CLOCK + 600,
        "iat": CLOCK,
        **overrides,
    }


class AccessVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fetches = 0

        def fetch(team: str) -> dict[str, tuple[int, int]]:
            self.assertEqual(team, TEAM)
            self.fetches += 1
            return {"k1": (TEST_N, 65537)}

        self.verifier = canvas_access.AccessVerifier(
            TEAM, {OWNER}, fetch=fetch, clock=lambda: CLOCK
        )

    def denied(self, token: str | None) -> str:
        with self.assertRaises(canvas_access.AccessDenied) as caught:
            self.verifier.verify(token)
        return str(caught.exception)

    def test_accepts_the_owner(self) -> None:
        claims = self.verifier.verify(access_token(owner_claims()))
        self.assertEqual(claims["email"], OWNER)

    def test_email_match_ignores_case(self) -> None:
        self.verifier.verify(access_token(owner_claims(email=OWNER.upper())))

    def test_rejects_tampered_payload(self) -> None:
        header, _, signature = access_token(owner_claims()).split(".")
        forged = _b64(json.dumps(owner_claims(email="evil@example.org")).encode())
        self.assertEqual(
            self.denied(f"{header}.{forged}.{signature}"), "bad token signature"
        )

    def test_rejects_a_token_signed_by_another_key(self) -> None:
        self.assertEqual(
            self.denied(access_token(owner_claims(), d=TEST_D - 2)),
            "bad token signature",
        )

    def test_rejects_missing_malformed_and_unsigned_tokens(self) -> None:
        self.assertIn("no Cloudflare Access token", self.denied(None))
        self.assertEqual(self.denied("a.b"), "malformed token")
        none_alg = _b64(json.dumps({"alg": "none", "kid": "k1"}).encode())
        body = _b64(json.dumps(owner_claims()).encode())
        self.assertEqual(
            self.denied(f"{none_alg}.{body}."), "unexpected token algorithm"
        )

    def test_rejects_wrong_issuer_expiry_and_identity(self) -> None:
        self.assertEqual(
            self.denied(
                access_token(owner_claims(iss="https://other.cloudflareaccess.com"))
            ),
            "token from another Access team",
        )
        self.assertEqual(
            self.denied(access_token(owner_claims(exp=CLOCK - 120))), "token expired"
        )
        self.assertEqual(
            self.denied(access_token(owner_claims(email="friend@example.org"))),
            "identity not allowed",
        )
        # Service tokens carry no email.
        self.assertEqual(
            self.denied(access_token(owner_claims(email=None, common_name="svc"))),
            "identity not allowed",
        )

    def test_audience_is_enforced_when_configured(self) -> None:
        self.verifier.audience = "app-aud"
        self.verifier.verify(access_token(owner_claims()))
        self.assertEqual(
            self.denied(access_token(owner_claims(aud=["other"]))),
            "token for another Access application",
        )

    def test_unknown_key_refetches_at_most_once_a_minute(self) -> None:
        self.verifier.verify(access_token(owner_claims()))
        self.assertEqual(self.fetches, 1)
        self.assertIn(
            "unknown key", self.denied(access_token(owner_claims(), kid="k2"))
        )
        self.assertIn(
            "unknown key", self.denied(access_token(owner_claims(), kid="k2"))
        )
        self.assertEqual(self.fetches, 1)

    def test_rs256_rejects_signatures_of_the_wrong_length(self) -> None:
        self.assertFalse(canvas_access.verify_rs256(b"x", b"\x01" * 10, TEST_N, 65537))


class HttpTransportTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data = Path(temporary.name)
        (data / "snapshot.json").write_text(
            json.dumps(
                {"schema": canvas_data.SCHEMA, "courses": [COURSE], "missing": []}
            )
        )
        self.server = canvas_mcp.Server(data, clock=lambda: NOW)
        self.verifier = canvas_access.AccessVerifier(
            TEAM, {OWNER}, fetch=lambda _: {"k1": (TEST_N, 65537)}, clock=lambda: CLOCK
        )
        self.token = access_token(owner_claims())

    def post(self, message: Any, token: str | None = None) -> tuple[int, Any]:
        headers = {"cf-access-jwt-assertion": token} if token else {}
        status, _, body = canvas_mcp.http_exchange(
            self.server,
            self.verifier,
            "POST",
            "/mcp",
            headers,
            json.dumps(message).encode(),
        )
        return status, json.loads(body) if body else None

    def test_requires_an_access_token(self) -> None:
        status, body = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "unauthorized")

    def test_tool_call_over_http(self) -> None:
        status, body = self.post(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "list_courses", "arguments": {}},
            },
            self.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["id"], 7)
        courses = json.loads(body["result"]["content"][0]["text"])["result"]
        self.assertEqual([c["id"] for c in courses], [101])

    def test_notifications_get_202_and_other_routes_are_closed(self) -> None:
        status, body = self.post(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, self.token
        )
        self.assertEqual((status, body), (202, None))
        get = canvas_mcp.http_exchange(
            self.server, self.verifier, "GET", "/mcp", {}, b""
        )
        self.assertEqual(get[:2], (405, {"Allow": "POST"}))
        other = canvas_mcp.http_exchange(
            self.server, self.verifier, "POST", "/x", {}, b""
        )
        self.assertEqual(other[0], 404)
        health = canvas_mcp.http_exchange(
            self.server, self.verifier, "GET", "/healthz", {}, b""
        )
        self.assertEqual(health[0], 200)

    def test_bad_json_and_oversized_bodies(self) -> None:
        headers = {"cf-access-jwt-assertion": self.token}
        bad = canvas_mcp.http_exchange(
            self.server, self.verifier, "POST", "/mcp", headers, b"{"
        )
        self.assertEqual(bad[0], 400)
        big = b" " * (canvas_mcp.MAX_REQUEST_BYTES + 1)
        huge = canvas_mcp.http_exchange(
            self.server, self.verifier, "POST", "/mcp", headers, big
        )
        self.assertEqual(huge[0], 413)


if __name__ == "__main__":
    unittest.main()
