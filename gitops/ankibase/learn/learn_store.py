"""Learning evidence, cold checks, card proposals and vault notes in SQLite.

Nothing here talks to Anki or the network. Scores are never aggregated into a
mastery number: callers get the dated evidence and judge it themselves.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS topics (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, key TEXT NOT NULL UNIQUE,
  note_path TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL REFERENCES topics(id),
  summary TEXT NOT NULL, misconceptions TEXT NOT NULL, source TEXT,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL REFERENCES topics(id),
  session_id INTEGER REFERENCES sessions(id), rubric TEXT NOT NULL,
  due_on TEXT NOT NULL, interval_days INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', started_at TEXT,
  card_due TEXT, nagged_on TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence (
  id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL REFERENCES topics(id),
  check_id INTEGER REFERENCES checks(id), kind TEXT NOT NULL,
  prompt TEXT NOT NULL, response TEXT NOT NULL, assistance TEXT NOT NULL,
  confidence INTEGER, result TEXT NOT NULL, feedback TEXT NOT NULL,
  rubric TEXT, grader TEXT, hours_since_session REAL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS captures (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
  source TEXT, topic_id INTEGER REFERENCES topics(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS card_proposals (
  id INTEGER PRIMARY KEY, deck TEXT NOT NULL, note_type TEXT NOT NULL,
  fields TEXT NOT NULL, why TEXT, source TEXT,
  topic_id INTEGER REFERENCES topics(id),
  status TEXT NOT NULL DEFAULT 'proposed', note_id INTEGER, error TEXT,
  created_at TEXT NOT NULL, decided_at TEXT, released_on TEXT);
CREATE TABLE IF NOT EXISTS notes (
  path TEXT PRIMARY KEY, title TEXT NOT NULL, aliases TEXT NOT NULL,
  tags TEXT NOT NULL, kind TEXT NOT NULL, status TEXT, links TEXT NOT NULL,
  body TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
  ref UNINDEXED, title, body, tokenize='porter unicode61');
"""
# Columns added after the first release, for databases that predate them.
ADDED_COLUMNS = {
    "notes": "meta TEXT NOT NULL DEFAULT '{}'",
    "card_proposals": "similar TEXT",
    "captures": "archived_at TEXT",
}

ASSISTANCE = ("none", "hint", "guided", "shown_answer")
RESULTS = ("correct", "partial", "incorrect")
KINDS = ("recall", "explanation", "problem", "novel_problem", "application")
DEFAULTS = {"daily_new_notes": 5, "first_check_days": 7, "goals": ""}
MAX_INTERVAL = 180
# A check taken this soon after studying measures the session, not retention.
COLD_HOURS = 20
# Search prefers the learner's own concepts to reading-list entries about them.
KIND_WEIGHT = {"concept": 1.0, "capture": 1.0, "project": 0.7, "writing": 0.7}
OTHER_WEIGHT = 0.5
STOPWORDS = set(
    "a an and are as at be by do does for from how i in is it of on or that the"
    " this to was what when where which who why with".split()
)
# An import that drops this share of known notes is a broken vault path.
MAX_IMPORT_LOSS = 0.3


class StoreError(ValueError):
    pass


def topic_key(name: str) -> str:
    return " ".join(re.sub(r"[^\w+#]+", " ", name.casefold()).split())


def next_interval(result: str, previous: int) -> int:
    """Widen after a success, hold back after a miss. A heuristic, not a model."""
    if result == "correct":
        return min(MAX_INTERVAL, max(14, round(previous * 2.5)))
    if result == "partial":
        return max(3, previous // 2)
    return 2


def names_of(title: str, aliases: list[str]) -> set[str]:
    """Every exact name: "Graph Neural Network (GNN)" also answers to each part."""
    names = [title, *aliases]
    match = re.fullmatch(r"(.+?)\s*\(([^()]+)\)", title)
    if match:
        names += match.groups()
    return {topic_key(name) for name in names}


def content_words(text: str) -> list[str]:
    words = dict.fromkeys(re.findall(r"\w+", text.casefold()))
    return ([w for w in words if w not in STOPWORDS] or list(words))[:12]


def similar_names(name: str, others: list[str], cutoff: float = 0.8) -> list[str]:
    """Close spellings, such as Ostensible and Ostensibly, best first."""
    key = topic_key(name)
    scored = []
    for other in others:
        matcher = difflib.SequenceMatcher(None, key, topic_key(other))
        if matcher.quick_ratio() >= cutoff and matcher.ratio() >= cutoff:
            scored.append((matcher.ratio(), other))
    return [other for _, other in sorted(scored, reverse=True)[:3]]


class Store:
    def __init__(
        self,
        path: Path | str,
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now().astimezone(),
    ) -> None:
        self.now = now
        # Callers serialize access; HTTP threads share this one connection.
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        # The container has no writable temporary directory, and replacing the
        # vault notes needs scratch space.
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.executescript(SCHEMA)
        for table, column in ADDED_COLUMNS.items():
            known = {row["name"] for row in self.rows(f"PRAGMA table_info({table})")}
            if column.split()[0] not in known:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")

    def rows(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(sql, args)]

    def one(self, sql: str, *args: Any) -> dict[str, Any] | None:
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def stamp(self) -> str:
        return self.now().isoformat(timespec="seconds")

    def today(self) -> dt.date:
        return self.now().date()

    # Settings

    def settings(self) -> dict[str, Any]:
        stored = {
            r["key"]: json.loads(r["value"])
            for r in self.rows("SELECT * FROM settings")
        }
        return {key: stored.get(key, default) for key, default in DEFAULTS.items()}

    def update_settings(self, **values: Any) -> dict[str, Any]:
        for key, value in values.items():
            if key not in DEFAULTS:
                raise StoreError(f"unknown setting {key}")
            if key != "goals" and not 0 <= int(value) <= 365:
                raise StoreError(f"{key} must be between 0 and 365")
        with self.db:
            for key, value in values.items():
                self.db.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)",
                    (key, json.dumps(value)),
                )
        return self.settings()

    # Topics

    def find_note(self, name: str) -> dict[str, Any] | None:
        key = topic_key(name)
        for note in self.rows(
            "SELECT path, title, aliases FROM notes ORDER BY kind != 'concept', path"
        ):
            if key in names_of(note["title"], json.loads(note["aliases"])):
                return note
        return None

    def names(self, name: str) -> list[str]:
        """The names a concept goes by, for looking it up in Anki."""
        note = self.find_note(name)
        if note is None:
            return [name]
        return sorted({name, *names_of(note["title"], json.loads(note["aliases"]))})

    def related_topics(self, name: str) -> list[str]:
        """Existing topics that may be the same concept under another name."""
        topics = [r["name"] for r in self.rows("SELECT name FROM topics ORDER BY id")]
        words = set(content_words(name))
        shared = [t for t in topics if words & set(content_words(t))]
        close = similar_names(name, topics)
        return [t for t in dict.fromkeys(close + shared) if t != name][:5]

    def find_topic(self, name: str) -> dict[str, Any] | None:
        topic = self.one("SELECT * FROM topics WHERE key = ?", topic_key(name))
        if topic:
            return topic
        note = self.find_note(name)
        if note is None:
            return None
        return self.one("SELECT * FROM topics WHERE note_path = ?", note["path"])

    def topic(self, name: str) -> dict[str, Any]:
        if not topic_key(name):
            raise StoreError("topic must not be empty")
        found = self.find_topic(name)
        if found:
            return found
        note = self.find_note(name)
        title = note["title"] if note else name.strip()
        with self.db:
            self.db.execute(
                "INSERT INTO topics (name, key, note_path, created_at)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (key) DO UPDATE SET"
                " note_path = excluded.note_path",
                (title, topic_key(title), note and note["path"], self.stamp()),
            )
        created = self.one("SELECT * FROM topics WHERE key = ?", topic_key(title))
        assert created is not None
        return created

    def topic_record(self, name: str, limit: int = 6) -> dict[str, Any] | None:
        topic = self.find_topic(name)
        if topic is None:
            return None
        return {
            "topic": topic["name"],
            "vault_note": topic["note_path"],
            "sessions": self.rows(
                "SELECT created_at, summary, misconceptions FROM sessions"
                " WHERE topic_id = ? ORDER BY id DESC LIMIT ?",
                topic["id"],
                limit,
            ),
            "evidence": [
                self.judge(row)
                for row in self.rows(
                    "SELECT * FROM evidence WHERE topic_id = ?"
                    " ORDER BY id DESC LIMIT ?",
                    topic["id"],
                    limit,
                )
            ],
            "next_check": self.one(
                "SELECT id AS check_id, due_on FROM checks"
                " WHERE topic_id = ? AND status = 'pending'",
                topic["id"],
            ),
        }

    @staticmethod
    def judge(row: dict[str, Any]) -> dict[str, Any]:
        """Evidence plus whether it can count as independent, delayed performance."""
        gap = row["hours_since_session"]
        return {
            "evidence_id": row["id"],
            "at": row["created_at"],
            "kind": row["kind"],
            "result": row["result"],
            "assistance": row["assistance"],
            "confidence": row["confidence"],
            "prompt": row["prompt"],
            "feedback": row["feedback"],
            "independent_and_delayed": row["assistance"] == "none"
            and gap is not None
            and gap >= COLD_HOURS,
        }

    # Sessions, checks and evidence

    def log_session(
        self,
        topic: str,
        summary: str,
        rubric: str,
        misconceptions: str = "",
        source: str | None = None,
        check_in_days: int | None = None,
    ) -> dict[str, Any]:
        if not summary.strip() or not rubric.strip():
            raise StoreError("summary and rubric must not be empty")
        days = check_in_days
        if days is None:
            days = int(self.settings()["first_check_days"])
        if not 1 <= days <= MAX_INTERVAL:
            raise StoreError(f"check_in_days must be 1 to {MAX_INTERVAL}")
        related = [] if self.find_topic(topic) else self.related_topics(topic)
        record = self.topic(topic)
        repeat = self.one(
            "SELECT id FROM sessions WHERE topic_id = ? AND summary = ?",
            record["id"],
            summary,
        )
        if repeat:
            return {
                "topic": record["name"],
                "session_id": repeat["id"],
                "already_saved": True,
            }
        with self.db:
            session = self.db.execute(
                "INSERT INTO sessions"
                " (topic_id, summary, misconceptions, source, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (record["id"], summary, misconceptions, source, self.stamp()),
            ).lastrowid
            check = self._schedule(record["id"], session, rubric, days)
        return {
            "topic": record["name"],
            "session_id": session,
            **check,
            **({"similar_existing_topics": related} if related else {}),
        }

    def _schedule(
        self, topic_id: int, session_id: int | None, rubric: str, days: int
    ) -> dict[str, Any]:
        """One pending check per topic. Studying again updates what it covers but
        never moves it later, or regular study would postpone it forever. It only
        skips today, since a check right after studying is not cold."""
        due = (self.today() + dt.timedelta(days=days)).isoformat()
        pending = self.one(
            "SELECT * FROM checks WHERE topic_id = ? AND status = 'pending'", topic_id
        )
        if pending:
            tomorrow = (self.today() + dt.timedelta(days=1)).isoformat()
            if pending["due_on"] <= due:
                due = max(pending["due_on"], tomorrow)
                days = pending["interval_days"]
            self.db.execute(
                "UPDATE checks SET session_id = COALESCE(?, session_id), rubric = ?,"
                " due_on = ?, interval_days = ?, started_at = NULL, nagged_on = NULL"
                " WHERE id = ?",
                (session_id, rubric, due, days, pending["id"]),
            )
            return {"check_id": pending["id"], "check_due": due}
        check = self.db.execute(
            "INSERT INTO checks"
            " (topic_id, session_id, rubric, due_on, interval_days, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (topic_id, session_id, rubric, due, days, self.stamp()),
        ).lastrowid
        return {"check_id": check, "check_due": due}

    def due_checks(self) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT checks.id AS check_id, topics.name AS topic, due_on FROM checks"
            " JOIN topics ON topics.id = topic_id"
            " WHERE checks.status = 'pending' AND due_on <= ? ORDER BY due_on",
            self.today().isoformat(),
        )

    def start_check(
        self, check_id: int | None = None, topic: str | None = None
    ) -> dict[str, Any]:
        if check_id is None:
            if topic:
                found = self.find_topic(topic)
                pending = found and self.one(
                    "SELECT id FROM checks WHERE topic_id = ? AND status = 'pending'",
                    found["id"],
                )
                if not pending:
                    raise StoreError(f"no cold check is scheduled for {topic!r}")
                check_id = pending["id"]
            else:
                due = self.due_checks()
                if not due:
                    upcoming = self.one(
                        "SELECT MIN(due_on) AS next_due FROM checks"
                        " WHERE status = 'pending'"
                    )
                    return {"status": "nothing_due", **(upcoming or {})}
                check_id = due[0]["check_id"]
        check = self.one(
            "SELECT checks.*, topics.name AS topic FROM checks"
            " JOIN topics ON topics.id = topic_id WHERE checks.id = ?",
            check_id,
        )
        if check is None or check["status"] != "pending":
            raise StoreError(f"check {check_id} is not pending")
        with self.db:
            self.db.execute(
                "UPDATE checks SET started_at = ? WHERE id = ?",
                (self.stamp(), check_id),
            )
        used = self.rows(
            "SELECT prompt FROM evidence WHERE topic_id = ? ORDER BY id DESC LIMIT 10",
            check["topic_id"],
        )
        return {
            "check_id": check_id,
            "topic": check["topic"],
            "due_on": check["due_on"],
            "rubric": check["rubric"],
            "already_used_prompts": [row["prompt"] for row in used],
        }

    def record_evidence(
        self,
        topic: str | None,
        kind: str,
        prompt: str,
        response: str,
        assistance: str,
        result: str,
        feedback: str,
        confidence: int | None = None,
        check_id: int | None = None,
        rubric: str | None = None,
        grader: str | None = None,
        next_check_days: int | None = None,
    ) -> dict[str, Any]:
        for label, value, allowed in (
            ("kind", kind, KINDS),
            ("assistance", assistance, ASSISTANCE),
            ("result", result, RESULTS),
        ):
            if value not in allowed:
                raise StoreError(f"{label} must be one of {', '.join(allowed)}")
        if confidence is not None and not 0 <= confidence <= 100:
            raise StoreError("confidence must be 0 to 100")
        if not prompt.strip() or not response.strip():
            raise StoreError("prompt and the learner's response must not be empty")
        if next_check_days is not None and not 1 <= next_check_days <= MAX_INTERVAL:
            raise StoreError(f"next_check_days must be 1 to {MAX_INTERVAL}")
        # A client that retries after a lost reply must not record twice.
        repeat = self.one(
            "SELECT id FROM evidence WHERE prompt = ? AND response = ?"
            " AND assistance = ? AND check_id IS ? AND created_at >= ?",
            prompt,
            response,
            assistance,
            check_id,
            (self.now() - dt.timedelta(hours=1)).isoformat(timespec="seconds"),
        )
        if repeat:
            return {"evidence_id": repeat["id"], "already_saved": True}
        check = None
        if check_id is not None:
            check = self.one("SELECT * FROM checks WHERE id = ?", check_id)
            if check is None or check["status"] != "pending":
                raise StoreError(f"check {check_id} is not pending")
            if not check["started_at"]:
                raise StoreError("call start_cold_check before recording its result")
            topic_id = check["topic_id"]
        elif topic:
            topic_id = self.topic(topic)["id"]
        else:
            raise StoreError("give a topic or a check_id")
        last = self.one(
            "SELECT created_at FROM sessions WHERE topic_id = ? ORDER BY id DESC",
            topic_id,
        )
        gap = None
        if last:
            elapsed = self.now() - dt.datetime.fromisoformat(last["created_at"])
            gap = round(elapsed.total_seconds() / 3600, 1)
        reply: dict[str, Any] = {}
        with self.db:
            row_id = self.db.execute(
                "INSERT INTO evidence (topic_id, check_id, kind, prompt, response,"
                " assistance, confidence, result, feedback, rubric, grader,"
                " hours_since_session, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    topic_id,
                    check_id,
                    kind,
                    prompt,
                    response,
                    assistance,
                    confidence,
                    result,
                    feedback,
                    rubric or (check and check["rubric"]),
                    grader,
                    gap,
                    self.stamp(),
                ),
            ).lastrowid
            if check:
                self.db.execute(
                    "UPDATE checks SET status = 'done' WHERE id = ?", (check_id,)
                )
                # Help on a cold check means the knowledge was not independent.
                outcome = result
                if result == "correct" and assistance != "none":
                    outcome = "partial"
                days = next_check_days or next_interval(outcome, check["interval_days"])
                reply = self._schedule(topic_id, None, check["rubric"], days)
        row = self.one("SELECT * FROM evidence WHERE id = ?", row_id)
        assert row is not None
        judged = self.judge(row)
        return {
            "evidence_id": row_id,
            "independent_and_delayed": judged["independent_and_delayed"],
            **({"next_check": reply} if reply else {}),
        }

    # Captures and proposals

    def save_capture(
        self, title: str, body: str, source: str | None, topic: str | None
    ) -> dict[str, Any]:
        if not title.strip() or not body.strip():
            raise StoreError("title and body must not be empty")
        repeat = self.one(
            "SELECT id FROM captures WHERE title = ? AND body = ?"
            " AND archived_at IS NULL",
            title,
            body,
        )
        if repeat:
            return {"capture_id": repeat["id"], "already_saved": True}
        topic_id = self.topic(topic)["id"] if topic else None
        with self.db:
            capture = self.db.execute(
                "INSERT INTO captures (title, body, source, topic_id, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (title, body, source, topic_id, self.stamp()),
            ).lastrowid
            self.db.execute(
                "INSERT INTO search VALUES (?, ?, ?)",
                (f"capture:{capture}", title, body),
            )
        return {"capture_id": capture}

    def update_capture(
        self,
        capture_id: int,
        title: str | None = None,
        body: str | None = None,
        archive: bool = False,
    ) -> dict[str, Any]:
        """Correct a capture, or archive it: kept in the table, out of search."""
        capture = self.one(
            "SELECT * FROM captures WHERE id = ? AND archived_at IS NULL", capture_id
        )
        if capture is None:
            raise StoreError(f"no capture {capture_id}")
        title = capture["title"] if title is None else title
        body = capture["body"] if body is None else body
        if not title.strip() or not body.strip():
            raise StoreError("title and body must not be empty")
        ref = f"capture:{capture_id}"
        with self.db:
            self.db.execute(
                "UPDATE captures SET title = ?, body = ?, archived_at = ? WHERE id = ?",
                (title, body, self.stamp() if archive else None, capture_id),
            )
            self.db.execute("DELETE FROM search WHERE ref = ?", (ref,))
            if not archive:
                self.db.execute(
                    "INSERT INTO search VALUES (?, ?, ?)", (ref, title, body)
                )
        return {"capture_id": capture_id, "archived": archive}

    def propose(self, cards: list[dict[str, Any]], topic: str | None) -> list[int]:
        """Save drafts the caller has already checked against Anki."""
        topic_id = self.topic(topic)["id"] if topic else None
        saved = []
        with self.db:
            for card in cards:
                row = self.db.execute(
                    "INSERT INTO card_proposals"
                    " (deck, note_type, fields, why, source, similar, topic_id,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        card["deck"],
                        card["note_type"],
                        json.dumps(card["fields"]),
                        card.get("why"),
                        card.get("source"),
                        ", ".join(card.get("similar", [])) or None,
                        topic_id,
                        self.stamp(),
                    ),
                )
                assert row.lastrowid is not None
                saved.append(row.lastrowid)
        return saved

    def proposals(self, *statuses: str) -> list[dict[str, Any]]:
        marks = ", ".join("?" * len(statuses))
        cards = self.rows(
            "SELECT card_proposals.*, topics.name AS topic FROM card_proposals"
            f" LEFT JOIN topics ON topics.id = topic_id WHERE status IN ({marks})"
            " ORDER BY card_proposals.id",
            *statuses,
        )
        for card in cards:
            card["fields"] = json.loads(card["fields"])
        return cards

    def decide(
        self, proposal_id: int, approve: bool, fields: dict[str, str] | None = None
    ) -> None:
        card = self.one("SELECT * FROM card_proposals WHERE id = ?", proposal_id)
        if card is None or card["status"] not in ("proposed", "approved"):
            raise StoreError("this card was already decided")
        saved = json.loads(card["fields"])
        if fields is None:
            fields = saved
        if set(fields) != set(saved):
            raise StoreError("the card's fields do not match its note type")
        fields = {name: fields[name].strip() for name in saved}
        first = next(iter(fields))
        if approve and not fields[first]:
            raise StoreError(f"{first} must not be empty")
        with self.db:
            self.db.execute(
                "UPDATE card_proposals SET status = ?, fields = ?, error = NULL,"
                " decided_at = ? WHERE id = ?",
                (
                    "approved" if approve else "rejected",
                    json.dumps(fields),
                    self.stamp(),
                    proposal_id,
                ),
            )

    def releasable(self) -> list[dict[str, Any]]:
        used = self.one(
            "SELECT COUNT(*) AS n FROM card_proposals WHERE released_on = ?",
            self.today().isoformat(),
        )
        assert used is not None
        room = int(self.settings()["daily_new_notes"]) - used["n"]
        return self.proposals("approved")[: max(0, room)]

    def mark_released(self, proposal_id: int, note_id: int) -> None:
        with self.db:
            self.db.execute(
                "UPDATE card_proposals SET status = 'released', note_id = ?, error = NULL,"
                " released_on = ? WHERE id = ?",
                (note_id, self.today().isoformat(), proposal_id),
            )

    def mark_failed(self, proposal_id: int, error: str) -> None:
        """Back to the inbox, so one bad card never blocks the queue."""
        with self.db:
            self.db.execute(
                "UPDATE card_proposals SET status = 'proposed', error = ? WHERE id = ?",
                (error, proposal_id),
            )

    # Vault notes and search

    def import_notes(self, notes: list[dict[str, Any]], force: bool = False) -> dict:
        if not notes:
            raise StoreError("refusing to import an empty vault")
        known = {r["path"] for r in self.rows("SELECT path FROM notes")}
        gone = known - {note["path"] for note in notes}
        if known and len(gone) / len(known) > MAX_IMPORT_LOSS and not force:
            raise StoreError(
                f"import would drop {len(gone)} of {len(known)} notes; use --force"
            )
        with self.db:
            self.db.execute("DELETE FROM notes")
            self.db.execute("DELETE FROM search WHERE ref LIKE 'note:%'")
            for note in notes:
                self.db.execute(
                    "INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        note["path"],
                        note["title"],
                        json.dumps(note["aliases"]),
                        json.dumps(note["tags"]),
                        note["kind"],
                        note["status"],
                        json.dumps(note["links"]),
                        note["body"],
                        json.dumps(note.get("meta", {})),
                    ),
                )
                self.db.execute(
                    "INSERT INTO search VALUES (?, ?, ?)",
                    (
                        f"note:{note['path']}",
                        " ".join([note["title"], *note["aliases"]]),
                        note["body"],
                    ),
                )
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('vault_imported_at', ?)",
                (json.dumps(self.stamp()),),
            )
        return {"imported": len(notes), "removed": len(gone)}

    def search(self, query: str, limit: int = 8, offset: int = 0) -> dict[str, Any]:
        """Exact names first, then entries by share of query words matched."""
        words = content_words(query)
        matched: dict[str, int] = {}
        for word in words:
            for row in self.rows(
                "SELECT ref FROM search WHERE search MATCH ?", f'"{word}"'
            ):
                matched[row["ref"]] = matched.get(row["ref"], 0) + 1
        notes = {
            f"note:{note['path']}": note
            for note in self.rows(
                "SELECT path, title, aliases, kind, status, LENGTH(body) AS size"
                " FROM notes"
            )
        }
        found = []
        any_word = " OR ".join(f'"{word}"' for word in words)
        for row in self.rows(
            "SELECT ref, title, snippet(search, 2, '', '', ' ... ', 30) AS snippet,"
            " bm25(search, 0, 8.0, 1.0) AS rank FROM search WHERE search MATCH ?",
            any_word or '""',
        ):
            coverage = matched.get(row["ref"], 0) / len(words)
            note = notes.get(row["ref"])
            kind = note["kind"] if note else "capture"
            title = note["title"] if note else row["title"]
            aliases = json.loads(note["aliases"]) if note else []
            exact = topic_key(query) in names_of(title, aliases)
            if coverage < 0.5 and not exact:
                continue
            entry = {
                "ref": row["ref"],
                "title": title,
                "kind": kind,
                "match": "exact_name"
                if exact
                else f"{matched.get(row['ref'], 0)}/{len(words)} words",
                "snippet": row["snippet"],
            }
            if note and not note["size"]:
                entry["empty"] = "only metadata, no notes written"
            if note and note["status"]:
                entry["status"] = note["status"]
            weight = KIND_WEIGHT.get(kind, OTHER_WEIGHT)
            order = (not exact, -coverage, row["rank"] * weight)
            if exact:
                order = (False, -weight, 0.0)
            found.append((order, row["ref"], entry))
        found.sort(key=lambda item: item[:2])
        return {
            "total": len(found),
            "offset": offset,
            "truncated": offset + limit < len(found),
            "results": [entry for _, _, entry in found[offset : offset + limit]],
        }

    def read(self, ref: str) -> dict[str, Any]:
        kind, _, key = ref.partition(":")
        if kind == "note":
            note = self.one("SELECT * FROM notes WHERE path = ?", key)
            if note:
                for field in ("aliases", "tags", "links", "meta"):
                    note[field] = json.loads(note[field])
                return note
        elif kind == "capture":
            capture = self.one("SELECT * FROM captures WHERE id = ?", key)
            if capture:
                return capture
        raise StoreError(f"nothing stored under {ref!r}")

    # Overview

    def overview(self, tag: str | None = None, limit: int = 12) -> dict[str, Any]:
        """What the evidence says, and which vault concepts have none."""
        weak = self.rows(
            "SELECT topics.name AS topic, e.result, e.assistance, e.confidence,"
            " e.feedback, e.created_at AS at FROM evidence e"
            " JOIN topics ON topics.id = e.topic_id"
            " WHERE e.id IN (SELECT MAX(id) FROM evidence GROUP BY topic_id)"
            " AND (e.result != 'correct' OR e.assistance != 'none')"
            " ORDER BY e.id DESC LIMIT ?",
            limit,
        )
        notes = self.rows(
            "SELECT path, title, tags, links FROM notes WHERE kind = 'concept'"
        )
        inbound: dict[str, int] = {}
        for note in notes:
            for link in json.loads(note["links"]):
                inbound[topic_key(link)] = inbound.get(topic_key(link), 0) + 1
        tested = {
            r["note_path"]
            for r in self.rows(
                "SELECT note_path FROM topics WHERE note_path IS NOT NULL"
                " AND id IN (SELECT topic_id FROM evidence)"
            )
        }
        untested = [
            {
                "topic": note["title"],
                "tags": json.loads(note["tags"]),
                "linked_from": inbound.get(topic_key(note["title"]), 0),
            }
            for note in notes
            if note["path"] not in tested
            and (
                not tag
                or any(
                    t == tag or t.startswith(tag + "/")
                    for t in json.loads(note["tags"])
                )
            )
        ]
        untested.sort(key=lambda n: -n["linked_from"])
        calibration = self.one(
            "SELECT COUNT(*) AS answers, ROUND(AVG(confidence)) AS mean_confidence,"
            " ROUND(100.0 * AVG(result = 'correct')) AS percent_correct"
            " FROM evidence WHERE confidence IS NOT NULL AND assistance = 'none'"
        )
        return {
            "settings": self.settings(),
            "due_checks": self.due_checks(),
            "latest_result_was_weak": weak,
            "vault_concepts_never_tested": untested[:limit],
            "never_tested_total": len(untested),
            "calibration": calibration
            if calibration and calibration["answers"]
            else None,
            "notes_waiting_for_approval": len(self.proposals("proposed")),
            "notes_approved_and_queued": len(self.proposals("approved")),
        }

    def status(self) -> dict[str, Any]:
        imported = self.one(
            "SELECT value FROM settings WHERE key = 'vault_imported_at'"
        )
        notes = self.one("SELECT COUNT(*) AS n FROM notes")
        released = self.one(
            "SELECT COUNT(*) AS n FROM card_proposals WHERE released_on = ?",
            self.today().isoformat(),
        )
        health = self.one("PRAGMA quick_check")
        assert notes and released and health
        return {
            "database": health["quick_check"],
            "vault": {
                "notes": notes["n"],
                "imported_at": imported and json.loads(imported["value"]),
            },
            "settings": self.settings(),
            "notes_added_to_anki_today": released["n"],
            "proposals": [
                {
                    key: card[key]
                    for key in ("id", "status", "deck", "note_type", "fields", "error")
                }
                for card in self.proposals("proposed", "approved")
            ],
            "pending_checks": self.rows(
                "SELECT checks.id AS check_id, topics.name AS topic, due_on FROM checks"
                " JOIN topics ON topics.id = topic_id"
                " WHERE checks.status = 'pending' ORDER BY due_on"
            ),
        }
