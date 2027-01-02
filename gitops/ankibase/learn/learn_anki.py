"""The learning server's view of Anki, through anki-cli in the same pod.

Only the operations below exist: there is no delete, forget or raw passthrough,
so an AI client cannot reach them by asking.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from learn_store import Store

CARD_DECK = "Learning"
CHECK_DECK = "Learning::Cold checks"
CARD_STATES = {0: "new", 1: "learning", 2: "review", 3: "relearning"}
RATINGS = {1: "again", 2: "hard", 3: "good", 4: "easy"}


class AnkiError(Exception):
    pass


def to_html(text: str) -> str:
    """Plain text with `code` and **bold** as Anki field HTML; MathJax passes."""
    out = html.escape(text, quote=False)
    out = re.sub(r"```\w*\n?(.*?)```", r"<pre><code>\1</code></pre>", out, flags=re.S)
    out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", out)
    parts = re.split(r"(<pre>.*?</pre>)", out, flags=re.S)
    return "".join(
        part if part.startswith("<pre>") else part.replace("\n", "<br>")
        for part in parts
    )


def to_text(value: str) -> str:
    value = re.sub(r"<br\s*/?>|</div>|</p>", "\n", value)
    return html.unescape(re.sub(r"<[^>]+>", "", value)).strip()


class Anki:
    def __init__(self, url: str, profile: str, key: Callable[[], str]) -> None:
        self.base = f"{url}/profiles/{urllib.parse.quote(profile, safe='')}/"
        self.key = key

    def _post(self, path: str, payload: dict[str, Any], headers: dict[str, str]) -> Any:
        request = urllib.request.Request(
            self.base + path,
            json.dumps(payload).encode(),
            {"Content-Type": "application/json", **headers},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                reply = json.load(response)
        except (OSError, ValueError) as error:
            raise AnkiError(f"Anki is unreachable: {error}") from error
        if reply.get("error"):
            error = reply["error"]
            raise AnkiError(error["message"] if isinstance(error, dict) else str(error))
        return reply.get("result")

    def action(self, name: str, **params: Any) -> Any:
        payload = {"action": name, "version": 6, "params": params, "key": self.key()}
        return self._post("", payload, {})

    def rpc(self, method: str, **params: Any) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return self._post("api/v1", payload, {"Authorization": f"Bearer {self.key()}"})

    def sync(self) -> str | None:
        """Exchange changes with the sync server. Returns a problem, if any."""
        try:
            self.rpc("sync.run")
        except AnkiError as error:
            return str(error)
        return None

    def add_note(
        self, deck: str, model: str, fields: dict[str, str], tag: str, tags: list[str]
    ) -> int:
        """Create a note once: `tag` identifies it if an earlier reply was lost."""
        existing = self.action("findNotes", query=f'"tag:{tag}"')
        if existing:
            return existing[0]
        # Only this server's own decks are created; another deck that has since
        # been deleted is an error the user sees, not a silent new deck.
        if deck in (CARD_DECK, CHECK_DECK):
            self.action("createDeck", deck=deck)
        return self.action(
            "addNote",
            note={
                "deckName": deck,
                "modelName": model,
                "fields": fields,
                "tags": [tag, *tags],
                "options": {"allowDuplicate": False},
            },
        )

    def formats(self) -> dict[str, Any]:
        """Decks, and each note type's fields with one of the user's own notes."""
        types = []
        for name in self.action("modelNames"):
            fields = self.action("modelFieldNames", modelName=name)
            notes = self.action("findNotes", query=f'"note:{name}"')
            entry: dict[str, Any] = {
                "note_type": name,
                "fields": fields,
                "notes": len(notes),
            }
            if notes:
                sample = self.action("notesInfo", notes=notes[-1:])[0]
                cards = self.action("cardsInfo", cards=sample["cards"])
                entry["cards_per_note"] = len(cards)
                entry["example"] = {
                    "deck": cards[0]["deckName"],
                    "fields": {
                        field: to_text(value["value"])[:400]
                        for field, value in sample["fields"].items()
                    },
                }
            types.append(entry)
        types.sort(key=lambda entry: -entry["notes"])
        return {
            "decks": self.action("deckNames"),
            "default_deck": f"{CARD_DECK} (created with its first card)",
            "note_types": types,
        }

    def problem(self, deck: str, note_type: str, fields: dict[str, str]) -> str | None:
        """Why Anki would refuse this note, or None."""
        known = self.action("modelNames")
        if note_type not in known:
            return f"no note type {note_type!r}; choose from {', '.join(known)}"
        names = self.action("modelFieldNames", modelName=note_type)
        if set(fields) - set(names):
            return f"{note_type} has the fields {', '.join(names)}"
        decks = self.action("deckNames")
        if deck not in decks and deck != CARD_DECK:
            return f"no deck {deck!r}; choose from {', '.join(decks)}"
        note = {
            "deckName": deck if deck in decks else "Default",
            "modelName": note_type,
            "fields": {name: to_html(text) for name, text in fields.items()},
            "tags": [],
        }
        (verdict,) = self.action("canAddNotesWithErrorDetail", notes=[note])
        return None if verdict["canAdd"] else verdict["error"]

    def search(self, query: str, limit: int, offset: int = 0) -> dict[str, Any]:
        ids = sorted(self.action("findCards", query=query))
        page = ids[offset : offset + limit]
        cards = self.action("cardsInfo", cards=page) if page else []
        return {
            "total": len(ids),
            "offset": offset,
            "truncated": offset + limit < len(ids),
            "cards": [self.describe(card) for card in cards],
        }

    def describe(self, card: dict[str, Any]) -> dict[str, Any]:
        entry = {
            "card_id": card["cardId"],
            "note_id": card["note"],
            "deck": card["deckName"],
            "fields": {
                name: to_text(field["value"])[:600]
                for name, field in card["fields"].items()
                if field["value"]
            },
            "state": CARD_STATES.get(card["type"], "review"),
            "reviews": card["reps"],
            "lapses": card["lapses"],
        }
        info = self.rpc("cards.info", id=str(card["cardId"]))
        entry["template"] = info["cardType"]
        if card["type"] == 0:
            return entry
        entry["interval_days"] = max(0, card["interval"])
        memory = info.get("memoryState") or {}
        if memory.get("stability") is not None:
            entry["stability_days"] = round(memory["stability"], 1)
        if info.get("fsrsRetrievability") is not None:
            entry["recall_probability"] = round(info["fsrsRetrievability"], 2)
        entry["ratings_newest_first"] = [
            {
                "at": dt.datetime.fromtimestamp(int(review["time"]))
                .astimezone()
                .isoformat(),
                "rating": RATINGS[review["buttonChosen"]],
            }
            for review in info.get("revlog", [])
            if review.get("buttonChosen")
        ][:6]
        return entry

    def about(self, names: list[str], limit: int) -> dict[str, Any]:
        """Cards that mention any of a concept's names as whole words."""
        words = [re.sub(r'([\\"*_:])', r"\\\1", name) for name in names]
        either = " OR ".join(f'"w:{word}"' for word in words)
        return self.search(f'({either}) -"deck:{CHECK_DECK}"', limit)

    def struggling(self, limit: int, offset: int = 0) -> dict[str, Any]:
        return {
            "criterion": "3 or more lapses, or rated Again in the last 14 days",
            **self.search(
                f'(prop:lapses>=3 OR rated:14:1) -is:suspended -"deck:{CHECK_DECK}"',
                limit,
                offset,
            ),
        }

    def first_fields(self, note_type: str) -> list[str]:
        ids = self.action("findNotes", query=f'"note:{note_type}"')
        notes = self.action("notesInfo", notes=ids) if ids else []
        return [to_text(next(iter(note["fields"].values()))["value"]) for note in notes]


def row_tag(kind: str, row: dict[str, Any]) -> str:
    """Ties a note to its row. The timestamp keeps a reused id, as after restoring
    an older database, from matching another card's note."""
    return f"learn::{kind}{row['id']}-{re.sub(r'[^0-9]', '', row['created_at'][:19])}"


def topic_tag(topic: str) -> str:
    return "topic::" + (re.sub(r"[^\w+#-]+", "-", topic).strip("-") or "untitled")


def release_cards(store: Store, anki: Anki) -> int:
    """Move approved proposals into Anki, up to the daily limit."""
    released = 0
    for card in store.releasable():
        tags = [topic_tag(card["topic"])] if card["topic"] else []
        fields = {name: to_html(text) for name, text in card["fields"].items()}
        try:
            note = anki.add_note(
                card["deck"],
                card["note_type"],
                fields,
                row_tag("card", card),
                tags,
            )
        except AnkiError as error:
            if "unreachable" in str(error):
                raise
            store.mark_failed(card["id"], str(error))
            continue
        store.mark_released(card["id"], note)
        released += 1
    return released


def sync_checks(store: Store, anki: Anki, chat_url: str) -> int:
    """Keep one Anki card per pending cold check, due when the check is due.

    The card is only a reminder, so rating it does not complete the check: an
    overdue check is put back in today's reviews once a day until it is done.
    """
    changed = 0
    today = store.today()
    for check in store.rows(
        "SELECT checks.*, topics.name AS topic FROM checks"
        " JOIN topics ON topics.id = topic_id WHERE checks.status = 'pending'"
    ):
        overdue = check["due_on"] <= today.isoformat()
        nag = overdue and check["nagged_on"] != today.isoformat()
        if check["card_due"] == check["due_on"] and not nag:
            continue
        ask = f"Start my cold check on {check['topic']} (check {check['id']})."
        link = f"{chat_url}{urllib.parse.quote(ask)}"
        note = anki.add_note(
            CHECK_DECK,
            "Basic",
            {
                "Front": f"Cold check: <b>{html.escape(check['topic'])}</b><br><br>"
                f'<a href="{html.escape(link)}">Open a fresh chat</a> and say:<br>'
                f"<i>{html.escape(ask)}</i>",
                "Back": "Rate Good once the check is recorded. An unfinished check "
                "comes back tomorrow.",
            },
            row_tag("check", check),
            [],
        )
        cards = anki.action("findCards", query=f"nid:{note}")
        days = max(0, (dt.date.fromisoformat(check["due_on"]) - today).days)
        anki.action("unsuspend", cards=cards)
        anki.action("setDueDate", cards=cards, days=str(days))
        with store.db:
            store.db.execute(
                "UPDATE checks SET card_due = due_on, nagged_on = ? WHERE id = ?",
                (today.isoformat() if overdue else None, check["id"]),
            )
        changed += 1
    for check in store.rows(
        "SELECT id, created_at FROM checks WHERE status = 'done' AND card_due IS NOT NULL"
    ):
        cards = anki.action("findCards", query=f'"tag:{row_tag("check", check)}"')
        if cards:
            anki.action("suspend", cards=cards)
        with store.db:
            store.db.execute(
                "UPDATE checks SET card_due = NULL WHERE id = ?", (check["id"],)
            )
        changed += 1
    return changed
