from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flake.modules import media_rebalance as balance


class MediaRebalanceTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.source = root / "source"
        self.source.write_bytes(b"original")
        self.source.chmod(0o644)
        self.target = root / "other" / "movie"
        # Nix build sandboxes may not implement extended attributes.
        self.attributes = self.enterContext(
            patch.object(os, "listxattr", return_value=[])
        )
        usage = patch.object(balance.shutil, "disk_usage")
        usage.start().return_value.free = 2**40
        self.addCleanup(usage.stop)

    def move(self) -> None:
        balance.relocate(self.source, self.target, self.source)

    def test_copy_verified_before_retirement(self) -> None:
        before = self.source.stat()
        self.move()
        self.assertFalse(self.source.exists())
        self.assertEqual(self.target.read_bytes(), b"original")
        self.assertEqual(self.target.stat().st_mtime_ns, before.st_mtime_ns)

    def test_extended_metadata_blocks_move(self) -> None:
        self.attributes.return_value = ["user.metadata"]
        with self.assertRaises(RuntimeError):
            self.move()
        self.assertTrue(self.source.exists())
        self.assertFalse(self.target.exists())

    def test_hardlinks_are_never_split(self) -> None:
        os.link(self.source, self.source.with_name("download"))
        with self.assertRaises(RuntimeError):
            self.move()
        self.assertFalse(self.target.exists())
        self.assertEqual(self.source.stat().st_nlink, 2)

    def test_collision_preserves_both(self) -> None:
        self.target.parent.mkdir()
        self.target.write_bytes(b"conflict")
        with self.assertRaises(RuntimeError):
            self.move()
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(self.target.read_bytes(), b"conflict")

    def test_bad_copy_preserves_source(self) -> None:
        with patch.object(balance, "digest", return_value=b"wrong"):
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                self.move()
        self.assertTrue(self.source.exists())
        self.assertFalse(self.target.exists())

    def test_resume_after_publish(self) -> None:
        self.target.parent.mkdir()
        balance.shutil.copy2(self.source, self.target)
        self.move()
        self.assertEqual(self.target.read_bytes(), b"original")
        self.assertFalse(self.source.exists())
