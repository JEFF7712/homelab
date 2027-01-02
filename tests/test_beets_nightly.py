"""Exercise the shipped nightly runner against real disposable SQLite libraries."""

import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from tests.gitops_render import config_map

ROOT = Path(__file__).resolve().parent.parent
CONFIG_MAP = config_map("media", "beets-config")
CONFIG = yaml.safe_load(CONFIG_MAP["data"]["config.yaml"])
MOD = {"__name__": "beets_under_test"}
exec(compile(CONFIG_MAP["data"]["nightly.py"], "nightly.py", "exec"), MOD)


def create_library(path, tracks=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "CREATE TABLE items (id INTEGER); CREATE TABLE albums (id INTEGER);"
        )
        conn.executemany("INSERT INTO items VALUES (?)", [(i,) for i in range(tracks)])
        if tracks:
            conn.execute("INSERT INTO albums VALUES (1)")


class FakeProcess:
    """Popen stand-in: ``finish`` runs once the importer is allowed to complete."""

    def __init__(self, finish, polls_before_exit=0):
        self.finish = finish
        self.polls_before_exit = polls_before_exit
        self.signals = []
        self.returncode = None

    def wait(self, timeout=None):
        if self.returncode is None:
            if self.polls_before_exit and not self.signals:
                self.polls_before_exit -= 1
                raise subprocess.TimeoutExpired("beet", timeout)
            self.returncode = 130 if self.signals else self.finish()
        return self.returncode

    def send_signal(self, number):
        self.signals.append(number)

    def kill(self):
        self.returncode = -9


class TestNightlyRunner(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.database = self.root / "persistent" / "library.db"
        self.state = self.database.parent / "state.pickle"
        self.config = self.root / "config.yaml"
        self.config.write_text(
            yaml.safe_dump(
                dict(CONFIG, library=str(self.database), statefile=str(self.state))
            )
        )

    def run_import(self, callback, paths=None, free=None, today=15):
        """Run with a fake importer; ``free`` yields successive free-space reads."""
        reads = iter(free or [])
        process = FakeProcess(callback)

        def popen(command, **kwargs):
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            process.command = command
            return process

        with (
            patch.object(MOD["subprocess"], "Popen", side_effect=popen) as command,
            patch.dict(
                MOD["run"].__globals__,
                free_bytes=lambda _: next(reads, MOD["MIN_FREE_BYTES"]),
            ),
        ):
            result = MOD["run"](self.config, paths or [], today=today)
        summary = json.loads((self.database.parent / "last-run.json").read_text())
        return result, summary, command.call_args.args[0] if command.called else None

    def test_first_import_reports_persisted_growth(self):
        def import_album():
            self.assertTrue(self.state.parent.is_dir())
            create_library(self.database, tracks=8)
            self.state.write_bytes(b"saved progress")
            return 0

        code, summary, command = self.run_import(
            import_album, ["/data/music/Artist/Album"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(summary["before"], {"tracks": 0, "albums": 0})
        self.assertEqual(summary["added"], {"tracks": 8, "albums": 1})
        self.assertEqual(command[-1], "/data/music/Artist/Album")
        self.assertIn("--resume", command)

    def test_success_without_imports_fails_for_empty_library(self):
        def skip_all():
            create_library(self.database)
            return 0

        code, summary, command = self.run_import(skip_all)
        self.assertEqual(code, 1)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(command[-1], CONFIG["directory"])

    def test_normal_night_examines_new_albums_only(self):
        create_library(self.database, tracks=8)
        code, summary, command = self.run_import(lambda: 0)
        self.assertEqual(code, 0)
        self.assertEqual(summary["mode"], "new_albums")
        self.assertIn("--resume", command)
        self.assertNotIn("--noincremental", command)
        self.assertNotIn("--from-logfile", command)

    def test_retry_day_retries_only_skipped_albums_not_yet_imported(self):
        music = self.root / "music"
        imported, pending, gone = (
            music / "Artist" / "Imported",
            music / "Artist" / "Pending",
            music / "Artist" / "Gone",
        )
        discs = (
            music / "Artist" / "Double" / "CD1",
            music / "Artist" / "Double" / "CD2",
        )
        for album in (imported, pending, *discs):
            album.mkdir(parents=True)
        self.database.parent.mkdir(parents=True)
        with sqlite3.connect(self.database) as conn:
            conn.executescript(
                "CREATE TABLE items (id INTEGER, path BLOB);"
                "CREATE TABLE albums (id INTEGER);"
            )
            conn.execute(
                "INSERT INTO items VALUES (1, ?)", (bytes(imported / "01.flac"),)
            )
            conn.execute("INSERT INTO albums VALUES (1)")
        log = self.root / "import.log"
        log.write_text(
            "import started Tue Dec 22 05:30:14 2026\n"
            f"skip {imported}\n"
            f"skip {pending}\n"
            f"skip {gone}\n"
            f"skip {discs[0]}; {discs[1]}\n"
            f"skip {pending}\n"
            f"duplicate-keep {imported}\n"
        )
        config = yaml.safe_load(self.config.read_text())
        config["import"]["log"] = str(log)
        self.config.write_text(yaml.safe_dump(config))

        code, summary, command = self.run_import(lambda: 0, today=1)

        self.assertEqual(code, 0)
        self.assertEqual(summary["mode"], "retry_skipped")
        self.assertIn("--noincremental", command)
        retry_log = Path(command[command.index("--from-logfile") + 1])
        # Imported and vanished albums drop out, repeats collapse, and the
        # two-disc album stays one entry so beets retries it whole.
        self.assertEqual(
            retry_log.read_text(),
            f"skip {pending}\nskip {discs[0]}; {discs[1]}\n",
        )

    def retry_fixture(self, *albums):
        music = self.root / "music" / "Artist"
        for album in albums:
            (music / album).mkdir(parents=True)
        self.database.parent.mkdir(parents=True)
        with sqlite3.connect(self.database) as conn:
            conn.executescript(
                "CREATE TABLE items (id INTEGER, path BLOB);"
                "CREATE TABLE albums (id INTEGER);"
                "INSERT INTO items VALUES (1, '/data/music/Other/01.flac');"
            )
        log = self.root / "import.log"
        log.write_text("".join(f"skip {music / album}\n" for album in albums))
        config = yaml.safe_load(self.config.read_text())
        config["import"]["log"] = str(log)
        self.config.write_text(yaml.safe_dump(config))
        return music, log

    def test_interrupted_retry_continues_next_night_where_it_stopped(self):
        music, log = self.retry_fixture("A", "B", "C")
        pending = self.database.parent / "retry-pending.json"
        # Last night's pass started at the end of the log, skipped A again
        # and was drained before B and C.
        pending.write_text(json.dumps({"log_offset": log.stat().st_size}))
        with log.open("a") as handle:
            handle.write(
                f"import started Fri Jan  1 05:30:00 2027\nskip {music / 'A'}\n"
            )

        code, summary, command = self.run_import(lambda: 0, today=2)

        self.assertEqual(code, 0)
        self.assertEqual(summary["mode"], "retry_skipped")
        retry_log = Path(command[command.index("--from-logfile") + 1])
        self.assertEqual(
            retry_log.read_text(), f"skip {music / 'B'}\nskip {music / 'C'}\n"
        )
        self.assertFalse(pending.exists())

    def test_drained_retry_stays_pending_and_completed_retry_ends(self):
        self.retry_fixture("A")
        with patch.dict(
            MOD["run"].__globals__,
            import_until_low_space=lambda *_: (130, "paused_node_drain"),
        ):
            _, paused, _ = self.run_import(lambda: 0, today=1)
        self.assertEqual(paused["status"], "paused_node_drain")
        self.assertTrue((self.database.parent / "retry-pending.json").exists())

        _, resumed, _ = self.run_import(lambda: 0, today=2)
        self.assertEqual(resumed["mode"], "retry_skipped")
        self.assertEqual(resumed["status"], "completed")

        _, normal, _ = self.run_import(lambda: 0, today=3)
        self.assertEqual(normal["mode"], "new_albums")

    def test_retry_day_with_nothing_skipped_runs_no_import(self):
        create_library(self.database, tracks=8)
        config = yaml.safe_load(self.config.read_text())
        config["import"]["log"] = str(self.root / "missing.log")
        self.config.write_text(yaml.safe_dump(config))

        code, summary, command = self.run_import(lambda: 0, today=1)

        self.assertEqual(code, 0)
        self.assertEqual(summary["status"], "completed")
        self.assertIsNone(command)

    def test_retry_day_does_not_override_explicit_paths(self):
        create_library(self.database, tracks=8)
        _, summary, command = self.run_import(
            lambda: 0, ["/data/music/Artist/Album"], today=1
        )
        self.assertEqual(summary["mode"], "new_albums")
        self.assertEqual(command[-1], "/data/music/Artist/Album")

    def test_incremental_no_change_is_success_with_existing_tracks(self):
        create_library(self.database, tracks=8)
        code, summary, _ = self.run_import(lambda: 0)
        self.assertEqual(code, 0)
        self.assertEqual(summary["added"], {"tracks": 0, "albums": 0})

    def test_importer_failure_preserves_exit_status_and_partial_progress(self):
        def interrupted():
            create_library(self.database, tracks=3)
            return 7

        code, summary, _ = self.run_import(interrupted)
        self.assertEqual(code, 7)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["after"]["tracks"], 3)

    def test_low_space_skips_import_without_failing(self):
        create_library(self.database, tracks=8)
        code, summary, command = self.run_import(lambda: 0, free=[10**9])
        self.assertEqual(code, 0)
        self.assertIsNone(command)
        self.assertEqual(summary["status"], "paused_low_space")
        self.assertIsNone(summary["import_exit_code"])

    def test_space_dropping_mid_run_interrupts_and_keeps_progress(self):
        floor = MOD["MIN_FREE_BYTES"]
        process = FakeProcess(lambda: 0, polls_before_exit=3)

        def popen(command, **kwargs):
            create_library(self.database, tracks=5)
            return process

        reads = iter([floor * 2, floor * 2, floor - 1, floor - 1])
        with (
            patch.object(MOD["subprocess"], "Popen", side_effect=popen),
            patch.dict(MOD["run"].__globals__, free_bytes=lambda _: next(reads)),
        ):
            # Any day but the monthly retry day, which runs no new-album import.
            code = MOD["run"](self.config, [], today=15)
        summary = json.loads((self.database.parent / "last-run.json").read_text())
        self.assertEqual(process.signals, [MOD["signal"].SIGINT])
        self.assertEqual(code, 0)
        self.assertEqual(summary["status"], "paused_low_space")
        self.assertEqual(summary["added"], {"tracks": 5, "albums": 1})
        self.assertEqual(summary["import_exit_code"], 130)

    def test_sigterm_node_drain_interrupts_cleanly_and_exits_zero(self):
        process = FakeProcess(lambda: 0, polls_before_exit=2)

        def popen(command, **kwargs):
            create_library(self.database, tracks=4)
            return process

        installed = {}

        def fake_signal(sig, handler):
            prev = installed.get(sig)
            installed[sig] = handler
            return prev

        def wait_and_drain(timeout=None):
            if not process.signals:
                installed[MOD["signal"].SIGTERM](MOD["signal"].SIGTERM, None)
                raise subprocess.TimeoutExpired("beet", timeout)
            process.returncode = 130
            return 130

        process.wait = wait_and_drain
        with (
            patch.object(MOD["subprocess"], "Popen", side_effect=popen),
            patch.object(MOD["signal"], "signal", side_effect=fake_signal),
            patch.dict(
                MOD["run"].__globals__, free_bytes=lambda _: MOD["MIN_FREE_BYTES"] * 2
            ),
        ):
            code = MOD["run"](self.config, [], today=15)
        summary = json.loads((self.database.parent / "last-run.json").read_text())
        self.assertEqual(process.signals, [MOD["signal"].SIGINT])
        self.assertEqual(code, 0)
        self.assertEqual(summary["status"], "paused_node_drain")
        self.assertEqual(summary["added"], {"tracks": 4, "albums": 1})

    def test_second_run_steps_aside_while_one_is_active(self):
        self.database.parent.mkdir(parents=True)
        with (self.database.parent / "nightly.lock").open("w") as held:
            MOD["fcntl"].flock(held, MOD["fcntl"].LOCK_EX)
            with patch.object(MOD["subprocess"], "Popen") as command:
                self.assertEqual(MOD["run"](self.config, []), 0)
            command.assert_not_called()
            self.assertFalse((self.database.parent / "last-run.json").exists())
        code, summary, _ = self.run_import(
            lambda: create_library(self.database, tracks=1) or 0
        )
        self.assertEqual((code, summary["status"]), (0, "completed"))

    def test_corrupt_library_stops_before_import(self):
        self.database.parent.mkdir()
        self.database.write_bytes(b"not a database")
        with patch.object(MOD["subprocess"], "Popen") as command:
            with self.assertRaises(sqlite3.DatabaseError):
                MOD["run"](self.config, [])
        command.assert_not_called()


class TestNightlyConfiguration(unittest.TestCase):
    def test_matching_and_durable_state(self):
        self.assertIn("musicbrainz", CONFIG["plugins"].split())
        self.assertEqual(
            Path(CONFIG["statefile"]).parent, Path(CONFIG["library"]).parent
        )
        # Skips are recorded; the monthly retry pass revisits them.
        self.assertFalse(CONFIG["import"]["incremental_skip_later"])
        self.assertEqual(CONFIG["import"]["quiet_fallback"], "skip")
        self.assertFalse(CONFIG["import"]["move"])
        self.assertFalse(CONFIG["import"]["copy"])
        self.assertTrue(CONFIG["import"]["write"])

    def test_no_whole_file_rewrites(self):
        # tank/media snapshots pin rewritten files; embedart and scrub rewrite
        # every audio file and nearly filled the pool on 2026-11-15.
        plugins = CONFIG["plugins"].split()
        self.assertNotIn("embedart", plugins)
        self.assertNotIn("scrub", plugins)

    def test_genres_fill_gaps_without_overwriting(self):
        # Music lighting reads genres through Navidrome; lastgenre only fills
        # albums that have none.
        self.assertIn("lastgenre", CONFIG["plugins"].split())
        self.assertFalse(CONFIG["lastgenre"]["force"])

    def test_serial_execution_and_runner_mount(self):
        cron = next(
            d
            for d in yaml.safe_load_all((ROOT / "gitops/media/music.yaml").read_text())
            if d["kind"] == "CronJob" and d["metadata"]["name"] == "beets-nightly"
        )
        self.assertEqual(cron["spec"]["concurrencyPolicy"], "Forbid")
        job = cron["spec"]["jobTemplate"]["spec"]
        self.assertEqual(job["backoffLimit"], 0)
        spec = job["template"]["spec"]
        self.assertEqual(spec["restartPolicy"], "Never")
        container = spec["containers"][0]
        self.assertEqual(container["command"], ["python3", "/config/nightly.py"])
        self.assertTrue(
            next(m for m in container["volumeMounts"] if m["name"] == "beets-config")[
                "readOnly"
            ]
        )
        self.assertFalse(
            next(m for m in container["volumeMounts"] if m["name"] == "media").get(
                "readOnly", False
            )
        )


if __name__ == "__main__":
    unittest.main()
