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

    def test_bedrock_ids_come_only_from_the_authentication_log_line(self) -> None:
        uid = "00000000-0000-0000-0009-01f64f65c7c3"
        text = f"Floodgate player who is logged in as .Cool_Kid {uid} joined"
        with patch.object(game, "bedrock", {}):
            game.observe(
                f"[22:51:02] [Server thread/INFO]: <Mallory> {text}", {}, Path()
            )
            self.assertEqual(game.bedrock, {})
            game.observe(f"[22:51:02] [pool-4-thread-1/INFO]: {text}", {}, Path())
            with patch.object(game, "urlopen") as fetch:
                self.assertEqual(game.bedrock_profile(".cool_kid"), (uid, ".cool_kid"))
                fetch.assert_not_called()

    def test_bedrock_lookup_converts_the_xbox_id(self) -> None:
        with patch.object(game, "bedrock", {}), patch.object(game, "urlopen") as fetch:
            fetch.return_value.__enter__.return_value = io.BytesIO(
                b'{"xuid": 2535433196947395}'
            )
            self.assertEqual(
                game.bedrock_profile(".Sixteen_Letters_"),
                (str(game.UUID(int=2535433196947395)), ".Sixteen_Letters"),
            )
            self.assertTrue(fetch.call_args.args[0].endswith("/Sixteen%20Letters%20"))

    def test_reject_unsafe_names_before_console(self) -> None:
        for name in ("Alex\nstop", "@a", "../../file", "a b", "..", ".new\n", "..abc"):
            self.assertEqual(game.approve(name), 400)

    def test_console_probes_are_parsed_and_hidden(self) -> None:
        state: dict = {}
        game.ready.clear()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = [
                "[18:45:31] [Server thread/INFO]: System chat: The game is running normally",
                "[18:45:31] [Server thread/INFO]: System chat: Target tick rate: 20.0 per second.",
                "Average time per tick: 62.5ms (Target: 50.0ms)",
                "[18:45:31] [Server thread/INFO]: System chat: Percentiles: P50: 0.0ms "
                "P95: 2.4ms P99: 13.3ms. Sample: 100",
            ]
            self.assertEqual(
                [game.observe(line, state, root) for line in lines], [False] * 4
            )
            self.assertEqual(state, {"mspt": 62.5, "tps": 16.0, "p95": 2.4})
            self.assertTrue(
                game.observe(
                    "[18:46:59] [Server thread/INFO]: System chat: [Chunky] Task running "
                    "for minecraft:overworld. Processed: 27 chunks (0.46%), ETA: 0:05:27",
                    state,
                    root,
                )
            )
            self.assertEqual(state["pregen"], 0.46)
            game.observe(
                "[18:47:44] [Chunky Region Reader/INFO]: System chat: [Chunky] Task "
                "finished for minecraft:overworld. Processed: 49 chunks (100.00%)",
                state,
                root,
            )
            self.assertTrue((root / ".pregen-done").exists())
            self.assertTrue(
                game.observe(
                    '[18:45:30] [Server thread/INFO]: Done (0.998s)! For help, type "help"',
                    state,
                    root,
                )
            )
            self.assertTrue(game.ready.is_set())

    def test_allow_appends_profile_without_dropping_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = {"uuid": "00000000-0000-0000-0000-000000000001", "name": "One"}
            (root / "whitelist.json").write_text(json.dumps([first]))
            game.allow(root, "00000000-0000-0000-0000-000000000002", "Two")
            self.assertEqual(
                json.loads((root / "whitelist.json").read_text()),
                [
                    first,
                    {"uuid": "00000000-0000-0000-0000-000000000002", "name": "Two"},
                ],
            )

    def test_mirror_updates_changes_and_removes_stale_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp, "world"), Path(tmp, "copy")
            (source / "region").mkdir(parents=True)
            (source / "region/r.0.0.mca").write_text("new")
            (source / "level.dat").write_text("level")
            (target / "region").mkdir(parents=True)
            (target / "region/r.0.0.mca").write_text("old")
            (target / "stale").mkdir()
            game.mirror(source, target)
            self.assertEqual((target / "region/r.0.0.mca").read_text(), "new")
            self.assertEqual((target / "level.dat").read_text(), "level")
            self.assertFalse((target / "stale").exists())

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

    def test_outage_alerts_once_after_sustained_failure_and_on_recovery(self) -> None:
        failures, alerted, sent = 0, False, []
        checks = [["down"]] * (notify.DOWN_AFTER + 3) + [[], []]
        for found in checks:
            failures, alerted, subject = notify.transition(failures, alerted, found)
            if subject:
                sent.append(subject)
        self.assertEqual(sent, ["goops server is down", "goops server is back up"])

    def test_restart_blip_does_not_alert(self) -> None:
        failures, alerted = 0, False
        for found in [["down"]] * (notify.DOWN_AFTER - 1) + [[]]:
            failures, alerted, subject = notify.transition(failures, alerted, found)
            self.assertIsNone(subject)
        self.assertEqual((failures, alerted), (0, False))

    def test_outage_mail_goes_only_to_owner(self) -> None:
        mail = notify.outage_mail("goops server is down", ["Game failed"], 0)
        self.assertEqual(mail["to"], ["rupanpandyan@gmail.com"])
        self.assertIn("Game failed", mail["text"])
        self.assertIn("1970-01-01 00:00 UTC", mail["text"])

    def test_mail_rejects_invalid_request(self) -> None:
        with self.assertRaises(ValueError):
            notify.send([["1", "a\nSubject: spam"]], "test")
