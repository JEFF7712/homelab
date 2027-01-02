import datetime
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from scripts.ci.platform_backup import (
    rotate_check_partition,
    run_backup,
    run_drill,
    run_maintenance,
    snapshot_couchdb,
    snapshot_home_assistant_config,
    snapshot_sqlite_tree,
    snapshot_vaultwarden_data,
    verify_restored_backup,
)


class BookshelfStateBackupTests(unittest.TestCase):
    def test_wal_commits_survive_without_stale_sidecars_or_pid(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            connections = []
            try:
                for name in ("readarr.db", "cache.db", "logs.db"):
                    connection = sqlite3.connect(source / name)
                    connections.append(connection)
                    connection.execute("PRAGMA journal_mode=WAL")
                    connection.execute("CREATE TABLE evidence(value TEXT)")
                    connection.execute(
                        "INSERT INTO evidence VALUES ('committed-in-wal')"
                    )
                    connection.commit()
                (source / "config.xml").write_text("<Config/>")
                (source / "readarr.pid").write_text("123")
                target = root / "restore"
                snapshot_sqlite_tree(source, target)
                for name in ("readarr.db", "cache.db", "logs.db"):
                    self.assertFalse((target / (name + "-wal")).exists())
                    self.assertFalse((target / (name + "-shm")).exists())
                    with closing(sqlite3.connect(target / name)) as restored:
                        self.assertEqual(
                            restored.execute("PRAGMA integrity_check").fetchone(),
                            ("ok",),
                        )
                        self.assertEqual(
                            restored.execute("SELECT value FROM evidence").fetchone(),
                            ("committed-in-wal",),
                        )
                self.assertTrue((target / "config.xml").is_file())
                self.assertFalse((target / "readarr.pid").exists())
            finally:
                for connection in connections:
                    connection.close()

    def test_state_cannot_escape_through_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "readarr.db").symlink_to(root / "outside.db")
            with self.assertRaisesRegex(ValueError, "symlinks"):
                snapshot_sqlite_tree(source, root / "backup")

    def test_missing_authoritative_state_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "missing readarr.db"):
                snapshot_sqlite_tree(root, root / "backup")

    def test_nfs_backup_rejects_wrong_host_or_escaping_path(self) -> None:
        with self.assertRaisesRegex(ValueError, "nas-01"):
            run_backup("homelab-04", bookshelf_config=Path("/tank/cluster/books"))
        for path in ("/tank/cluster/../persist", "/persist/forgejo", "/tank/cluster"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                run_backup("nas-01", bookshelf_config=Path(path))


class HomeAssistantConfigBackupTests(unittest.TestCase):
    def test_copies_state_and_drops_regenerable_bulk(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / ".storage").mkdir(parents=True)
            (source / ".storage/core.config_entries").write_text("{}")
            (source / ".storage/auth").write_text("{}")
            (source / "configuration.yaml").write_text("default_config:\n")
            (source / "secrets.yaml").write_text("x: y\n")
            for bulky in ("backups", "deps", "tts", ".cache"):
                (source / bulky).mkdir()
                (source / bulky / "blob").write_text("large")
            (source / "home-assistant.log").write_text("log")
            (source / "home-assistant.log.1").write_text("log")
            (source / "watchman_v2.db-journal").write_text("j")
            target = root / "stage"
            snapshot_home_assistant_config(source, target)
            self.assertTrue((target / ".storage/core.config_entries").is_file())
            self.assertTrue((target / ".storage/auth").is_file())
            self.assertTrue((target / "secrets.yaml").is_file())
            for gone in (
                "backups",
                "deps",
                "tts",
                ".cache",
                "home-assistant.log",
                "home-assistant.log.1",
                "watchman_v2.db-journal",
            ):
                self.assertFalse((target / gone).exists(), gone)

    def test_symlinks_are_kept_as_links_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / ".storage").mkdir(parents=True)
            (source / ".storage/core.config_entries").write_text("{}")
            (source / "configuration.yaml").write_text("")
            (root / "outside").write_text("secret elsewhere")
            (source / "escape").symlink_to(root / "outside")
            target = root / "stage"
            snapshot_home_assistant_config(source, target)
            self.assertTrue((target / "escape").is_symlink())

    def test_missing_authoritative_state_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "core.config_entries"):
                snapshot_home_assistant_config(root, root / "stage")

    def test_rejects_wrong_host_or_escaping_path(self) -> None:
        with self.assertRaisesRegex(ValueError, "nas-01"):
            run_backup(
                "homelab-04", home_assistant_config=Path("/tank/cluster/ha-config")
            )
        for path in ("/tank/cluster/../persist", "/persist/ha", "/tank/cluster"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                run_backup("nas-01", home_assistant_config=Path(path))


def fake_btrfs(command: list[str]) -> bool:
    """Stand in for btrfs, which the test filesystem may lack."""
    if command[:3] == ["btrfs", "subvolume", "snapshot"]:
        source, target = Path(command[-2]), Path(command[-1])
        shutil.copytree(
            source, target, ignore=shutil.ignore_patterns("platform-backup")
        )
    elif command[:3] == ["btrfs", "subvolume", "delete"]:
        shutil.rmtree(command[-1])
    else:
        return False
    return True


class PlatformBackupStagingTests(unittest.TestCase):
    @patch("scripts.ci.platform_backup.subprocess.run")
    def test_snapshot_uses_persistent_storage_and_cleans_up(self, run):
        with tempfile.TemporaryDirectory() as temporary:
            persist = Path(temporary)
            database = persist / "woodpecker/server-data/woodpecker.sqlite"
            database.parent.mkdir(parents=True)
            with sqlite3.connect(database) as connection:
                connection.execute("CREATE TABLE evidence (value TEXT)")
                connection.execute("INSERT INTO evidence VALUES ('superseded')")

            (persist / "woodpecker/signature.pem").write_text("key")
            leftover = persist / "platform-backup/platform-backup-killed"
            leftover.mkdir(parents=True)
            (leftover / "stale.sqlite").write_text("partial")
            (persist / "platform-backup/frozen").mkdir()

            uploads = []

            def verify_stage(command, *, check, cwd=None):
                self.assertTrue(check)
                if fake_btrfs(command):
                    return
                self.assertIn("backup", command)
                uploads.append(command)
                self.assertFalse(leftover.exists())
                # What a restore gets: only the uploaded files, the log included.
                restored = persist / "restored"
                restored.mkdir()
                for path in command[command.index("sovereign-platform") + 1 :]:
                    shutil.copy(cwd / path, restored)
                self.assertTrue((restored / "signature.pem").exists())
                verify_restored_backup(restored)
                with closing(
                    sqlite3.connect(restored / "woodpecker.sqlite")
                ) as connection:
                    self.assertEqual(
                        connection.execute("SELECT value FROM evidence").fetchone(),
                        ("retained",),
                    )

            run.side_effect = verify_stage
            # An open connection keeps the last commit in the write-ahead log.
            with closing(sqlite3.connect(database)) as live:
                live.execute("PRAGMA journal_mode=WAL")
                live.execute("DELETE FROM evidence")
                live.execute("INSERT INTO evidence VALUES ('retained')")
                live.commit()
                self.assertTrue(database.with_name(database.name + "-wal").exists())
                run_backup("homelab-04", persist_root=persist)
            self.assertEqual(len(uploads), 1)
            self.assertEqual(list((persist / "platform-backup").iterdir()), [])

    def nas_persist(self, root: Path) -> Path:
        frozen = root / ".zfs/snapshot/platform-backup"
        for name in ("forgejo", "garage", "niks3"):
            (frozen / name).mkdir(parents=True)
        database = root / "tofu-state/state.sqlite"
        database.parent.mkdir()
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE t (x INT)")
        return frozen

    def run_nas(self, persist: Path, leftover: str = "", fail: bool = False):
        commands = []
        staged = []

        def fake_run(command, **kwargs):
            commands.append(command)
            if command[:2] == ["zfs", "list"]:
                return subprocess.CompletedProcess(command, command[-1] != leftover)
            if command[0] == "restic":
                staged.append(
                    sorted(
                        str(path.relative_to(kwargs["cwd"]))
                        for path in kwargs["cwd"].rglob("*")
                        if path.is_file()
                    )
                )
                if fail:
                    raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch("scripts.ci.platform_backup.subprocess.run", side_effect=fake_run):
            try:
                run_backup("nas-01", persist_root=persist)
            except subprocess.CalledProcessError:
                self.assertTrue(fail)
        self.assertEqual(list((persist / "platform-backup").iterdir()), [])
        return commands, staged

    def test_nas_backup_reads_bulk_state_from_the_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            persist = Path(temporary)
            frozen = self.nas_persist(persist)
            commands, staged = self.run_nas(persist)
            self.assertEqual(staged, [["tofu-state/state.sqlite"]])
            self.assertEqual(
                [c[2:] for c in commands if c[:2] == ["zfs", "snapshot"]],
                [
                    ["zroot/persist@platform-backup", "zroot/forgejo@platform-backup"],
                    ["tank/forgejo@platform-backup", "tank/s3@platform-backup"],
                ],
            )
            upload = next(c for c in commands if c[0] == "restic")
            self.assertEqual(
                upload[upload.index("sovereign-platform") + 1 :],
                [
                    ".",
                    *(str(frozen / name) for name in ("forgejo", "garage", "niks3")),
                    "/tank/forgejo/.zfs/snapshot/platform-backup",
                    "/tank/forgejo-nvme/.zfs/snapshot/platform-backup",
                    "/tank/s3/.zfs/snapshot/platform-backup",
                ],
            )
            # The same paths again, or restic reads every file again.
            again, _ = self.run_nas(persist)
            self.assertEqual(next(c for c in again if c[0] == "restic"), upload)

    def test_nas_backup_replaces_a_killed_runs_snapshot_and_removes_its_own(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            persist = Path(temporary)
            self.nas_persist(persist)
            stale = "zroot/forgejo@platform-backup"
            for fail in (False, True):
                with self.subTest(fail=fail):
                    commands, _ = self.run_nas(persist, leftover=stale, fail=fail)
                    destroyed = [c[2] for c in commands if c[:2] == ["zfs", "destroy"]]
                    self.assertEqual(destroyed[0], stale)
                    self.assertEqual(
                        destroyed[1:],
                        [
                            "zroot/persist@platform-backup",
                            "zroot/forgejo@platform-backup",
                            "tank/forgejo@platform-backup",
                            "tank/s3@platform-backup",
                        ],
                    )

    def test_nas_backup_refuses_a_snapshot_without_forgejo(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            persist = Path(temporary)
            (self.nas_persist(persist) / "forgejo").rmdir()
            with self.assertRaisesRegex(ValueError, "forgejo is missing"):
                self.run_nas(persist)

    @patch("scripts.ci.platform_backup.subprocess.run")
    def test_failed_upload_cleans_persistent_stage(self, run):
        with tempfile.TemporaryDirectory() as temporary:
            persist = Path(temporary)
            database = persist / "woodpecker/server-data/woodpecker.sqlite"
            database.parent.mkdir(parents=True)
            with sqlite3.connect(database) as connection:
                connection.execute("CREATE TABLE evidence (value TEXT)")

            def fail_upload(command, **kwargs):
                if not fake_btrfs(command):
                    raise subprocess.CalledProcessError(1, command)

            run.side_effect = fail_upload
            with self.assertRaises(subprocess.CalledProcessError):
                run_backup("homelab-04", persist_root=persist)
            self.assertEqual(list((persist / "platform-backup").iterdir()), [])


class PlatformBackupMaintenanceTests(unittest.TestCase):
    def test_partition_rotation_cycles_from_1_to_20_and_wraps(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = Path(temp_dir) / "check-partition"
            # 1. Uninitialized state
            p1 = rotate_check_partition(state_file)
            self.assertEqual(p1, 1)
            self.assertEqual(state_file.read_text().strip(), "2")

            # 2. Next run
            p2 = rotate_check_partition(state_file)
            self.assertEqual(p2, 2)
            self.assertEqual(state_file.read_text().strip(), "3")

            # 3. Wrapping at 20
            state_file.write_text("20\n")
            p20 = rotate_check_partition(state_file)
            self.assertEqual(p20, 20)
            self.assertEqual(state_file.read_text().strip(), "1")

            # 4. Invalid content recovers gracefully
            state_file.write_text("corrupt\n")
            p_rec = rotate_check_partition(state_file)
            self.assertEqual(p_rec, 1)
            self.assertEqual(state_file.read_text().strip(), "2")

    @patch("scripts.ci.platform_backup.subprocess.run")
    def test_maintenance_enforces_nas_01_ownership(self, mock_run) -> None:
        with self.assertRaisesRegex(ValueError, "designated exclusively to nas-01"):
            run_maintenance("homelab-04")
        self.assertEqual(mock_run.call_count, 0)

    @patch("scripts.ci.platform_backup.subprocess.run")
    def test_maintenance_runs_prune_and_rotated_check(self, mock_run) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = Path(temp_dir) / "check-partition"
            state_file.write_text("5\n")
            run_maintenance("nas-01", partition_state_file=state_file)

            self.assertEqual(mock_run.call_count, 2)
            forget_cmd = mock_run.call_args_list[0].args[0]
            check_cmd = mock_run.call_args_list[1].args[0]

            self.assertEqual(forget_cmd[0], "restic")
            self.assertIn("forget", forget_cmd)
            self.assertIn("--prune", forget_cmd)

            self.assertEqual(check_cmd[0], "restic")
            self.assertIn("check", check_cmd)
            self.assertIn("--read-data-subset=5/20", check_cmd)
            self.assertEqual(state_file.read_text().strip(), "6")


class PlatformBackupVerifyRestoreTests(unittest.TestCase):
    def test_verify_rolls_back_a_transaction_the_snapshot_caught(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            live = Path(temporary) / "live.sqlite"
            restored = Path(temporary) / "restored"
            restored.mkdir()
            with closing(sqlite3.connect(live)) as connection:
                connection.execute("CREATE TABLE evidence (value BLOB)")
                connection.execute("INSERT INTO evidence VALUES ('committed')")
                connection.commit()
                # A tiny cache spills uncommitted pages into the database.
                connection.execute("PRAGMA cache_size=1")
                connection.execute("UPDATE evidence SET value = 'uncommitted'")
                for _ in range(50):
                    connection.execute("INSERT INTO evidence VALUES (zeroblob(9000))")
                for name in ("live.sqlite", "live.sqlite-journal"):
                    shutil.copy(Path(temporary) / name, restored / name)
            verify_restored_backup(restored)
            with closing(sqlite3.connect(restored / "live.sqlite")) as connection:
                self.assertEqual(
                    connection.execute("SELECT value FROM evidence").fetchall(),
                    [("committed",)],
                )
            self.assertFalse((restored / "live.sqlite-journal").exists())

    def test_verify_restored_backup_detects_clean_and_corrupt_databases(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            valid_db = root / "valid.sqlite"
            with sqlite3.connect(valid_db) as conn:
                conn.execute("CREATE TABLE t (id INT);")
                conn.execute("INSERT INTO t VALUES (42);")

            # Clean verification should pass
            verify_restored_backup(root)

            # Corrupt database header should fail
            corrupt_db = root / "corrupt.db"
            corrupt_db.write_bytes(b"NOT A SQLITE DATABASE FILE HEADER")
            with self.assertRaises(ValueError):
                verify_restored_backup(root)


class CouchDbBackupTests(unittest.TestCase):
    def test_copies_databases_and_drops_compaction_and_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            shard = source / "shards/00000000-7fffffff"
            shard.mkdir(parents=True)
            (source / "_dbs.couch").write_bytes(b"dbs")
            (shard / "main.1788762313.couch").write_bytes(b"notes")
            (shard / "main.1788762313.couch.compact.data").write_bytes(b"partial")
            (source / ".delete").mkdir()
            (source / ".delete/old.couch").write_bytes(b"gone")
            target = root / "stage"
            snapshot_couchdb(source, target)
            self.assertEqual(
                (
                    target / "shards/00000000-7fffffff/main.1788762313.couch"
                ).read_bytes(),
                b"notes",
            )
            self.assertTrue((target / "_dbs.couch").is_file())
            self.assertFalse(any(target.rglob("*.compact*")))
            self.assertFalse((target / ".delete").exists())

    def test_symlinks_and_missing_metadata_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "_dbs.couch"):
                snapshot_couchdb(root, root / "stage")
            (root / "_dbs.couch").write_bytes(b"dbs")
            (root / "escape").symlink_to("/etc")
            with self.assertRaisesRegex(ValueError, "symlinks"):
                snapshot_couchdb(root, root / "stage")

    def test_rejects_wrong_host_or_escaping_path(self) -> None:
        with self.assertRaisesRegex(ValueError, "nas-01"):
            run_backup("homelab-04", couchdb_data=Path("/tank/cluster/couch"))
        for path in ("/tank/cluster/../persist", "/persist/couch", "/tank/cluster"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                run_backup("nas-01", couchdb_data=Path(path))


class VaultwardenBackupTests(unittest.TestCase):
    def vault(self, root: Path) -> Path:
        source = root / "source"
        (source / "attachments/cipher").mkdir(parents=True)
        (source / "attachments/cipher/file").write_bytes(b"attachment")
        (source / "icon_cache").mkdir()
        (source / "icon_cache/example.com.png").write_bytes(b"icon")
        (source / "rsa_key.pem").write_bytes(b"key")
        with closing(sqlite3.connect(source / "db.sqlite3")) as connection:
            connection.execute("CREATE TABLE ciphers(data)")
            connection.execute("INSERT INTO ciphers VALUES ('committed')")
            connection.commit()
        return source

    def test_hot_journal_rolls_back_and_regenerable_data_is_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.vault(root)
            # Freeze a rollback-journal transaction mid-flight, as a ZFS
            # snapshot taken during a write would.
            snapshot = root / "snapshot"
            with closing(sqlite3.connect(source / "db.sqlite3")) as connection:
                connection.execute("PRAGMA journal_mode=DELETE")
                connection.execute("PRAGMA cache_size=1")
                connection.execute("BEGIN")
                connection.execute(
                    "INSERT INTO ciphers SELECT 'uncommitted' FROM "
                    "(WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 "
                    "FROM n WHERE i < 5000) SELECT i FROM n)"
                )
                shutil.copytree(source, snapshot)
                connection.rollback()
            self.assertTrue((snapshot / "db.sqlite3-journal").is_file())
            target = root / "stage"
            snapshot_vaultwarden_data(snapshot, target)
            with closing(sqlite3.connect(target / "db.sqlite3")) as connection:
                rows = connection.execute("SELECT data FROM ciphers").fetchall()
            self.assertEqual(rows, [("committed",)])
            self.assertFalse((target / "db.sqlite3-journal").exists())
            self.assertFalse((target / "db.sqlite3.snapshot").exists())
            self.assertEqual(
                (target / "attachments/cipher/file").read_bytes(), b"attachment"
            )
            self.assertTrue((target / "rsa_key.pem").is_file())
            self.assertFalse((target / "icon_cache").exists())

    def test_symlinks_and_missing_state_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.vault(root)
            (source / "rsa_key.pem").unlink()
            with self.assertRaisesRegex(ValueError, "rsa_key.pem"):
                snapshot_vaultwarden_data(source, root / "stage")
            (source / "rsa_key.pem").write_bytes(b"key")
            (source / "escape").symlink_to("/etc")
            with self.assertRaisesRegex(ValueError, "symlinks"):
                snapshot_vaultwarden_data(source, root / "stage")

    def test_rejects_wrong_host_or_escaping_path(self) -> None:
        with self.assertRaisesRegex(ValueError, "nas-01"):
            run_backup("homelab-04", vaultwarden_data=Path("/tank/cluster/vault"))
        for path in ("/tank/cluster/../persist", "/persist/vault", "/tank/cluster"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                run_backup("nas-01", vaultwarden_data=Path(path))

    def test_restored_vault_database_is_integrity_checked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "applications/vaultwarden/db.sqlite3"
            database.parent.mkdir(parents=True)
            database.write_bytes(b"NOT A SQLITE DATABASE FILE HEADER")
            with self.assertRaisesRegex(ValueError, "db.sqlite3"):
                verify_restored_backup(root)


class PlatformRestoreDrillTests(unittest.TestCase):
    """The weekly drill restores a sample per host and publishes evidence."""

    NOW = datetime.datetime(2026, 11, 8, 17, 0, tzinfo=datetime.UTC)

    def fake_restic(
        self, snapshots: dict[str, list[dict]], broken: set[str], couch: bool = False
    ):
        real = subprocess.run

        def run(command, **kwargs):
            if command[0] != "restic":
                return real(command, **kwargs)
            if "snapshots" in command:
                host = command[command.index("--host") + 1]
                return subprocess.CompletedProcess(
                    command, 0, stdout=json.dumps(snapshots.get(host, []))
                )
            target = Path(command[command.index("--target") + 1])
            host = target.name
            database = target / "persist/tofu-state/state.sqlite"
            database.parent.mkdir(parents=True)
            if host in broken:
                database.write_bytes(b"NOT A SQLITE DATABASE FILE HEADER")
            else:
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute("CREATE TABLE t(x)")
            if host == "nas-01":
                repository = target / "tank/forgejo/repositories/jeff7712/homelab.git"
                real(["git", "init", "-q", "--bare", str(repository)], check=True)
                if couch:
                    data = target / "persist/platform-backup/x/applications/couchdb"
                    data.mkdir(parents=True)
                    (data / "_dbs.couch").write_bytes(b"dbs")
            return subprocess.CompletedProcess(command, 0)

        return run

    def snapshot(self, time: str) -> list[dict]:
        return [{"id": "a" * 64, "short_id": "aaaaaaaa", "time": time}]

    def drill(self, snapshots, broken=(), state=None, couch=False, couchdb=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_file = root / "state/drill.json"
            if state is not None:
                state_file.parent.mkdir()
                state_file.write_text(json.dumps(state))
            metrics = root / "metrics/drill.prom"
            with patch(
                "scripts.ci.platform_backup.subprocess.run",
                side_effect=self.fake_restic(snapshots, set(broken), couch),
            ):
                # Never raises: a failed unit would fail nas-01 activation.
                failed = run_drill(
                    "nas-01",
                    root / "scratch",
                    state_file,
                    metrics,
                    self.NOW,
                    couchdb=couchdb,
                )
            error = failed or None
            self.assertEqual(list((root / "scratch").iterdir()), [], "scratch kept")
            self.assertEqual(metrics.stat().st_mode & 0o777, 0o644)
            return error, json.loads(state_file.read_text()), metrics.read_text()

    def test_frozen_hdd_copy_cannot_stand_in_for_mirror(self) -> None:
        recent = self.snapshot("2026-11-08T09:05:03Z")
        recent[0]["paths"] = ["/tank/forgejo-nvme/.zfs/snapshot/platform-backup-test"]
        error, state, _ = self.drill({"nas-01": recent, "homelab-04": recent})
        self.assertIn("platform-nas-01", str(error))
        self.assertIn("active homelab.git", state["platform-nas-01"]["result"])

    def test_fresh_restorable_snapshots_pass_on_both_hosts(self) -> None:
        recent = self.snapshot("2026-11-08T09:05:03.123456789-06:00")
        error, state, metrics = self.drill({"nas-01": recent, "homelab-04": recent})
        self.assertIsNone(error)
        stamp = int(self.NOW.timestamp())
        for host in ("nas-01", "homelab-04"):
            self.assertEqual(state[f"platform-{host}"]["passed"], stamp)
            self.assertIn(
                f'homelab_restore_drill_last_result{{dataset="platform-{host}"}} 1',
                metrics,
            )

    def test_stale_missing_or_corrupt_backups_fail_and_keep_the_last_pass(
        self,
    ) -> None:
        recent = self.snapshot("2026-11-08T09:05:03Z")
        stale = self.snapshot("2026-11-04T09:05:03Z")
        previous = {"platform-homelab-04": {"passed": 1, "result": "pass: old"}}
        for snapshots, broken, reason in (
            ({"nas-01": recent, "homelab-04": stale}, (), "days old"),
            ({"nas-01": recent}, (), "no snapshot"),
            ({"nas-01": recent, "homelab-04": recent}, ("homelab-04",), "Database"),
        ):
            with self.subTest(reason=reason):
                error, state, metrics = self.drill(snapshots, broken, previous)
                self.assertIn("platform-homelab-04", str(error))
                entry = state["platform-homelab-04"]
                self.assertEqual(entry["passed"], 1)
                self.assertIn(reason, entry["result"])
                self.assertIn(
                    'homelab_restore_drill_last_result{dataset="platform-homelab-04"} 0',
                    metrics,
                )
                self.assertIn(
                    'last_success_timestamp_seconds{dataset="platform-homelab-04"} 1',
                    metrics,
                )

    def test_fsck_trusts_a_repository_restored_under_another_owner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory) / "repositories/jeff7712/homelab.git"
            repository.mkdir(parents=True)
            with patch(
                "scripts.ci.platform_backup.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, "", ""),
            ) as run:
                verify_restored_backup(Path(directory))
            command = run.call_args.args[0]
            self.assertEqual(command[1:3], ["-c", f"safe.directory={repository}"])
            self.assertEqual(command[3:5], ["-c", "core.commitGraph=false"])
            self.assertEqual(command[-2:], ["fsck", "--full"])

    def test_fsck_ignores_a_stale_commit_graph_but_not_missing_objects(
        self,
    ) -> None:
        # A prune leaves the commit-graph listing removed commits; fsck --full
        # reads it and fails although every reachable object is present.
        def git(repository: Path, *command: str) -> str:
            return subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *command],
                cwd=repository,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory) / "work"
            work.mkdir()
            git(work, "init", "-q", "-b", "main")
            (work / "a").write_text("a\\n")
            git(work, "add", "a")
            git(work, "commit", "-q", "-m", "kept")
            git(work, "checkout", "-q", "-b", "superseded")
            (work / "b").write_text("b\\n")
            git(work, "add", "b")
            git(work, "commit", "-q", "-m", "pruned later")
            pruned = git(work, "rev-parse", "HEAD")
            git(work, "checkout", "-q", "main")
            git(work, "commit-graph", "write", "--reachable", "--split")
            git(work, "branch", "-q", "-D", "superseded")
            (work / ".git/objects" / pruned[:2] / pruned[2:]).unlink()
            restore = Path(directory) / "restore"
            (restore / "repositories").mkdir(parents=True)
            repository = restore / "repositories/homelab.git"
            (work / ".git").rename(repository)
            # Forgejo's bare repositories keep no reflog of the pruned head.
            shutil.rmtree(repository / "logs")
            verify_restored_backup(restore)

            kept = git(repository, "rev-parse", "main:a")
            (repository / "objects" / kept[:2] / kept[2:]).unlink()
            with self.assertRaisesRegex(ValueError, "git fsck failed"):
                verify_restored_backup(restore)

    def test_failure_reason_is_published_as_a_safe_label(self) -> None:
        recent = self.snapshot("2026-11-08T09:05:03Z")
        error, _, metrics = self.drill(
            {"nas-01": recent, "homelab-04": recent}, ("homelab-04",)
        )
        self.assertIsNotNone(error)
        line = next(
            line
            for line in metrics.splitlines()
            if line.startswith(
                'homelab_restore_drill_result_info{dataset="platform-homelab-04"'
            )
        )
        self.assertIn('result="fail: Database error', line)
        self.assertEqual(line.count('"'), 4, line)

    def couch_drill(self, couch, state=None, broken=(), verdict="pass: 1 databases"):
        recent = self.snapshot("2026-11-08T09:05:03Z")
        with patch(
            "scripts.ci.platform_backup.verify_couchdb", return_value=verdict
        ) as verify:
            result = self.drill(
                {"nas-01": recent, "homelab-04": recent},
                broken,
                state,
                couch=couch,
                couchdb=Path("/run/couchdb"),
            )
        return (*result, verify)

    def test_couchdb_copy_is_opened_and_published_as_its_own_dataset(self) -> None:
        error, state, metrics, verify = self.couch_drill(couch=True)
        self.assertIsNone(error)
        self.assertEqual(state["couchdb-obsidian"]["passed"], int(self.NOW.timestamp()))
        self.assertIn(
            'homelab_restore_drill_last_result{dataset="couchdb-obsidian"} 1', metrics
        )
        data, binary, _ = verify.call_args.args
        self.assertEqual(data.name, "couchdb")
        self.assertEqual(binary, Path("/run/couchdb"))

    def test_couchdb_not_yet_backed_up_is_pending_and_unpublished(self) -> None:
        error, state, metrics, verify = self.couch_drill(couch=False)
        verify.assert_not_called()
        self.assertIn("couchdb-obsidian", str(error))
        self.assertTrue(state["couchdb-obsidian"]["result"].startswith("pending"))
        self.assertNotIn('dataset="couchdb-obsidian"', metrics)
        self.assertIn(
            'homelab_restore_drill_last_result{dataset="platform-nas-01"} 1', metrics
        )

    def test_couchdb_missing_after_a_pass_is_a_failure(self) -> None:
        previous = {"couchdb-obsidian": {"passed": 1, "result": "pass: old"}}
        error, state, metrics, _ = self.couch_drill(couch=False, state=previous)
        self.assertIn("couchdb-obsidian", str(error))
        self.assertIn("not restored", state["couchdb-obsidian"]["result"])
        self.assertIn(
            'homelab_restore_drill_last_result{dataset="couchdb-obsidian"} 0', metrics
        )
        self.assertIn(
            'last_success_timestamp_seconds{dataset="couchdb-obsidian"} 1', metrics
        )

    def test_couchdb_that_will_not_open_fails(self) -> None:
        recent = self.snapshot("2026-11-08T09:05:03Z")
        with patch(
            "scripts.ci.platform_backup.verify_couchdb",
            side_effect=ValueError("CouchDB database main has no documents"),
        ):
            error, state, _ = self.drill(
                {"nas-01": recent, "homelab-04": recent},
                couch=True,
                couchdb=Path("/run/couchdb"),
            )
        self.assertIn("couchdb-obsidian", str(error))
        self.assertIn("no documents", state["couchdb-obsidian"]["result"])

    def test_platform_restore_failure_fails_couchdb_too(self) -> None:
        error, state, _, verify = self.couch_drill(couch=True, broken=("nas-01",))
        verify.assert_not_called()
        self.assertIn("couchdb-obsidian", str(error))
        self.assertTrue(state["couchdb-obsidian"]["result"].startswith("fail"))

    def test_recent_passes_skip_the_drill_but_keep_publishing(self) -> None:
        from scripts.ci.platform_backup import DRILL_CODE

        passed = int(self.NOW.timestamp()) - 86400
        state = {
            dataset: {"passed": passed, "result": "pass: earlier", "code": DRILL_CODE}
            for dataset in ("platform-nas-01", "platform-homelab-04")
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_file = root / "drill.json"
            state_file.write_text(json.dumps(state))
            metrics = root / "drill.prom"
            with patch("scripts.ci.platform_backup.subprocess.run") as run:
                self.assertEqual(
                    run_drill(
                        "nas-01", root / "scratch", state_file, metrics, self.NOW
                    ),
                    [],
                )
            run.assert_not_called()
            self.assertIn(
                'homelab_restore_drill_last_result{dataset="platform-nas-01"} 1',
                metrics.read_text(),
            )

    def test_a_failure_pending_or_week_old_pass_makes_the_drill_due(self) -> None:
        from scripts.ci.platform_backup import drill_due

        fresh = int(self.NOW.timestamp()) - 3600
        week_old = int(self.NOW.timestamp()) - 7 * 86400
        from scripts.ci.platform_backup import DRILL_CODE

        passing = {
            "platform-nas-01": {
                "passed": fresh,
                "result": "pass: x",
                "code": DRILL_CODE,
            },
            "platform-homelab-04": {
                "passed": fresh,
                "result": "pass: x",
                "code": DRILL_CODE,
            },
        }
        self.assertFalse(drill_due(passing, self.NOW, couchdb=False))
        self.assertTrue(drill_due(passing, self.NOW, couchdb=True))
        for result, stamp, code in (
            ("fail: x", fresh, DRILL_CODE),
            ("pending: x", 0, DRILL_CODE),
            ("pass: x", week_old, DRILL_CODE),
            ("pass: x", fresh, "older-drill-code"),
        ):
            with self.subTest(result=result, code=code):
                state = dict(passing)
                state["platform-homelab-04"] = {
                    "passed": stamp,
                    "result": result,
                    "code": code,
                }
                self.assertTrue(drill_due(state, self.NOW, couchdb=False))

    def test_only_nas_01_runs_drills(self) -> None:
        with self.assertRaises(ValueError):
            run_drill("homelab-04")
