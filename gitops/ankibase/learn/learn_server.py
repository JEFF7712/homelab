"""Learning MCP server and card inbox (docs/runbooks/learning.md).

Runs beside AnkiBase in its pod, because Anki's engine listens on loopback.
AI clients can only propose cards: approval happens on the inbox page, which
is not reachable through any MCP tool.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from learn_access import AccessDenied, AccessVerifier
from learn_anki import (
    CARD_DECK,
    Anki,
    AnkiError,
    release_cards,
    sync_checks,
    to_html,
    to_text,
)
from learn_store import ASSISTANCE, KINDS, RESULTS, Store, StoreError, similar_names

VERSION = "1.3.1"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_REQUEST_BYTES = 4 * 1024 * 1024
TICK_SECONDS = 600
SYNC_SECONDS = 60
HERE = Path(__file__).resolve().parent
GUIDE = (HERE / "guide.md").read_text()
JSON_TYPE = {"Content-Type": "application/json"}
PAGE_HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline';"
    " script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
}

TEXT = {"type": "string"}
COUNT = {"type": "integer"}
OFFSET = {"type": "integer", "minimum": 0, "default": 0}


def count(maximum: int, default: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": 1, "maximum": maximum, "default": default}


def tool(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: tuple[str, ...] = (),
    writes: bool = False,
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": not writes,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    }


TOOLS = [
    tool(
        "get_context",
        "Call first in any learning conversation. Returns tutoring guidance, goals,"
        " due cold checks, and for a topic: prior evidence, misconceptions, related"
        " Anki cards with memory metrics, and related vault notes.",
        {"topic": {**TEXT, "description": "What the user wants to learn now"}},
    ),
    tool(
        "overview",
        "What to study next: due cold checks, topics whose latest result was weak,"
        " vault concepts never tested (most linked first), and calibration. Link"
        " count is not importance: weigh the user's goals first.",
        {
            "tag": {**TEXT, "description": "Vault tag prefix, such as cs/ai/ml"},
            "limit": count(50, 12),
        },
    ),
    tool(
        "get_status",
        "Server version, Anki sync, vault import time, settings, pending cold checks"
        " and every card proposal waiting or queued.",
        {},
    ),
    tool(
        "search_knowledge",
        "Full-text search over the user's Obsidian vault and saved captures. Exact"
        " names rank first. Entries of kind reading may be unread.",
        {"query": TEXT, "limit": count(50, 8), "offset": OFFSET},
        ("query",),
    ),
    tool(
        "read_knowledge",
        "Read a vault note or capture in full by the ref from a search result.",
        {"ref": TEXT},
        ("ref",),
    ),
    tool(
        "search_cards",
        "Search the user's Anki cards (Anki search syntax) with lapses, recent"
        " ratings and FSRS memory metrics. Without a query, returns struggling cards."
        " Check truncated and use offset for the rest.",
        {"query": TEXT, "limit": count(50, 15), "offset": OFFSET},
    ),
    tool(
        "log_session",
        "Save what a learning session covered and schedule its delayed cold check."
        " A check already pending on the topic takes the new rubric but is never moved"
        " later.",
        {
            "topic": {
                **TEXT,
                "description": "Short concept name; reuse existing names",
            },
            "summary": TEXT,
            "rubric": {
                **TEXT,
                "description": "What a strong answer to a future unseen problem must"
                " contain. Not shown to the user.",
            },
            "misconceptions": TEXT,
            "source": {**TEXT, "description": "Paper, URL, course or project"},
            "check_in_days": {
                **COUNT,
                "description": "Defaults to the user's setting; use 2 to 3 before a"
                " near deadline",
            },
        },
        ("topic", "summary", "rubric"),
        writes=True,
    ),
    tool(
        "start_cold_check",
        "Begin a delayed check, or report nothing_due. Returns the rubric and prompts already used, so you"
        " can write a new problem. Without arguments, takes the most overdue one.",
        {"check_id": COUNT, "topic": TEXT},
        writes=True,
    ),
    tool(
        "record_evidence",
        "Record one graded attempt. With a check_id it completes that cold check and"
        " schedules the next one.",
        {
            "topic": {**TEXT, "description": "Required unless check_id is given"},
            "check_id": COUNT,
            "kind": {"type": "string", "enum": list(KINDS)},
            "prompt": TEXT,
            "response": {**TEXT, "description": "The user's answer, verbatim"},
            "assistance": {
                "type": "string",
                "enum": list(ASSISTANCE),
                "description": "Most help given before the answer, in this chat",
            },
            "confidence": {
                **COUNT,
                "description": "0-100, asked before grading. Omit if not asked.",
            },
            "result": {"type": "string", "enum": list(RESULTS)},
            "feedback": TEXT,
            "rubric": TEXT,
            "grader": {**TEXT, "description": "Your model name"},
            "next_check_days": COUNT,
        },
        ("kind", "prompt", "response", "assistance", "result", "feedback"),
        writes=True,
    ),
    tool(
        "list_card_formats",
        "List the user's Anki decks and note types with their exact field names and"
        " an example note. Call before proposing cards for an existing deck.",
        {},
    ),
    tool(
        "propose_cards",
        "Put 1 to 10 card drafts in the user's approval inbox. Nothing reaches Anki"
        " until they approve it there. Duplicates of existing notes are skipped and"
        " reported. Plain text; `code`, **bold** and \\( \\) MathJax work.",
        {
            "topic": {**TEXT, "description": "Concept learned; omit for vocabulary"},
            "cards": {
                "type": "array",
                "minItems": 1,
                "maxItems": 10,
                "items": {
                    "type": "object",
                    "properties": {
                        "deck": {
                            **TEXT,
                            "description": f"An existing deck. Default: {CARD_DECK}",
                        },
                        "note_type": {**TEXT, "description": "Default: Basic"},
                        "fields": {
                            "type": "object",
                            "additionalProperties": TEXT,
                            "description": "Field name to text, in the note type's"
                            " order. Basic: Front, Back. Cloze: Text with"
                            " {{c1::...}}, Back Extra.",
                        },
                        "allow_blank": {
                            "type": "array",
                            "items": TEXT,
                            "description": "Fields left empty on purpose; any other"
                            " blank field is refused",
                        },
                        "why": {
                            **TEXT,
                            "description": "Why it is worth years of reviews",
                        },
                        "source": TEXT,
                    },
                    "required": ["fields"],
                    "additionalProperties": False,
                },
            },
        },
        ("cards",),
        writes=True,
    ),
    tool(
        "cancel_proposal",
        "Withdraw a card draft still waiting in the inbox, such as a mistaken one."
        " Cannot touch cards the user has approved.",
        {"proposal_id": COUNT},
        ("proposal_id",),
        writes=True,
    ),
    tool(
        "save_capture",
        "Save a durable insight, term or lesson from an ordinary conversation.",
        {"title": TEXT, "body": TEXT, "source": TEXT, "topic": TEXT},
        ("title", "body"),
        writes=True,
    ),
    tool(
        "update_capture",
        "Correct a saved capture, or archive it so searches no longer return it.",
        {
            "capture_id": COUNT,
            "title": TEXT,
            "body": TEXT,
            "archive": {"type": "boolean"},
        },
        ("capture_id",),
        writes=True,
    ),
    tool(
        "update_settings",
        "Change the user's learning goals, daily new-note limit or default days"
        " until a first cold check. Only when they ask.",
        {
            "goals": TEXT,
            "daily_new_notes": {
                **COUNT,
                "description": "Notes released to Anki a day. One note can make"
                " several cards.",
            },
            "first_check_days": COUNT,
        },
        writes=True,
    ),
]
TOOL_INDEX = {entry["name"]: entry for entry in TOOLS}
JSON_TYPES = {"string": str, "integer": int, "array": list, "boolean": bool}
CARD_KEYS = {"deck", "note_type", "fields", "why", "source", "allow_blank"}
# Extras on Anki's stock note types, which are normally empty.
OPTIONAL_FIELDS = {"Back Extra", "Add Reverse"}


def normal(text: str) -> str:
    """Text as Anki would show it, ignoring case and spacing."""
    return " ".join(to_text(to_html(text)).casefold().split())


def check_card(card: Any) -> dict[str, Any]:
    if not isinstance(card, dict) or set(card) - CARD_KEYS:
        raise StoreError(f"a card takes {', '.join(sorted(CARD_KEYS))}")
    fields = card.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise StoreError("a card needs fields, such as Front and Back")
    texts = [card.get(key) for key in CARD_KEYS - {"fields", "allow_blank"}]
    if not all(isinstance(text, str | None) for text in texts) or not all(
        isinstance(text, str) for text in fields.values()
    ):
        raise StoreError("card values must be text")
    blank = card.get("allow_blank") or []
    if not isinstance(blank, list) or not all(isinstance(name, str) for name in blank):
        raise StoreError("allow_blank must be a list of field names")
    return {
        **card,
        "deck": card.get("deck") or CARD_DECK,
        "note_type": card.get("note_type") or "Basic",
        "fields": {name: text.strip() for name, text in fields.items()},
    }


def check_arguments(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Refuse unknown, missing or mistyped arguments; drop explicit nulls."""
    schema = TOOL_INDEX[name]["inputSchema"]
    args = {key: value for key, value in args.items() if value is not None}
    for key in schema["required"]:
        if key not in args:
            raise StoreError(f"missing argument {key}")
    for key, value in args.items():
        if key not in schema["properties"]:
            raise StoreError(f"unknown argument {key}")
        rule = schema["properties"][key]
        if not isinstance(value, JSON_TYPES[rule["type"]]) or (
            isinstance(value, bool) and rule["type"] != "boolean"
        ):
            raise StoreError(f"{key} must be {rule['type']}")
        if value < rule.get("minimum", value) or value > rule.get("maximum", value):
            high = f" to {rule['maximum']}" if "maximum" in rule else " or more"
            raise StoreError(f"{key} must be {rule['minimum']}{high}")
    return args


class App:
    def __init__(self, store: Store, anki: Anki, public_url: str, chat_url: str):
        self.store = store
        self.anki = anki
        self.public_url = public_url
        self.chat_url = chat_url
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.anki_problem: str | None = None
        self.synced_at: dt.datetime | None = None

    def tick(self) -> None:
        """Push approved cards and due checks into Anki."""
        with self.lock:
            try:
                changed = release_cards(self.store, self.anki)
                changed += sync_checks(self.store, self.anki, self.chat_url)
                self.anki_problem = self.sync(0) if changed else None
            except AnkiError as error:
                self.anki_problem = str(error)
            if self.anki_problem:
                print(f"anki: {self.anki_problem}", file=sys.stderr, flush=True)

    def sync(self, max_age: int) -> str | None:
        """Sync unless a good one is recent enough. Returns a problem, if any."""
        now = self.store.now()
        if self.synced_at and (now - self.synced_at).total_seconds() < max_age:
            return None
        problem = self.anki.sync()
        if problem is None:
            self.synced_at = now
        return problem

    def run_ticks(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the loop must outlive one bad pass
                traceback.print_exc(file=sys.stderr)
            self.wake.wait(TICK_SECONDS)
            self.wake.clear()

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name not in TOOL_INDEX:
            raise StoreError(f"unknown tool {name}")
        args = check_arguments(name, args)
        with self.lock:
            result = getattr(self, f"tool_{name}")(**args)
        if TOOL_INDEX[name]["annotations"]["readOnlyHint"] is False:
            self.wake.set()
        return result

    def tool_get_context(self, topic: str | None = None) -> dict[str, Any]:
        settings = self.store.settings()
        context: dict[str, Any] = {
            "guide": GUIDE,
            "today": self.store.today().isoformat(),
            "goals": settings["goals"] or "not set; ask once, then update_settings",
            "due_cold_checks": self.store.due_checks(),
            "notes_waiting_for_approval": len(self.store.proposals("proposed")),
            "inbox": self.public_url,
        }
        if topic:
            context["record"] = self.store.topic_record(topic)
            if context["record"] is None:
                context["similar_topics_with_history"] = self.store.related_topics(
                    topic
                )
            context["related_knowledge"] = self.store.search(topic, 6)
            # Anki being down must not stop a lesson.
            try:
                self.sync(SYNC_SECONDS)
                context["related_cards"] = self.anki.about(self.store.names(topic), 8)
            except AnkiError as error:
                context["related_cards"] = {"problem": str(error)}
        return context

    def tool_overview(self, tag: str | None = None, limit: int = 12) -> dict[str, Any]:
        return self.store.overview(tag, limit)

    def tool_get_status(self) -> dict[str, Any]:
        problem = self.sync(SYNC_SECONDS)
        return {
            "version": VERSION,
            "anki": {
                "ok": problem is None,
                "problem": problem or self.anki_problem,
                "last_sync": self.synced_at
                and self.synced_at.isoformat("T", "seconds"),
            },
            **self.store.status(),
        }

    def tool_search_knowledge(
        self, query: str, limit: int = 8, offset: int = 0
    ) -> dict[str, Any]:
        return self.store.search(query, limit, offset)

    def tool_read_knowledge(self, ref: str) -> dict[str, Any]:
        return self.store.read(ref)

    def tool_search_cards(
        self, query: str | None = None, limit: int = 15, offset: int = 0
    ) -> dict[str, Any]:
        problem = self.sync(SYNC_SECONDS)
        found = (
            self.anki.search(query, limit, offset)
            if query
            else self.anki.struggling(limit, offset)
        )
        return {**found, **({"sync_problem": problem} if problem else {})}

    def tool_log_session(self, **args: Any) -> dict[str, Any]:
        return self.store.log_session(**args)

    def tool_start_cold_check(self, **args: Any) -> dict[str, Any]:
        check = self.store.start_check(**args)
        if "check_id" not in check:
            return check
        return {
            **check,
            "instructions": "Write a new problem. Do not teach, hint or reveal the"
            " rubric before the answer and a confidence rating.",
        }

    def tool_record_evidence(self, topic: str | None = None, **args: Any) -> dict:
        return self.store.record_evidence(topic, **args)

    def tool_propose_cards(
        self, cards: list[dict[str, Any]], topic: str | None = None
    ) -> dict[str, Any]:
        """Save the good drafts and say why each of the others was left out."""
        if not 1 <= len(cards) <= 10:
            raise StoreError("propose 1 to 10 cards at a time")
        waiting = {
            self.identity(card) for card in self.store.proposals("proposed", "approved")
        }
        fresh, duplicates, refused, warnings = [], [], [], []
        known: dict[str, list[str]] = {}
        for number, draft in enumerate(cards, 1):
            try:
                card = check_card(draft)
            except StoreError as error:
                refused.append({"card": number, "error": str(error)})
                continue
            kind = card["note_type"]
            problem = self.anki.problem(card["deck"], kind, card["fields"])
            if problem and "duplicate" not in problem:
                refused.append({"card": number, "error": problem})
                continue
            # A note is identified by its type's first field, whatever order the
            # client sent them in.
            order = self.anki.action("modelFieldNames", modelName=kind)
            card["fields"] = {
                name: card["fields"][name] for name in order if name in card["fields"]
            }
            first = card["fields"].get(order[0], "")
            if not first:
                refused.append({"card": number, "error": f"{order[0]} is empty"})
                continue
            if kind not in known:
                known[kind] = self.anki.first_fields(kind)
            # Anki's own check is case-sensitive.
            taken = {normal(text) for text in known[kind]}
            if problem or self.identity(card) in waiting or normal(first) in taken:
                duplicates.append(first)
                continue
            allowed = OPTIONAL_FIELDS | set(card.get("allow_blank") or [])
            blank = [
                name
                for name in order
                if not card["fields"].get(name) and name not in allowed
            ]
            if blank:
                refused.append(
                    {
                        "card": number,
                        "error": f"blank: {', '.join(blank)}. Fill them, or list any"
                        " left empty on purpose in allow_blank",
                    }
                )
                continue
            card["similar"] = similar_names(first, known[kind])
            if card["similar"]:
                warnings.append({"card": number, "similar_existing": card["similar"]})
            waiting.add(self.identity(card))
            known[kind].append(first)
            fresh.append(card)
        return {
            "proposal_ids": self.store.propose(fresh, topic) if fresh else [],
            "skipped_duplicates": duplicates,
            "refused": refused,
            "warnings": warnings,
            "approve_at": self.public_url,
        }

    @staticmethod
    def identity(card: dict[str, Any]) -> tuple[str, str]:
        return card["note_type"], normal(next(iter(card["fields"].values())))

    def tool_cancel_proposal(self, proposal_id: int) -> dict[str, Any]:
        """Withdraw an undecided draft. Cards the user approved are theirs."""
        states = {
            card["id"]: card["status"]
            for card in self.store.proposals("proposed", "rejected")
        }
        if proposal_id not in states:
            raise StoreError(f"proposal {proposal_id} is not waiting for approval")
        if states[proposal_id] == "proposed":
            self.store.decide(proposal_id, approve=False)
        return {"proposal_id": proposal_id, "status": "rejected"}

    def tool_list_card_formats(self) -> dict[str, Any]:
        return self.anki.formats()

    def tool_save_capture(
        self, title: str, body: str, source: str | None = None, topic: str | None = None
    ) -> dict[str, Any]:
        return self.store.save_capture(title, body, source, topic)

    def tool_update_capture(self, **args: Any) -> dict[str, Any]:
        return self.store.update_capture(**args)

    def tool_update_settings(self, **args: Any) -> dict[str, Any]:
        return self.store.update_settings(**args)

    # Inbox page

    def inbox(self) -> dict[str, Any]:
        with self.lock:
            return {
                "proposed": self.store.proposals("proposed"),
                "queued": self.store.proposals("approved"),
                "daily_new_notes": self.store.settings()["daily_new_notes"],
                "due_checks": self.store.due_checks(),
                "anki_problem": self.anki_problem,
            }

    def decide(self, decision: dict[str, Any]) -> None:
        if not isinstance(decision.get("id"), int) or not isinstance(
            decision.get("approve"), bool
        ):
            raise StoreError("a decision needs an id and approve true or false")
        fields = decision.get("fields")
        if fields is not None and not (
            isinstance(fields, dict)
            and all(isinstance(v, str) for v in fields.values())
        ):
            raise StoreError("fields must be text")
        with self.lock:
            self.store.decide(decision["id"], decision["approve"], fields)
        self.wake.set()


def handle(app: App, message: dict[str, Any]) -> dict[str, Any] | None:
    if "id" not in message:
        return None
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
    method, params = message.get("method"), message.get("params") or {}
    if not isinstance(params, dict):
        reply["error"] = {"code": -32602, "message": "invalid params"}
    elif method == "initialize":
        requested = params.get("protocolVersion")
        reply["result"] = {
            "protocolVersion": requested
            if requested in PROTOCOL_VERSIONS
            else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "learning", "version": VERSION},
            "instructions": "The user's personal learning record. " + GUIDE,
        }
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        arguments = params.get("arguments") or {}
        try:
            if not isinstance(arguments, dict):
                raise StoreError("arguments must be an object")
            result = app.call(str(params.get("name")), arguments)
            reply["result"] = {
                "content": [{"type": "text", "text": json.dumps(result)}],
                "structuredContent": result,
            }
        except (StoreError, AnkiError) as error:
            reply["result"] = {
                "content": [{"type": "text", "text": str(error)}],
                "isError": True,
            }
        except Exception as error:  # noqa: BLE001 - one bad call must not end the session
            traceback.print_exc(file=sys.stderr)
            text = f"{params.get('name')} failed unexpectedly: {type(error).__name__}"
            reply["result"] = {
                "content": [{"type": "text", "text": text}],
                "isError": True,
            }
    else:
        reply["error"] = {"code": -32601, "message": f"method not found: {method}"}
    return reply


def exchange(
    app: App,
    verifier: AccessVerifier,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes,
) -> tuple[int, dict[str, str], bytes]:
    route = path.split("?", 1)[0]
    if route == "/healthz" and method == "GET":
        return 200, {"Content-Type": "text/plain"}, b"ok\n"
    try:
        verifier.verify(headers.get("cf-access-jwt-assertion"))
    except AccessDenied as error:
        denied = {"error": "unauthorized", "detail": str(error)}
        return 401, JSON_TYPE, json.dumps(denied).encode()
    if len(body) > MAX_REQUEST_BYTES:
        return 413, JSON_TYPE, b'{"error": "request too large"}'
    if method == "GET" and route == "/":
        return 200, PAGE_HEADERS, (HERE / "inbox.html").read_bytes()
    if method == "GET" and route == "/api/inbox":
        return 200, JSON_TYPE, json.dumps(app.inbox()).encode()
    if route not in ("/mcp", "/api/decide"):
        return 404, JSON_TYPE, b'{"error": "not found"}'
    if method != "POST":
        return 405, {"Allow": "POST"}, b""
    try:
        message = json.loads(body)
    except ValueError:
        return 400, JSON_TYPE, b'{"error": "invalid JSON"}'
    if route == "/api/decide":
        # The Access cookie rides along on cross-site posts; the page does not.
        if headers.get("sec-fetch-site") != "same-origin":
            return 403, JSON_TYPE, b'{"error": "cross-site request refused"}'
        try:
            app.decide(message if isinstance(message, dict) else {})
        except StoreError as error:
            return 400, JSON_TYPE, json.dumps({"error": str(error)}).encode()
        return 200, JSON_TYPE, b"{}"
    messages = message if isinstance(message, list) else [message]
    replies = [
        reply
        for item in messages
        if isinstance(item, dict) and (reply := handle(app, item)) is not None
    ]
    if not replies:
        return 202, {}, b""
    payload = replies if isinstance(message, list) else replies[0]
    return 200, JSON_TYPE, json.dumps(payload).encode()


def serve(app: App, verifier: AccessVerifier, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def respond(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(length, MAX_REQUEST_BYTES + 1))
            if length > MAX_REQUEST_BYTES:
                self.close_connection = True
            headers = {key.lower(): value for key, value in self.headers.items()}
            status, extra, payload = exchange(
                app, verifier, self.command, self.path, headers, body
            )
            self.send_response(status)
            for key, value in extra.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_DELETE = respond

        def log_message(self, format: str, *args: Any) -> None:
            if not self.path.startswith("/healthz"):
                print(f"{self.command} {self.path.split('?')[0]} {args[1]}", flush=True)

    threading.Thread(target=app.run_ticks, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def engine_key(path: Path) -> str:
    """AnkiBase generates this key; read it per call so a rotation just works."""
    try:
        lines = path.read_text().splitlines()
    except OSError as error:
        raise AnkiError(f"Anki is unreachable: no engine key ({error})") from error
    for line in lines:
        name, _, value = line.partition("=")
        if name.strip() == "ANKICLI_API_KEY":
            return value.strip().strip("\"'")
    raise AnkiError("Anki is unreachable: no engine key")


def main(argv: list[str]) -> None:
    env = os.environ
    database = Path(env.get("LEARN_DB", "/data/learn/learn.db"))
    database.parent.mkdir(parents=True, exist_ok=True)
    store = Store(database)
    if argv[1:2] == ["import-notes"]:
        result = store.import_notes(json.load(sys.stdin), force="--force" in argv)
        print(json.dumps(result))
        return
    key_file = Path(env.get("LEARN_ANKI_ENV", "/data/anki/.env"))
    anki = Anki(
        env.get("LEARN_ANKI_URL", "http://127.0.0.1:8745"),
        env.get("LEARN_ANKI_PROFILE", "Default"),
        lambda: engine_key(key_file),
    )
    app = App(store, anki, env["LEARN_PUBLIC_URL"], env["LEARN_CHAT_URL"])
    verifier = AccessVerifier(
        env["LEARN_ACCESS_TEAM"], set(env["LEARN_ACCESS_EMAILS"].split(","))
    )
    serve(app, verifier, int(env.get("LEARN_PORT", "8080")))


if __name__ == "__main__":
    main(sys.argv)
