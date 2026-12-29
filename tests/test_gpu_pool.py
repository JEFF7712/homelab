import argparse
import unittest
from pathlib import Path
from unittest import mock

import yaml

from scripts import gpu_pool, gpu_run

ROOT = Path(__file__).resolve().parents[1]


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


class GuestNodeTests(unittest.TestCase):
    def tolerations(self, image: str, claims: list[tuple[str, str]]) -> list:
        args = argparse.Namespace(
            image=image,
            pvc=claims,
            env=[],
            memory="1Gi",
            cpu="1",
            command=[],
            max_hours=1,
            gpu_memory=0,
            priority="normal",
            name="gpu-run-test",
        )
        return gpu_run.job(args)["spec"]["template"]["spec"]["tolerations"]

    def test_app_data_never_goes_to_sams_pc(self) -> None:
        self.assertTrue(self.tolerations("python", [("pool", "/work")]))
        self.assertFalse(self.tolerations("python", [("models", "/models")]))
        self.assertFalse(self.tolerations("registry.rupan.dev/apps/x", []))


class PriorityTests(unittest.TestCase):
    def test_gpu_work_never_outranks_services(self) -> None:
        """The scheduler also evicts lower pods to free memory."""
        path = ROOT / "gitops/platform/gpu-priorities.yaml"
        values = {
            doc["metadata"]["name"].removeprefix("gpu-"): doc["value"]
            for doc in yaml.safe_load_all(path.read_text())
        }
        self.assertEqual(set(values), set(gpu_run.PRIORITIES))
        self.assertLess(values["low"], values["normal"])
        self.assertLess(values["normal"], values["high"])
        self.assertLess(values["high"], 0)


if __name__ == "__main__":
    unittest.main()
