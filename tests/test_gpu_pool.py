import argparse
import unittest
from unittest import mock

from scripts import gpu_pool


class RemotePathTests(unittest.TestCase):
    def test_paths_stay_inside_work(self) -> None:
        self.assertEqual(gpu_pool.remote_path("project/out"), "/work/project/out")
        for value in ("/etc", "..", "a/../../etc"):
            with self.subTest(value), self.assertRaises(argparse.ArgumentTypeError):
                gpu_pool.remote_path(value)

    def test_rm_refuses_the_whole_volume(self) -> None:
        for value in (".", "", "/work"):
            with (
                self.subTest(value),
                mock.patch("subprocess.run") as run,
                mock.patch("sys.stderr"),
                self.assertRaises(SystemExit),
            ):
                gpu_pool.main(["rm", value])
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
