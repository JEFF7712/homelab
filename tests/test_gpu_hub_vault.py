import hashlib
import os
import secrets
import shutil
import subprocess
import unittest
from unittest import mock

from tests import test_gpu_hub as support

# isort: split
import vault


class VaultTests(support.HubCase):
    def test_paths_and_corruption(self) -> None:
        path = self.root / "objects" / "file"
        path.parent.mkdir()
        path.write_bytes(b"expected")
        with self.assertRaises(ValueError):
            vault.check_file(self.root, "objects/../hub.db", 1, "")
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        path.write_bytes(b"unexpected"[:8])
        with self.assertRaises(RuntimeError):
            vault.check_file(self.root, "objects/file", 8, sha)

    @unittest.skipUnless(shutil.which("restic"), "requires local restic")
    def test_encrypted_restore(self) -> None:
        self.write(self.alex, "input/sample", b"example")
        scratch = self.root / "tmp"
        scratch.mkdir()
        with mock.patch.dict(
            os.environ,
            RESTIC_BIN="restic",
            RESTIC_PASSWORD=secrets.token_hex(32),
            RESTIC_CACHE_DIR=str(scratch / "cache"),
            RESTIC_REPOSITORY=str(self.root / "repo"),
        ):
            vault.publish(self.root / "data", scratch)
            os.environ["RESTIC_PASSWORD"] = "incorrect"
            with self.assertRaises(subprocess.CalledProcessError):
                vault.drill(scratch, self.root / "data")
