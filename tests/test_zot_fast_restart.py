from __future__ import annotations

import pathlib
import shutil
import tempfile
import unittest

from scripts.registry.gc_fixture import (
    DisposableRegistry,
    build_config,
    build_image,
    free_port,
    write_htpasswd,
)


class ZotFastRestartTests(unittest.TestCase):
    def setUp(self) -> None:
        if shutil.which("zot") is None:
            raise unittest.SkipTest("zot is required on PATH")
        self.workspace = pathlib.Path(tempfile.mkdtemp(prefix="fast-restart-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.workspace, ignore_errors=True)

    def fixture(
        self, *, fast_restart: bool
    ) -> tuple[pathlib.Path, pathlib.Path, int, dict]:
        layouts = self.workspace / "layouts"
        layouts.mkdir()
        build_image(layouts / "img1", b"payload1")

        port = free_port()
        reg_dir = self.workspace / "registry"
        reg_dir.mkdir()
        htpasswd = reg_dir / "htpasswd"
        write_htpasswd(htpasswd, "fixture", "fixturepass")

        cfg = build_config(reg_dir / "storage", htpasswd, port, "fixture")
        cfg["log"]["level"] = "info"
        cfg["storage"]["fastRestart"] = fast_restart
        return layouts, reg_dir, port, cfg

    def test_fast_restart_skips_full_storage_parse_on_subsequent_runs(self) -> None:
        layouts, reg_dir, port, cfg = self.fixture(fast_restart=True)

        # First run: initializes meta.db and writes fast-restart stamp
        with DisposableRegistry("zot", reg_dir, port, cfg) as reg:
            reg.push(layouts / "img1", "test/app", "v1")
            self.assertTrue(reg.manifest_exists("test/app", "v1"))

        first_log = (reg_dir / "zot.log").read_text(errors="replace")
        self.assertIn("parsing storage and initializing", first_log)

        # Second run: stamp matches, skipping full parse
        with DisposableRegistry("zot", reg_dir, port, cfg) as reg:
            self.assertTrue(reg.manifest_exists("test/app", "v1"))

        second_log = (reg_dir / "zot.log").read_text(errors="replace")
        self.assertIn(
            "metaDB fast-restart stamp matches, skipping full storage parse",
            second_log,
        )

    def test_disabled_fast_restart_always_reparses_storage(self) -> None:
        layouts, reg_dir, port, cfg = self.fixture(fast_restart=False)

        with DisposableRegistry("zot", reg_dir, port, cfg) as reg:
            reg.push(layouts / "img1", "test/app", "v1")

        (reg_dir / "zot.log").unlink()

        with DisposableRegistry("zot", reg_dir, port, cfg) as reg:
            self.assertTrue(reg.manifest_exists("test/app", "v1"))

        second_log = (reg_dir / "zot.log").read_text(errors="replace")
        self.assertIn("parsing storage and initializing", second_log)
        self.assertNotIn(
            "metaDB fast-restart stamp matches, skipping full storage parse",
            second_log,
        )


if __name__ == "__main__":
    unittest.main()
