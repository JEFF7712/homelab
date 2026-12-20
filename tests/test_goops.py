import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gitops.minecraft import game
from gitops.observability.goops import notify


class Game(unittest.TestCase):
    def test_leaderboard_only_lists_saved_players_and_excludes_recipes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            players = root / "world/players"
            (players / "stats").mkdir(parents=True)
            (players / "advancements").mkdir()
            uid = "00000000-0000-0000-0000-000000000001"
            (root / "whitelist.json").write_text(
                json.dumps(
                    [
                        {"uuid": uid, "name": "Player1"},
                        {"uuid": uid[:-1] + "2", "name": "Absent"},
                    ]
                )
            )
            (players / "stats" / f"{uid}.json").write_text(
                json.dumps(
                    {
                        "stats": {
                            "minecraft:custom": {
                                "minecraft:play_time": 72000,
                                "minecraft:deaths": 4,
                            }
                        }
                    }
                )
            )
            (players / "advancements" / f"{uid}.json").write_text(
                json.dumps(
                    {
                        "minecraft:story/root": {"done": True},
                        "minecraft:recipes/tools/axe": {"done": True},
                        "minecraft:story/iron": {"done": False},
                        "DataVersion": 1234,
                    }
                )
            )
            self.assertEqual(
                game.leaderboard(root),
                [{"name": "Player1", "minutes": 60, "deaths": 4, "advancements": 1}],
            )

    def test_reject_unsafe_names_before_console(self) -> None:
        for name in ("Alex\nstop", "@a", "../../file", "a b"):
            self.assertEqual(game.approve(name), 400)

    def test_invalid_status_packet(self) -> None:
        with self.assertRaises(EOFError):
            game.number(io.BytesIO(b"\x80"))
        with self.assertRaises(ValueError):
            game.number(io.BytesIO(b"\xff" * 5))


class Mail(unittest.TestCase):
    def test_recipient_and_retry_key_are_fixed(self) -> None:
        with patch.object(
            notify,
            "urlopen",
            side_effect=lambda *a, **k: io.BytesIO(b'{"id":"receipt"}'),
        ) as send:
            for _ in range(2):
                notify.send([["12345", "GoopsFan"]], "test")
            one, two = [call.args[0] for call in send.call_args_list]
            self.assertTrue(one.headers["Idempotency-key"])
            self.assertEqual(
                one.headers["Idempotency-key"], two.headers["Idempotency-key"]
            )
            body = json.loads(one.data)
            self.assertEqual(body["to"], ["rupanpandyan@gmail.com"])
            self.assertIn("GoopsFan", body["text"])
            self.assertIn(notify.INBOX, body["text"])

    def test_mail_rejects_invalid_request(self) -> None:
        with self.assertRaises(ValueError):
            notify.send([["1", "a\nSubject: spam"]], "test")
