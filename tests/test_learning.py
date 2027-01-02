"""The learning server: who may write cards, and what counts as evidence."""

import base64
import datetime as dt
import hashlib
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "gitops/ankibase/learn"), str(ROOT / "scripts")]

import learn_access  # noqa: E402
import learn_anki  # noqa: E402
import learn_server  # noqa: E402
import learn_store  # noqa: E402
import learning_vault  # noqa: E402

CARD = {"fields": {"Front": "What does a lag time set?", "Back": "Frame spacing"}}
TYPES = {"Basic": ["Front", "Back"], "Vocabulary": ["Word", "Meaning", "Example"]}


class FakeAnki(learn_anki.Anki):
    """Anki's note, tag and due-date behaviour, without an engine."""

    def __init__(self):
        self.notes, self.due, self.suspended = {}, {}, set()
        self.down, self.refuse = False, None

    def sync(self):
        return None

    def action(self, name, **params):
        if self.down:
            raise learn_anki.AnkiError("Anki is unreachable: refused")
        if name in ("findNotes", "findCards"):
            query = params["query"]
            if query.startswith("nid:"):
                return [int(query[4:])]
            if query.startswith('"note:'):
                name = query.strip('"').removeprefix("note:")
                return [i for i, n in self.notes.items() if n["modelName"] == name]
            tag = query.strip('"').removeprefix("tag:")
            return [i for i, note in self.notes.items() if tag in note["tags"]]
        if name == "notesInfo":
            return [
                {
                    "fields": {
                        k: {"value": v} for k, v in self.notes[i]["fields"].items()
                    }
                }
                for i in params["notes"]
            ]
        if name == "modelNames":
            return list(TYPES)
        if name == "modelFieldNames":
            return TYPES[params["modelName"]]
        if name == "deckNames":
            return ["Default", "Vocab"]
        if name == "canAddNotesWithErrorDetail":
            (note,) = params["notes"]
            first = next(iter(note["fields"].values()))
            known = [next(iter(n["fields"].values())) for n in self.notes.values()]
            if first in known:
                return [{"canAdd": False, "error": "it is a duplicate"}]
            return [{"canAdd": True}]
        if name == "addNote":
            front = next(iter(params["note"]["fields"].values()))
            if self.refuse and self.refuse in front:
                raise learn_anki.AnkiError("cannot create note")
            self.notes[len(self.notes) + 1] = params["note"]
            return len(self.notes)
        if name == "setDueDate":
            self.due.update(dict.fromkeys(params["cards"], int(params["days"])))
        elif name == "suspend":
            self.suspended.update(params["cards"])
        elif name == "unsuspend":
            self.suspended.difference_update(params["cards"])
        elif name != "createDeck":
            raise AssertionError(f"unexpected Anki action {name}")
        return None

    def deck(self, name):
        return [n for n in self.notes.values() if n["deckName"] == name]


class LearningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.clock = dt.datetime(2027, 1, 4, 12, tzinfo=dt.UTC)
        self.store = learn_store.Store(
            Path(temporary.name) / "learn.db", now=lambda: self.clock
        )
        self.addCleanup(self.store.db.close)
        self.anki = FakeAnki()
        self.app = learn_server.App(
            self.store, self.anki, "https://learn.example/", "https://chat.example/?q="
        )

    def call(self, name, **arguments):
        message = {
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        result = learn_server.handle(self.app, message)["result"]
        if result.get("isError"):
            raise learn_store.StoreError(result["content"][0]["text"])
        return result["structuredContent"]

    def attempt(self, **changes):
        return self.call(
            "record_evidence",
            **{
                "kind": "novel_problem",
                "prompt": "p",
                "response": "my answer",
                "assistance": "none",
                "result": "correct",
                "feedback": "f",
                **changes,
            },
        )

    def approve_all(self):
        for card in self.store.proposals("proposed"):
            self.app.decide({"id": card["id"], "approve": True})

    def test_no_tool_can_put_a_card_in_anki_without_approval(self):
        self.call("propose_cards", cards=[CARD])
        self.app.tick()
        self.assertEqual(self.anki.notes, {})
        for name in learn_server.TOOL_INDEX:
            self.assertNotRegex(name, "approve|decide|add_|delete")
        self.approve_all()
        self.app.tick()
        self.assertEqual(len(self.anki.deck("Learning")), 1)

    def test_daily_limit_holds_however_many_are_approved(self):
        cards = [{"fields": {"Front": f"Q{i}", "Back": "A"}} for i in range(8)]
        self.call("propose_cards", cards=cards)
        self.approve_all()
        self.app.tick()
        self.app.tick()
        self.assertEqual(len(self.anki.notes), 5)
        self.clock += dt.timedelta(days=1)
        self.app.tick()
        self.assertEqual(len(self.anki.notes), 8)

    def test_refused_card_returns_to_inbox_and_does_not_block_others(self):
        self.anki.refuse = "Bad"
        self.call(
            "propose_cards", cards=[{"fields": {"Front": "Bad", "Back": "x"}}, CARD]
        )
        self.approve_all()
        self.app.tick()
        self.assertEqual(len(self.anki.notes), 1)
        self.assertEqual(
            [c["error"] for c in self.store.proposals("proposed")],
            ["cannot create note"],
        )

    def test_outage_keeps_cards_queued_and_a_lost_reply_adds_no_duplicate(self):
        self.call("propose_cards", cards=[CARD])
        self.approve_all()
        self.anki.down = True
        self.app.tick()
        self.assertIn("unreachable", self.app.anki_problem)
        self.assertEqual(len(self.store.proposals("approved")), 1)
        self.anki.down = False
        (card,) = self.store.proposals("approved")
        tag = learn_anki.row_tag("card", card)
        self.anki.notes[1] = {"deckName": "Learning", "tags": [tag]}
        self.anki.notes[1]["fields"] = CARD["fields"]
        self.app.tick()
        self.assertEqual(len(self.anki.notes), 1)
        self.assertEqual(len(self.store.proposals("released")), 1)

    def test_cards_use_the_users_own_deck_and_note_type(self):
        word = {
            "deck": "Vocab",
            "note_type": "Vocabulary",
            "fields": {"Word": "Ostensible", "Meaning": "Apparent", "Example": "An"},
        }
        self.call("propose_cards", cards=[word])
        edited = word["fields"] | {"Meaning": "Seemingly true"}
        self.app.decide({"id": 1, "approve": True, "fields": edited})
        self.app.tick()
        (note,) = self.anki.deck("Vocab")
        self.assertEqual(note["modelName"], "Vocabulary")
        self.assertEqual(note["fields"], edited)
        again = self.call("propose_cards", cards=[word])
        self.assertEqual(again["skipped_duplicates"], ["Ostensible"])
        for change, message in (
            ({"deck": "Typo"}, "no deck"),
            ({"note_type": "Typo"}, "no note type"),
            ({"fields": {"Front": "x"}}, "has the fields Word"),
        ):
            reply = self.call("propose_cards", cards=[word | change])
            self.assertEqual(reply["refused"][0]["card"], 1)
            self.assertRegex(reply["refused"][0]["error"], message)
        self.assertEqual(self.store.proposals("proposed"), [])
        near = word | {"fields": {"Word": "Ostensibly", "Meaning": "Apparently"}}
        reply = self.call("propose_cards", cards=[near])
        self.assertIn("blank: Example", reply["refused"][0]["error"])
        self.assertEqual(reply["proposal_ids"], [])
        near["allow_blank"] = ["Example"]
        reply = self.call("propose_cards", cards=[near, near])
        self.assertEqual(reply["skipped_duplicates"], ["Ostensibly"])
        self.assertEqual(
            reply["warnings"],
            [{"card": 1, "similar_existing": ["Ostensible"]}],
        )

    def test_duplicates_ignore_case_spacing_and_field_order(self):
        def word(text):
            return {
                "deck": "Vocab",
                "note_type": "Vocabulary",
                "fields": {"Meaning": "m", "Example": "e", "Word": text},
            }

        self.call("propose_cards", cards=[word("Cogent")])
        again = self.call("propose_cards", cards=[word("  cOGENT ")])
        self.assertEqual(again["skipped_duplicates"], ["cOGENT"])
        self.approve_all()
        self.app.tick()
        again = self.call("propose_cards", cards=[word("COGENT"), word("Terse")])
        self.assertEqual(again["skipped_duplicates"], ["COGENT"])
        self.assertEqual(len(again["proposal_ids"]), 1)

    def test_client_can_cancel_a_draft_but_not_an_approved_card(self):
        other = {"fields": {"Front": "Other", "Back": "B"}}
        first, second = self.call("propose_cards", cards=[CARD, other])["proposal_ids"]
        self.app.decide({"id": second, "approve": True})
        cancelled = self.call("cancel_proposal", proposal_id=first)
        self.assertEqual(self.call("cancel_proposal", proposal_id=first), cancelled)
        with self.assertRaisesRegex(learn_store.StoreError, "not waiting"):
            self.call("cancel_proposal", proposal_id=second)
        self.app.tick()
        self.assertEqual(len(self.anki.notes), 1)

    def test_simultaneous_approvals_respect_the_limit(self):
        cards = [{"fields": {"Front": f"Q{i}", "Back": "A"}} for i in range(10)]
        ids = self.call("propose_cards", cards=cards)["proposal_ids"]

        def approve(number):
            self.app.decide({"id": number, "approve": True})
            self.app.tick()

        threads = [threading.Thread(target=approve, args=(i,)) for i in ids]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.anki.notes), 5)
        self.assertEqual(len(self.store.proposals("approved")), 5)

    def test_studying_again_never_postpones_a_cold_check(self):
        first = self.call("log_session", topic="T", summary="a", rubric="r")
        for day in range(1, 6):
            self.clock += dt.timedelta(days=1)
            again = self.call(
                "log_session", topic="T", summary=f"{day}", rubric="r", check_in_days=30
            )
            self.assertEqual(again["check_due"], first["check_due"])
        sooner = self.call(
            "log_session", topic="T", summary="b", rubric="r", check_in_days=1
        )
        self.assertLess(sooner["check_due"], first["check_due"])
        self.clock += dt.timedelta(days=3)
        overdue = self.call("log_session", topic="T", summary="c", rubric="r")
        self.assertEqual(overdue["check_due"], "2027-01-13")

    def test_retried_writes_are_saved_once(self):
        session = {"topic": "T", "summary": "s", "rubric": "r"}
        self.call("log_session", **session)
        self.assertTrue(self.call("log_session", **session)["already_saved"])
        self.clock += dt.timedelta(days=7)
        check = self.call("start_cold_check")["check_id"]
        saved = self.attempt(check_id=check)
        retry = self.attempt(check_id=check)
        self.assertEqual(retry["evidence_id"], saved["evidence_id"])
        self.assertEqual(len(self.store.rows("SELECT id FROM evidence")), 1)
        waiting = self.call("start_cold_check")
        self.assertEqual(waiting, {"status": "nothing_due", "next_due": "2027-01-29"})

    def test_limits_are_refused_not_silently_changed(self):
        for limit in (0, 51):
            with self.assertRaisesRegex(learn_store.StoreError, "must be 1 to 50"):
                self.call("search_knowledge", query="x", limit=limit)

    def test_context_survives_an_anki_outage(self):
        self.anki.down = True
        context = self.call("get_context", topic="Specious")
        self.assertIn("unreachable", context["related_cards"]["problem"])

    def test_archived_capture_leaves_search(self):
        saved = self.call("save_capture", title="Caps", body="Silent caps mislead")
        found = self.call("search_knowledge", query="caps")
        self.assertEqual(found["total"], 1)
        self.call("update_capture", capture_id=saved["capture_id"], archive=True)
        self.assertEqual(self.call("search_knowledge", query="caps")["total"], 0)

    def test_only_unassisted_delayed_work_counts_as_independent(self):
        self.call("log_session", topic="VAMPnets", summary="s", rubric="r")
        same_day = self.attempt(topic="vampnets")
        self.clock += dt.timedelta(days=7)
        hinted = self.attempt(topic="VAMPnets", assistance="hint")
        cold = self.attempt(topic="VAMPnets")
        self.assertFalse(same_day["independent_and_delayed"])
        self.assertFalse(hinted["independent_and_delayed"])
        self.assertTrue(cold["independent_and_delayed"])

    def test_cold_check_reminds_daily_until_done_then_reschedules(self):
        logged = self.call("log_session", topic="Koopman", summary="s", rubric="r")
        self.app.tick()
        self.assertEqual(self.anki.due, {1: 7})
        self.clock += dt.timedelta(days=7)
        self.app.tick()
        self.assertEqual(self.anki.due, {1: 0})
        self.anki.due[1] = 30  # rated in Anki without doing the check
        self.app.tick()
        self.assertEqual(self.anki.due, {1: 30})
        self.clock += dt.timedelta(days=1)
        self.app.tick()
        self.assertEqual(self.anki.due, {1: 0})
        with self.assertRaisesRegex(learn_store.StoreError, "start_cold_check"):
            self.attempt(check_id=logged["check_id"])
        self.call("start_cold_check")
        done = self.attempt(check_id=logged["check_id"])
        self.app.tick()
        self.assertIn(1, self.anki.suspended)
        self.assertEqual(done["next_check"]["check_due"], "2027-01-30")
        self.assertEqual(self.anki.due[2], 18)

    def test_help_on_a_cold_check_shortens_the_next_interval(self):
        self.call("log_session", topic="T", summary="s", rubric="r", check_in_days=20)
        self.clock += dt.timedelta(days=20)
        check = self.call("start_cold_check")["check_id"]
        reply = self.attempt(check_id=check, assistance="hint")
        self.assertEqual(reply["next_check"]["check_due"], "2027-02-03")

    def test_import_refuses_to_lose_most_of_the_vault(self):
        def note(name):
            return {
                "path": name,
                "title": name,
                "aliases": [],
                "tags": [],
                "kind": "concept",
                "status": None,
                "links": [],
                "body": "text",
            }

        self.store.import_notes([note(f"n{i}") for i in range(10)])
        with self.assertRaisesRegex(learn_store.StoreError, "would drop"):
            self.store.import_notes([note("n0")])
        self.assertEqual(self.store.search("text")["total"], 10)
        self.store.import_notes([note(f"n{i}") for i in range(9)])
        page = self.store.search("text", 4, 4)
        self.assertEqual((page["total"], page["truncated"]), (9, True))
        # 2 is MEMORY: the read-only container cannot spill to a temporary file.
        self.assertEqual(self.store.one("PRAGMA temp_store"), {"temp_store": 2})

    def test_requests_need_an_owner_token_and_decisions_the_page(self):
        n, d = _key()
        verifier = learn_access.AccessVerifier(
            "team.example", {"me@example.com"}, fetch=lambda _: {"k": (n, 65537)}
        )
        for path in ("/", "/api/inbox", "/mcp", "/api/decide"):
            status, _, _ = learn_server.exchange(
                self.app, verifier, "POST", path, {}, b"{}"
            )
            self.assertEqual(status, 401)
        owner = {"cf-access-jwt-assertion": _token(n, d, "me@example.com")}
        other = {"cf-access-jwt-assertion": _token(n, d, "you@example.com")}

        def post(path, headers, body):
            return learn_server.exchange(
                self.app, verifier, "POST", path, headers, json.dumps(body).encode()
            )

        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(post("/mcp", other, ping)[0], 401)
        self.assertEqual(post("/mcp", owner, ping)[0], 200)
        self.call("propose_cards", cards=[CARD])
        decision = {"id": 1, "approve": True}
        self.assertEqual(post("/api/decide", owner, decision)[0], 403)
        page = owner | {"sec-fetch-site": "same-origin"}
        self.assertEqual(post("/api/decide", page, decision)[0], 200)

    def test_vault_parser_reads_obsidian_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            vault = Path(temporary)
            (vault / "Notes").mkdir()
            (vault / "Notes/VAMPnets.md").write_text(
                "---\naliases:\n  - VAMPnet\ntags:\n  - cs/ai\nstatus:\n---\n"
                "Uses the [[Koopman Operator|operator]]. ![[x.png]]\n"
            )
            (note,) = learning_vault.collect(vault)
        self.assertEqual(note["aliases"], ["VAMPnet"])
        self.assertEqual(note["links"], ["Koopman Operator"])
        self.assertTrue(note["body"].startswith("Uses"))
        self.store.import_notes([note])
        self.assertEqual(self.store.topic("vampnet")["name"], "VAMPnets")


def _key():
    """A fixed RSA key from two Mersenne primes: enough to sign test tokens."""
    p, q = 2**1279 - 1, 2**2203 - 1
    return p * q, pow(65537, -1, (p - 1) * (q - 1))


def _token(n, d, email):
    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    claims = {"iss": "https://team.example", "exp": 2**40, "email": email}
    signed = ".".join(
        encode(json.dumps(part).encode())
        for part in ({"alg": "RS256", "kid": "k"}, claims)
    )
    size = (n.bit_length() + 7) // 8
    info = learn_access.SHA256_PREFIX + hashlib.sha256(signed.encode()).digest()
    block = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
    signature = pow(int.from_bytes(block, "big"), d, n).to_bytes(size, "big")
    return f"{signed}.{encode(signature)}"


if __name__ == "__main__":
    unittest.main()
