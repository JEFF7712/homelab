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

    def search(self, query: str, limit: int) -> list[dict[str, Any]]:
        ids = self.action("findCards", query=query)[:limit]
        cards = self.action("cardsInfo", cards=ids) if ids else []
        found = []
        for card in cards:
            entry = {
                "card_id": card["cardId"],
                "deck": card["deckName"],
                "fields": {
                    name: to_text(field["value"])[:600]
                    for name, field in card["fields"].items()
                    if field["value"]
                },
                "state": "new" if card["type"] == 0 else "studied",
                "interval_days": max(0, card["interval"]),
                "reviews": card["reps"],
                "lapses": card["lapses"],
            }
            if card["type"] != 0:
                memory = self.rpc("cards.info", id=str(card["cardId"]))
                state = memory.get("memoryState") or {}
                if state.get("stability") is not None:
                    entry["stability_days"] = round(state["stability"], 1)
                if memory.get("fsrsRetrievability") is not None:
                    entry["recall_probability"] = round(memory["fsrsRetrievability"], 2)
            found.append(entry)
        return found

    def struggling(self, limit: int) -> list[dict[str, Any]]:
        return self.search(
            f'(prop:lapses>=3 OR rated:14:1) -is:suspended -"deck:{CHECK_DECK}"', limit
        )


def topic_tag(topic: str) -> str:
    return "topic::" + (re.sub(r"[^\w+#-]+", "-", topic).strip("-") or "untitled")


def release_cards(store: Store, anki: Anki) -> int:
    """Move approved proposals into Anki, up to the daily limit."""
    released = 0
    for card in store.releasable():
        front, back = to_html(card["front"]), to_html(card["back"])
        cloze = card["kind"] == "cloze"
        fields = (
            {"Text": front, "Back Extra": back}
            if cloze
            else {"Front": front, "Back": back}
        )
        tags = [topic_tag(card["topic"])] if card["topic"] else []
        try:
            note = anki.add_note(
                CARD_DECK,
                "Cloze" if cloze else "Basic",
                fields,
                f"learn::card{card['id']}",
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
            f"learn::check{check['id']}",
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
        "SELECT id FROM checks WHERE status = 'done' AND card_due IS NOT NULL"
    ):
        cards = anki.action("findCards", query=f'"tag:learn::check{check["id"]}"')
        if cards:
            anki.action("suspend", cards=cards)
        with store.db:
            store.db.execute(
                "UPDATE checks SET card_due = NULL WHERE id = ?", (check["id"],)
            )
        changed += 1
    return changed
