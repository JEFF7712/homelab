import fnmatch
import unittest

from scripts.ci.platform_backup import DRILL_INCLUDES


def selected(path: str) -> bool:
    # restic matches a relative pattern against any run of components.
    parts = path.strip("/").split("/")
    for pattern in DRILL_INCLUDES:
        want = pattern.strip("/").split("/")
        for start in range(len(parts) - len(want) + 1):
            window = parts[start : start + len(want)]
            if all(fnmatch.fnmatchcase(p, w) for p, w in zip(window, want)):
                return True
    return False


class DrillIncludeTests(unittest.TestCase):
    def test_drill_restores_only_the_served_repository(self) -> None:
        snap = "tank/forgejo-nvme/.zfs/snapshot/platform-backup-x/seed"
        self.assertTrue(selected(f"{snap}/repositories/jeff7712/homelab.git"))
        self.assertTrue(selected("tank/forgejo/repositories/jeff7712/homelab.git"))
        self.assertFalse(selected(f"{snap}/displaced.AbCd1234/jeff7712/homelab.git"))
        self.assertFalse(
            selected("tank/forgejo/repositories.pre-nvme/jeff7712/homelab.git")
        )


if __name__ == "__main__":
    unittest.main()
