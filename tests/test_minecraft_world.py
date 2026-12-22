import tempfile
import unittest
from pathlib import Path

from gitops.minecraft.world import renew, restore


class World(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.backup = Path(tmp.name, "data"), Path(tmp.name, "backup")
        for volume in (self.data, self.backup):
            (volume / "world").mkdir(parents=True)
            (volume / "world/level.dat").write_text("old")
            (volume / "whitelist.json").write_text("friends")
        (self.data / ".pregen-done").touch()

    def test_new_world_keeps_the_old_one_and_the_allowlist(self) -> None:
        renew(self.data, self.backup, "2")
        restore(self.backup, self.data)
        for volume in (self.data, self.backup):
            self.assertFalse((volume / "world").exists())
            old = volume / "world-before-2/level.dat"
            self.assertEqual(old.read_text(), "old")
            self.assertEqual((volume / "whitelist.json").read_text(), "friends")
        self.assertFalse((self.data / ".pregen-done").exists())

    def test_restarts_do_not_renew_again(self) -> None:
        renew(self.data, self.backup, "2")
        (self.data / "world").mkdir()
        renew(self.data, self.backup, "2")
        self.assertTrue((self.data / "world").exists())

    def test_losing_either_volume_keeps_the_current_world(self) -> None:
        for volume in (self.data, self.backup):
            (volume / ".world-id").write_text("2")
        (self.data / ".world-id").unlink()
        (self.data / "world/level.dat").unlink()
        (self.data / "world").rmdir()
        renew(self.data, self.backup, "2")
        restore(self.backup, self.data)
        self.assertEqual((self.data / "world/level.dat").read_text(), "old")
        (self.backup / ".world-id").unlink()
        renew(self.data, self.backup, "2")
        self.assertTrue((self.data / "world").exists())
