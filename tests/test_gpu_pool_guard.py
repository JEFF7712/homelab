import tempfile
import unittest
from pathlib import Path

from scripts.gpu_node import gpu_pool_guard as guard


class GpuPoolGuardTests(unittest.TestCase):
    def test_detects_steam_games_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "10").mkdir()
            (proc / "10/cmdline").write_bytes(b"steam\0-silent\0")
            self.assertFalse(guard.game_running(proc))
            (proc / "11").mkdir()
            (proc / "11/cmdline").write_bytes(
                b"/ubuntu12_32/reaper\0SteamLaunch\0AppId=620\0--\0game\0"
            )
            self.assertTrue(guard.game_running(proc))

    def test_manual_pause_outlasts_games(self) -> None:
        self.assertTrue(guard.pause_reason(True, False, float("inf")))
        self.assertTrue(guard.pause_reason(False, True, 0))
        self.assertTrue(guard.pause_reason(False, False, 10))
        self.assertFalse(guard.pause_reason(False, False, float("inf")))

    def test_stops_jobs_but_not_the_network_or_device_plugin(self) -> None:
        def container(name: str, namespace: str) -> dict:
            return {"id": name, "labels": {"io.kubernetes.pod.namespace": namespace}}

        listing = {
            "containers": [
                container("cilium", "kube-system"),
                container("train", "gpu-sam"),
                container("render", "inference"),
            ]
        }
        self.assertEqual(guard.job_containers(listing), ["train", "render"])


if __name__ == "__main__":
    unittest.main()
