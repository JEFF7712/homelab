from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import eventstreams
import jobs


class TestWindow(unittest.TestCase):
    def test_window_spans_and_wraps(self) -> None:
        window = jobs.parse_window("2-10")
        self.assertEqual(
            [h for h in range(24) if jobs.in_window(h, window)], list(range(2, 10))
        )
        night = jobs.parse_window("22-6")
        self.assertTrue(jobs.in_window(23, night))
        self.assertTrue(jobs.in_window(5, night))
        self.assertFalse(jobs.in_window(12, night))

    def test_bad_windows_are_rejected(self) -> None:
        for spec in ("5-5", "25-3", "x-2"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                jobs.parse_window(spec)


class TestLibraryPaths(unittest.TestCase):
    def test_paths_stay_inside_the_library(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "music"
            (root / "Artist").mkdir(parents=True)
            song = root / "Artist" / "song.flac"
            song.write_bytes(b"")
            self.assertEqual(
                jobs.library_path(root, "Artist/song.flac"), song.resolve()
            )
            # Navidrome may report absolute paths under its music folder.
            self.assertEqual(
                jobs.library_path(root, (root / "Artist/song.flac").as_posix()),
                song.resolve(),
            )
            self.assertIsNone(jobs.library_path(root, "../secret"))
            self.assertIsNone(jobs.library_path(root, "/etc/passwd"))
            self.assertIsNone(jobs.library_path(root, ""))
            (root / "escape").symlink_to("/etc")
            self.assertIsNone(jobs.library_path(root, "escape/passwd"))


class TestStore(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.path = Path(self._directory.name)
        self.store = jobs.Store(self.path)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def test_on_demand_runs_first_and_at_any_hour(self) -> None:
        self.store.ask_batch(["a", "b"])
        self.store.ask_now("c")
        self.assertEqual(self.store.next(batch_open=False), "c")
        self.assertIsNone(self.store.next(batch_open=False))
        self.assertEqual(self.store.next(batch_open=True), "a")

    def test_batch_queue_survives_a_restart_and_skips_finished_songs(self) -> None:
        self.assertEqual(self.store.ask_batch(["a", "b", "a"]), 2)
        self.store.save("a", {"version": 1}, {"version": 1, "events": {}})
        restarted = jobs.Store(self.path)
        self.assertEqual(restarted.next(batch_open=True), "b")
        self.assertEqual(restarted.ask_batch(["a"]), 0)
        self.assertEqual(restarted.timeline("a"), {"version": 1})

    def test_repeated_failures_leave_the_batch_until_asked_for(self) -> None:
        for _ in range(jobs.MAX_FAILURES):
            self.store.fail("bad")
        self.assertEqual(self.store.ask_batch(["bad"]), 0)
        self.assertEqual(self.store.status().failed, 1)
        self.store.ask_now("bad")
        self.assertEqual(self.store.next(batch_open=False), "bad")

    def test_status_counts_timelines_not_bookkeeping(self) -> None:
        self.store.ask_batch(["a", "b"])
        self.store.save("a", {"version": 1})
        status = self.store.status()
        self.assertEqual((status.done, status.queued_batch), (1, 2))


class TestRich(unittest.TestCase):
    """A song asked for rich is done only once its events are rich; others
    keep the cheap tier."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name)
        self.store = jobs.Store(self.path)
        for song in ("a", "b"):
            self.store.save(song, {"version": jobs.SCHEMA_VERSION})
            self.store.save(song, None, self.events(eventstreams.BASE_SIX))

    def tearDown(self) -> None:
        self.directory.cleanup()

    @staticmethod
    def events(six: str) -> dict:
        return {"version": jobs.EVENTS_VERSION, "separation": {"six": six}}

    def test_asking_rich_reopens_a_cheap_song_until_rich_events_land(self) -> None:
        self.assertTrue(self.store.done("a"))
        self.store.ask_now("a", rich=True)
        self.assertFalse(self.store.done("a"))
        self.assertTrue(self.store.rich("a"))
        self.assertFalse(self.store.rich("b"))
        self.assertEqual(self.store.next(batch_open=False), "a")
        self.store.save("a", None, self.events(eventstreams.RICH_SIX))
        self.assertTrue(self.store.done("a"))
        # Both sets survive a restart.
        restarted = jobs.Store(self.path)
        self.assertTrue(restarted.rich("a") and restarted.done("a"))

    def test_on_demand_songs_survive_a_server_restart(self) -> None:
        self.store.ask_now("a", rich=True)
        self.store.ask_now("c")
        restarted = jobs.Store(self.path)
        self.assertEqual(restarted.status().queued_now, 2)
        self.assertEqual(restarted.next(batch_open=False), "a")
        self.assertEqual(jobs.Store(self.path).status().queued_now, 1)

    def test_rich_batches_backfill_songs_that_have_cheap_events(self) -> None:
        self.assertEqual(self.store.ask_batch(["a", "b"]), 0)
        self.assertEqual(self.store.ask_batch(["a"], rich=True), 1)
        self.assertEqual(self.store.status().queued_backfill, 1)
        self.assertEqual(self.store.next(batch_open=True), "a")
        # Cheap events saved later (an old worker) make it pending again.
        self.store.save("a", None, self.events(eventstreams.RICH_SIX))
        self.store.save("a", None, self.events(eventstreams.BASE_SIX))
        self.assertFalse(self.store.done("a"))


class TestEvents(unittest.TestCase):
    """A song is done with a timeline and an events file; songs that only
    lack events wait behind songs with no timeline at all."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name)
        self.store = jobs.Store(self.path)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_timeline_only_songs_backfill_after_new_songs(self) -> None:
        self.store.save("old", {"version": jobs.SCHEMA_VERSION})
        self.assertEqual(self.store.ask_batch(["old", "new"]), 2)
        status = self.store.status()
        self.assertEqual((status.queued_batch, status.queued_backfill), (1, 1))
        self.assertEqual(self.store.next(batch_open=True), "new")
        self.assertEqual(self.store.next(batch_open=True), "old")
        restarted = jobs.Store(self.path)
        self.assertEqual(restarted.status().queued_backfill, 0)

    def test_events_and_timeline_are_saved_and_kept_apart(self) -> None:
        self.store.save("a", {"version": jobs.SCHEMA_VERSION})
        self.assertFalse(self.store.done("a"))
        self.store.save("a", None, {"version": jobs.EVENTS_VERSION, "events": {}})
        self.assertTrue(self.store.done("a"))
        # A new timeline must not remove the events beside it.
        self.store.save("a", {"version": jobs.SCHEMA_VERSION, "bpm": 90})
        self.assertEqual(
            self.store.events("a"), {"version": jobs.EVENTS_VERSION, "events": {}}
        )
        self.assertEqual(self.store.timeline("a")["bpm"], 90)
        status = self.store.status()
        self.assertEqual((status.done, status.events_done), (1, 1))
        self.assertEqual(jobs.Store(self.path).status().events_done, 1)
        self.assertEqual(self.store.ask_batch(["a"]), 0)

    def test_older_event_versions_count_as_missing_and_are_replaced(self) -> None:
        self.store.save("a", {"version": jobs.SCHEMA_VERSION})
        old = self.path / jobs.events_name("a").replace(
            f".events.v{jobs.EVENTS_VERSION}", ".events.v0"
        )
        old.write_text("{}")
        self.assertFalse(self.store.has_events("a"))
        self.store.save("a", None, {"events": {}})
        self.assertFalse(old.exists())
        self.assertTrue(self.store.has("a"))


class TestClaims(unittest.TestCase):
    """The server role hands songs to a GPU worker Job over HTTP."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.store = jobs.Store(Path(self.directory.name))

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_one_song_out_at_a_time_until_its_result(self) -> None:
        self.store.ask_now("a")
        self.store.ask_now("b")
        self.assertEqual(self.store.claim(True, now=0), "a")
        self.assertIsNone(self.store.claim(True, now=10))
        self.store.save("a", {"version": jobs.SCHEMA_VERSION})
        self.assertEqual(self.store.claim(True, now=20), "b")

    def test_an_expired_claim_counts_as_a_failure(self) -> None:
        self.store.ask_now("a")
        self.store.ask_batch(["b"])
        self.assertEqual(self.store.claim(True, now=0), "a")
        later = jobs.CLAIM_LEASE_SECONDS + 1
        self.assertEqual(self.store.claim(True, now=later), "b")
        self.assertEqual(self.store._failures, {"a": 1})

    def test_pending_respects_the_batch_window(self) -> None:
        self.assertFalse(self.store.pending(True))
        self.store.ask_batch(["a"])
        self.assertFalse(self.store.pending(False))
        self.assertTrue(self.store.pending(True))
        self.store.ask_now("b")
        self.assertTrue(self.store.pending(False))

    def test_done_count_is_kept_without_rescanning(self) -> None:
        self.store.save("a", {"version": jobs.SCHEMA_VERSION})
        self.store.save("a", {"version": jobs.SCHEMA_VERSION})
        self.assertEqual(self.store.status().done, 1)
        self.assertEqual(jobs.Store(Path(self.directory.name)).status().done, 1)

    def test_failed_worker_jobs_hold_off_a_relaunch(self) -> None:
        import server

        self.assertFalse(server.worker_job_blocks([]))
        self.assertFalse(server.worker_job_blocks([{"status": {"succeeded": 1}}]))
        self.assertTrue(server.worker_job_blocks([{"status": {}}]))
        self.assertTrue(server.worker_job_blocks([{"status": {"failed": 1}}]))

    def test_only_this_servers_worker_may_claim_or_report(self) -> None:
        import server

        self.assertTrue(server.authorized("t0k", "Bearer t0k"))
        self.assertFalse(server.authorized("t0k", "Bearer other"))
        self.assertFalse(server.authorized("t0k", None))
        # The all role has no token: nothing may use the worker endpoints.
        self.assertFalse(server.authorized(None, "Bearer "))

    def test_worker_job_runs_the_servers_image_with_its_token(self) -> None:
        import server

        template = {
            "spec": {"template": {"spec": {"containers": [{"image": "stale"}]}}}
        }
        job = server.worker_job(template, "registry/app@sha256:abc", "t0k")
        container = job["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], "registry/app@sha256:abc")
        self.assertIn({"name": "SONG_TIMELINE_TOKEN", "value": "t0k"}, container["env"])
        # The template itself is left untouched for the next Job.
        self.assertEqual(
            template["spec"]["template"]["spec"]["containers"][0], {"image": "stale"}
        )


class TestVersions(unittest.TestCase):
    def test_older_timelines_count_as_not_done_and_are_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            old = path / jobs.store_name("a").replace(f".v{jobs.SCHEMA_VERSION}", "")
            old.write_text('{"version": 1}')
            store = jobs.Store(path)
            self.assertFalse(store.has("a"))
            self.assertIsNone(store.timeline("a"))
            self.assertEqual(store.ask_batch(["a"]), 1)
            self.assertEqual(store.status().done, 0)
            store.save("a", {"version": jobs.SCHEMA_VERSION})
            self.assertFalse(old.exists())
            self.assertTrue(store.has("a"))
            self.assertEqual(store.status().done, 1)


if __name__ == "__main__":
    unittest.main()
