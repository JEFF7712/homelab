import base64
import datetime as dt
import fcntl
import hashlib
import importlib
import io
import json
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
        }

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

    def test_no_snapshot_points_at_status(self) -> None:
        (self.data / "snapshot.json").unlink()
        result = self.call("list_courses")
        self.assertTrue(result["isError"])
        self.assertIn("canvas_status", result["content"][0]["text"])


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
        [generator] = kustomization["configMapGenerator"]
        shipped = {Path(f).name for f in generator["files"]}
        self.assertEqual(shipped, {p.name for p in APP.glob("*.py")})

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
