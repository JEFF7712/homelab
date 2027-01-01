"""Learning evidence, cold checks, card proposals and vault notes in SQLite.

Nothing here talks to Anki or the network. Scores are never aggregated into a
mastery number: callers get the dated evidence and judge it themselves.
"""

from __future__ import annotations

import datetime as dt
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
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, front TEXT NOT NULL,
  back TEXT NOT NULL, why TEXT, source TEXT,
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

ASSISTANCE = ("none", "hint", "guided", "shown_answer")
RESULTS = ("correct", "partial", "incorrect")
KINDS = ("recall", "explanation", "problem", "novel_problem", "application")
DEFAULTS = {"daily_new_cards": 5, "first_check_days": 7, "goals": ""}
MAX_INTERVAL = 180
# A check taken this soon after studying measures the session, not retention.
COLD_HOURS = 20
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


def fts_query(text: str) -> str:
    words = re.findall(r"\w+", text)[:12]
    return " OR ".join(f'"{word}"' for word in words)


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
        for note in self.rows("SELECT path, title, aliases FROM notes"):
            names = [note["title"], *json.loads(note["aliases"])]
            if key in {topic_key(n) for n in names}:
                return note
        return None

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
        record = self.topic(topic)
        with self.db:
            session = self.db.execute(
                "INSERT INTO sessions"
                " (topic_id, summary, misconceptions, source, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (record["id"], summary, misconceptions, source, self.stamp()),
            ).lastrowid
            check = self._schedule(record["id"], session, rubric, days)
        return {"topic": record["name"], "session_id": session, **check}

    def _schedule(
        self, topic_id: int, session_id: int | None, rubric: str, days: int
    ) -> dict[str, Any]:
        """One pending check per topic: a new schedule replaces the old one."""
        due = (self.today() + dt.timedelta(days=days)).isoformat()
        pending = self.one(
            "SELECT id FROM checks WHERE topic_id = ? AND status = 'pending'", topic_id
        )
        if pending:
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
                    raise StoreError("no cold checks are due")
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

    def propose(self, cards: list[dict[str, Any]], topic: str | None) -> dict[str, Any]:
        if not 1 <= len(cards) <= 10:
            raise StoreError("propose 1 to 10 cards at a time")
        for card in cards:
            kind = card.get("kind", "basic")
            front, back = str(card.get("front", "")), str(card.get("back", ""))
            if kind not in ("basic", "cloze"):
                raise StoreError("kind must be basic or cloze")
            if not front.strip() or (kind == "basic" and not back.strip()):
                raise StoreError("a basic card needs a front and a back")
            if kind == "cloze" and not re.search(r"\{\{c\d+::.+?\}\}", front, re.S):
                raise StoreError("a cloze front needs a {{c1::...}} deletion")
        topic_id = self.topic(topic)["id"] if topic else None
        saved, skipped = [], []
        with self.db:
            for card in cards:
                front = str(card["front"]).strip()
                if self.one(
                    "SELECT id FROM proposals WHERE front = ? AND status != 'rejected'",
                    front,
                ):
                    skipped.append(front)
                    continue
                saved.append(
                    self.db.execute(
                        "INSERT INTO proposals"
                        " (kind, front, back, why, source, topic_id, created_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            card.get("kind", "basic"),
                            front,
                            str(card.get("back", "")).strip(),
                            card.get("why"),
                            card.get("source"),
                            topic_id,
                            self.stamp(),
                        ),
                    ).lastrowid
                )
        return {"proposal_ids": saved, "skipped_duplicates": skipped}

    def proposals(self, *statuses: str) -> list[dict[str, Any]]:
        marks = ", ".join("?" * len(statuses))
        return self.rows(
            "SELECT proposals.*, topics.name AS topic FROM proposals"
            f" LEFT JOIN topics ON topics.id = topic_id WHERE status IN ({marks})"
            " ORDER BY proposals.id",
            *statuses,
        )

    def decide(
        self,
        proposal_id: int,
        approve: bool,
        front: str | None = None,
        back: str | None = None,
    ) -> None:
        card = self.one("SELECT * FROM proposals WHERE id = ?", proposal_id)
        if card is None or card["status"] not in ("proposed", "approved"):
            raise StoreError("this card was already decided")
        front = card["front"] if front is None else front.strip()
        back = card["back"] if back is None else back.strip()
        if approve and not front:
            raise StoreError("the front must not be empty")
        if approve and card["kind"] == "basic" and not back:
            raise StoreError("the back must not be empty")
        if approve and card["kind"] == "cloze" and "{{c" not in front:
            raise StoreError("the cloze text lost its {{c1::...}} deletion")
        with self.db:
            self.db.execute(
                "UPDATE proposals SET status = ?, front = ?, back = ?, error = NULL,"
                " decided_at = ? WHERE id = ?",
                (
                    "approved" if approve else "rejected",
                    front,
                    back,
                    self.stamp(),
                    proposal_id,
                ),
            )

    def releasable(self) -> list[dict[str, Any]]:
        used = self.one(
            "SELECT COUNT(*) AS n FROM proposals WHERE released_on = ?",
            self.today().isoformat(),
        )
        assert used is not None
        room = int(self.settings()["daily_new_cards"]) - used["n"]
        return self.proposals("approved")[: max(0, room)]

    def mark_released(self, proposal_id: int, note_id: int) -> None:
        with self.db:
            self.db.execute(
                "UPDATE proposals SET status = 'released', note_id = ?, error = NULL,"
                " released_on = ? WHERE id = ?",
                (note_id, self.today().isoformat(), proposal_id),
            )

    def mark_failed(self, proposal_id: int, error: str) -> None:
        """Back to the inbox, so one bad card never blocks the queue."""
        with self.db:
            self.db.execute(
                "UPDATE proposals SET status = 'proposed', error = ? WHERE id = ?",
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
                    "INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        note["path"],
                        note["title"],
                        json.dumps(note["aliases"]),
                        json.dumps(note["tags"]),
                        note["kind"],
                        note["status"],
                        json.dumps(note["links"]),
                        note["body"],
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
        return {"imported": len(notes), "removed": len(gone)}

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        match = fts_query(query)
        if not match:
            return []
        return self.rows(
            "SELECT ref, title, snippet(search, 2, '', '', ' ... ', 30) AS snippet"
            " FROM search WHERE search MATCH ?"
            " ORDER BY bm25(search, 0, 8.0, 1.0) LIMIT ?",
            match,
            limit,
        )

    def read(self, ref: str) -> dict[str, Any]:
        kind, _, key = ref.partition(":")
        if kind == "note":
            note = self.one("SELECT * FROM notes WHERE path = ?", key)
            if note:
                for field in ("aliases", "tags", "links"):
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
            "cards_waiting_for_approval": len(self.proposals("proposed")),
            "cards_approved_and_queued": len(self.proposals("approved")),
        }
