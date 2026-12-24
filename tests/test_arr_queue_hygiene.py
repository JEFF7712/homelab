"""Import-failure hygiene for the Lidarr download chain.

Covers the hygiene script gitops/media/arr-queue-hygiene/hygiene.py (loaded
from the rendered arr-queue-hygiene ConfigMap so tests track the shipped code)
plus the manifest wiring (CronJob, PVC mount, kustomization).
"""

import datetime
import unittest
from pathlib import Path

import yaml

from tests.gitops_render import config_map

ROOT = Path(__file__).resolve().parent.parent
HYGIENE_MANIFEST = ROOT / "gitops" / "media" / "arr-queue-hygiene.yaml"


def load_module():
    source = config_map("media", "arr-queue-hygiene")["data"]["hygiene.py"]
    compile(source, "hygiene.py", "exec")
    ns: dict = {"__name__": "hygiene_under_test"}
    exec(source, ns)
    return ns


MOD = load_module()
UTC = datetime.UTC


def record(
    rid=1,
    state="importFailed",
    completed="2026-09-20T00:00:00Z",
    title="Artist-Album (2024)",
    output="/config/extended/import/X",
):
    return {
        "id": rid,
        "title": title,
        "status": "completed",
        "trackedDownloadState": state,
        "trackedDownloadStatus": "warning",
        "estimatedCompletionTime": completed,
        "outputPath": output,
    }


class TestSelection(unittest.TestCase):
    def test_import_failed_and_old_is_selected(self):
        now = datetime.datetime(2026, 10, 2, tzinfo=UTC)
        got = MOD["select_stale"]([record()], now, 3)
        self.assertEqual(len(got), 1)

    def test_import_blocked_is_selected(self):
        now = datetime.datetime(2026, 10, 2, tzinfo=UTC)
        rec = record(rid=10, state="importBlocked")
        got = MOD["select_stale"]([rec], now, 3)
        self.assertEqual(len(got), 1)

    def test_downloading_with_completed_error_messages_is_selected(self):
        now = datetime.datetime(2026, 10, 2, tzinfo=UTC)
        rec = record(rid=11, state="downloading")
        rec["statusMessages"] = [
            {
                "title": "Autumn!-Monster (2021)",
                "messages": ["Unable to import automatically, found multiple artists"],
            }
        ]
        got = MOD["select_stale"]([rec], now, 3)
        self.assertEqual(len(got), 1)

    def test_arr_extended_ticks_timestamp_used(self):
        # 2026-10-02 12:03:50 UTC in .NET ticks
        ticks = 639265394307853204
        rec = record(rid=12, completed="2026-11-05T00:00:00Z")  # fresh Lidarr scan time
        rec["downloadId"] = f"Arr-Extended_Test-Release (2023)_{ticks}"
        now = datetime.datetime(2026, 10, 6, tzinfo=UTC)
        got = MOD["select_stale"]([rec], now, 3)
        self.assertEqual(len(got), 1)

    def test_fresh_import_failed_is_kept_for_manual_review(self):
        now = datetime.datetime(2026, 10, 2, tzinfo=UTC)
        rec = record(completed="2026-10-01T12:00:00Z")
        self.assertEqual(MOD["select_stale"]([rec], now, 3), [])

    def test_non_failed_states_ignored(self):
        now = datetime.datetime(2026, 10, 2, tzinfo=UTC)
        recs = [
            record(rid=1, state="imported"),
            record(rid=2, state="downloading"),
            record(rid=3, state="ImportFailed"),
        ]
        got = MOD["select_stale"](recs, now, 3)
        self.assertEqual([r["id"] for r in got], [3])

    def test_missing_timestamp_never_selected(self):
        now = datetime.datetime(2026, 10, 2, tzinfo=UTC)
        rec = record(completed=None)
        self.assertEqual(MOD["select_stale"]([rec], now, 3), [])

    def test_parse_time_rejects_garbage(self):
        self.assertIsNone(MOD["parse_time"]("not-a-date"))
        self.assertIsNone(MOD["parse_time"](None))
        parsed = MOD["parse_time"]("2026-10-01T22:21:00Z")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.tzinfo, UTC)


class TestQuarantinePath(unittest.TestCase):
    def test_import_dir_maps_into_quarantine(self):
        dest = MOD["quarantine_dir"](
            "/config/extended/import/Yandel-DND (2026)", "2026-10-02"
        )
        self.assertEqual(
            dest,
            "/lidarr-config/extended/import-quarantine-2026-10-02/Yandel-DND (2026)",
        )

    def test_other_paths_refused(self):
        self.assertIsNone(MOD["quarantine_dir"]("/data/music/Tool", "2026-10-02"))
        self.assertIsNone(MOD["quarantine_dir"]("/config/extended/import/", "x"))
        self.assertIsNone(MOD["quarantine_dir"]("/config/extended/import/a/b", "x"))
        self.assertIsNone(MOD["quarantine_dir"](None, "x"))


class TestRun(unittest.TestCase):
    def run_hygiene(self, queue_payload, catalog=None, **env):
        calls = []
        catalog = catalog or {}

        def fake_api(method, base, api_key, path, body=None, timeout=None):
            calls.append((method, path, body))
            if method == "GET" and path.startswith("/api/v1/queue"):
                return 200, queue_payload
            if method == "GET":
                return 200, catalog.get(path.split("?")[0].rsplit("/", 1)[-1], [])
            return 202, {}

        mod_api = MOD["api"]
        MOD["api"] = fake_api
        mod_move = MOD["move_to_quarantine"]
        MOD["move_to_quarantine"] = lambda src, dest: None
        mod_env = MOD["os"].environ
        saved = dict(mod_env)
        mod_env.clear()
        mod_env.update({"LIDARR_API_KEY": "k", "RETENTION_DAYS": "3"})
        mod_env.update(env)
        try:
            rc = MOD["run"]()
        finally:
            MOD["api"] = mod_api
            MOD["move_to_quarantine"] = mod_move
            mod_env.clear()
            mod_env.update(saved)
        return rc, calls

    def test_empty_queue_is_ok_without_delete(self):
        rc, calls = self.run_hygiene({"records": [], "totalRecords": 0})
        self.assertEqual(rc, 0)
        self.assertEqual([m for m, _, _ in calls if m != "GET"], [])

    def test_stale_items_deleted_without_blocklist(self):
        payload = {
            "records": [record(rid=7), record(rid=8, state="imported")],
            "totalRecords": 2,
        }
        rc, calls = self.run_hygiene(payload)
        self.assertEqual(rc, 0)
        deletes = [c for c in calls if c[0] == "DELETE"]
        self.assertEqual(len(deletes), 1)
        method, path, body = deletes[0]
        self.assertIn("/api/v1/queue/bulk", path)
        self.assertIn("blocklist=false", path)
        self.assertIn("removeFromClient=true", path)
        self.assertEqual(body, {"ids": [7]})

    def test_chunked_delete_over_100_items(self):
        records = [record(rid=i) for i in range(1, 251)]
        payload = {"records": records, "totalRecords": 250}
        rc, calls = self.run_hygiene(payload)
        self.assertEqual(rc, 0)
        deletes = [c for c in calls if c[0] == "DELETE"]
        self.assertEqual(len(deletes), 3)
        self.assertEqual(len(deletes[0][2]["ids"]), 100)
        self.assertEqual(len(deletes[1][2]["ids"]), 100)
        self.assertEqual(len(deletes[2][2]["ids"]), 50)

    def test_redundant_albums_unmonitored_per_artist(self):
        catalog = {
            "artist": [{"id": 9, "artistName": "Mustard"}],
            "album": [album(1, files=1), album(2)],
            "track": [track(1, "r1", has_file=True), track(2, "r1")],
        }
        rc, calls = self.run_hygiene(
            {"records": [], "totalRecords": 0}, catalog=catalog
        )
        self.assertEqual(rc, 0)
        puts = [c for c in calls if c[0] == "PUT"]
        self.assertEqual(
            puts,
            [("PUT", "/api/v1/album/monitor", {"albumIds": [2], "monitored": False})],
        )

    def test_redundant_albums_batched_across_artists(self):
        catalog = {
            "artist": [{"id": 1, "artistName": "A"}, {"id": 2, "artistName": "B"}],
            "album": [album(1, files=1), album(2)],
            "track": [track(1, "r1", has_file=True), track(2, "r1")],
        }
        rc, calls = self.run_hygiene(
            {"records": [], "totalRecords": 0}, catalog=catalog
        )
        self.assertEqual(rc, 0)
        puts = [c for c in calls if c[0] == "PUT"]
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][2]["albumIds"], [2, 2])

    def test_catalog_timeout_skips_artist_and_fails_run(self):
        calls = []

        def fake_api(method, base, api_key, path, body=None, timeout=None):
            calls.append((method, path))
            if path.startswith("/api/v1/queue"):
                return 200, {"records": [], "totalRecords": 0}
            if path == "/api/v1/artist":
                return 200, [{"id": 1}, {"id": 2}]
            if path.startswith("/api/v1/album?artistId=1"):
                raise MOD["ApiError"]("timed out")
            if path.startswith("/api/v1/album"):
                return 200, [album(1, files=1), album(2)]
            if path.startswith("/api/v1/track"):
                return 200, [track(1, "r1", has_file=True), track(2, "r1")]
            return 202, {}

        saved_api = MOD["api"]
        MOD["api"] = fake_api
        try:
            problems = MOD["unmonitor_redundant"]("http://lidarr", "k")
        finally:
            MOD["api"] = saved_api
        self.assertEqual(problems, ["timed out"])
        self.assertIn(("PUT", "/api/v1/album/monitor"), calls)

    def test_queue_timeout_still_runs_unmonitor_pass(self):
        calls = []

        def fake_api(method, base, api_key, path, body=None, timeout=None):
            calls.append((method, path))
            if path.startswith("/api/v1/queue"):
                raise MOD["ApiError"]("queue timed out")
            if path == "/api/v1/artist":
                return 200, [{"id": 1}]
            if path.startswith("/api/v1/album"):
                return 200, [album(1, files=1), album(2)]
            if path.startswith("/api/v1/track"):
                return 200, [track(1, "r1", has_file=True), track(2, "r1")]
            return 202, {}

        saved_api = MOD["api"]
        MOD["api"] = fake_api
        mod_env = MOD["os"].environ
        saved = dict(mod_env)
        mod_env.update({"LIDARR_API_KEY": "k", "RETENTION_DAYS": "3"})
        try:
            rc = MOD["run"]()
        finally:
            MOD["api"] = saved_api
            mod_env.clear()
            mod_env.update(saved)
        self.assertEqual(rc, 1)
        self.assertIn(("PUT", "/api/v1/album/monitor"), calls)

    def test_fetch_queue_requests_unknown_artists(self):
        calls = []

        def fake_api(method, base, api_key, path, body=None, timeout=None):
            calls.append(path)
            return 200, {"records": [], "totalRecords": 0}

        mod_api = MOD["api"]
        MOD["api"] = fake_api
        try:
            MOD["fetch_queue"]("http://lidarr.media", "testkey")
        finally:
            MOD["api"] = mod_api
        self.assertEqual(len(calls), 1)
        self.assertIn("includeUnknownArtistItems=true", calls[0])

    def test_api_failure_exits_nonzero(self):
        mod_api = MOD["api"]
        MOD["api"] = lambda *a, **k: (_ for _ in ()).throw(MOD["ApiError"]("down"))
        mod_env = MOD["os"].environ
        saved = dict(mod_env)
        mod_env.clear()
        mod_env.update({"LIDARR_API_KEY": "k"})
        try:
            self.assertEqual(MOD["run"](), 1)
        finally:
            MOD["api"] = mod_api
            mod_env.clear()
            mod_env.update(saved)

    def test_missing_key_fails(self):
        mod_env = MOD["os"].environ
        saved = dict(mod_env)
        mod_env.clear()
        try:
            self.assertEqual(MOD["run"](), 1)
        finally:
            mod_env.update(saved)


class TestManifests(unittest.TestCase):
    def docs(self):
        return list(yaml.safe_load_all(HYGIENE_MANIFEST.read_text(encoding="utf-8")))

    def test_cronjob_wiring(self):
        cj = next(d for d in self.docs() if d["kind"] == "CronJob")
        self.assertEqual(cj["metadata"]["name"], "arr-queue-hygiene")
        self.assertEqual(cj["spec"]["timeZone"], "America/Chicago")
        container = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][
            0
        ]
        self.assertTrue(
            container["image"].startswith(
                "registry.rupan.dev/upstream/docker.io/library/python@sha256:"
            )
        )
        self.assertEqual(container["command"], ["python3", "/app/hygiene.py"])
        self.assertIn({"secretRef": {"name": "media-app"}}, container["envFrom"])
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        mounts = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
        self.assertEqual(mounts["/lidarr-config"], "lidarr-config")


if __name__ == "__main__":
    unittest.main()


def album(aid, files=0, monitored=True, kind="Album"):
    return {
        "id": aid,
        "albumType": kind,
        "title": f"album {aid}",
        "monitored": monitored,
        "statistics": {"trackFileCount": files},
    }


def track(album_id, recording, has_file=False, title=None):
    return {
        "albumId": album_id,
        "foreignRecordingId": recording,
        "hasFile": has_file,
        "title": title or recording,
    }


class TestRedundantAlbums(unittest.TestCase):
    def test_duplicate_single_of_owned_recording_selected(self):
        albums = [album(1, files=1), album(2)]
        tracks = [track(1, "r1", has_file=True), track(2, "r1")]
        got = MOD["redundant_albums"](albums, tracks)
        self.assertEqual([a["id"] for a in got], [2])

    def test_album_with_any_unowned_recording_kept(self):
        albums = [album(1, files=1), album(2)]
        tracks = [track(1, "r1", has_file=True), track(2, "r1"), track(2, "r2")]
        self.assertEqual(MOD["redundant_albums"](albums, tracks), [])

    def test_single_matches_owned_title_with_other_recording(self):
        albums = [album(1, files=1), album(2, kind="Single"), album(3)]
        tracks = [
            track(1, "r1", has_file=True, title="No More Parties In L.A."),
            track(2, "r2", title="No More Parties in LA"),
            track(3, "r3", title="No More Parties In L.A."),
        ]
        got = MOD["redundant_albums"](albums, tracks)
        self.assertEqual([a["id"] for a in got], [2])

    def test_unmonitored_partial_or_trackless_albums_ignored(self):
        albums = [
            album(1, files=1),
            album(2, monitored=False),
            album(3, files=1),
            album(4),
        ]
        tracks = [
            track(1, "r1", has_file=True),
            track(2, "r1"),
            track(3, "r1"),
        ]
        self.assertEqual(MOD["redundant_albums"](albums, tracks), [])
