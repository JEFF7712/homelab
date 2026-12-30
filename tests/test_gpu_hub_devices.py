"""Hardware constraints and measured attempt provenance across both backends."""

from __future__ import annotations

import contextlib
import io
import json
from unittest import mock

from tests import test_gpu_hub as support
from tests.test_gpu_hub import IMAGE, FakeKubernetes, cli, cluster

DIGEST = "sha256:" + "1" * 64
CONFIG_DIGEST = "sha256:" + "2" * 64


class Devices(support.HubCase):
    def test_filters_need_known_versions_and_compare_numerically(self) -> None:
        machine = self.lend(self.sam, "desktop")
        requirements = {
            "min_compute": "8.9",
            "min_driver": "550.9",
            "gpu_name": "rtx 4070",
        }
        plan = self.alex.call("POST", "plan", requirements)
        self.assertFalse(plan["machines"][0]["eligible"])
        job = self.submit(self.alex, **requirements)
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, job), "queued")
        self.assertIn(
            "compute capability", self.alex.call("GET", f"jobs/{job}/log")["reason"]
        )
        readings = {"compute_capability": "8.9", "driver": "550.10.01"}
        self.poll(machine, telemetry=readings)
        self.assertTrue(
            self.alex.call("POST", "plan", requirements)["machines"][0]["eligible"]
        )
        for bad in (
            {"min_compute": "8.10"},
            {"min_driver": "550.10.2"},
            {"gpu_name": "T600"},
        ):
            self.assertFalse(
                self.alex.call("POST", "plan", bad)["machines"][0]["eligible"]
            )
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, job), "starting")
        machine.call(
            "POST",
            f"machine/jobs/{job}/running",
            {"image_id": CONFIG_DIGEST, "image_digest": DIGEST},
            query={"attempt": 1},
        )
        self.poll(machine, [{"id": job, "attempt": 1}], telemetry={"driver": "551.0"})
        self.hub.finish(job, 1, 1)
        (record,) = self.alex.call("GET", f"jobs/{job}/attempts")
        self.assertEqual(record["driver"], readings["driver"])
        self.assertEqual(record["compute_capability"], readings["compute_capability"])
        self.assertEqual(record["image_id"], CONFIG_DIGEST)
        self.assertEqual(record["image_digest"], DIGEST)
        self.assertEqual(record["helper_version"], cli.VERSION)
        self.assertEqual(record["backend"], "helper")

    def test_cli_and_cluster_pin_one_compatible_device(self) -> None:
        self.hub.set_cluster_machines(
            [
                {
                    "name": "older",
                    "owner": "sam",
                    "gpu": "T600",
                    "gpu_gib": 4,
                    "compute_capability": "7.5",
                    "driver": "550.52",
                },
                {
                    "name": "newer",
                    "owner": "sam",
                    "gpu": "RTX 4070",
                    "gpu_gib": 12,
                    "compute_capability": "8.9",
                    "driver": "620.85.02",
                },
            ]
        )
        api = FakeKubernetes()
        controller = cluster.Cluster(self.hub, api)
        controller.report_nodes()
        args = ["--gpu-name", "4070", "--min-compute", "8.6", "--min-driver", "605"]
        with (
            mock.patch.object(cli, "saved_api", return_value=self.alex),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with contextlib.redirect_stdout(io.StringIO()) as preview:
                self.assertEqual(cli.main(["plan", "--json", *args]), 0)
            fits = [
                m for m in json.loads(preview.getvalue())["machines"] if m["eligible"]
            ]
            self.assertEqual([m["name"] for m in fits], ["newer"])
            with contextlib.redirect_stdout(io.StringIO()) as submitted:
                self.assertEqual(cli.main(["run", "--detach", *args, IMAGE]), 0)
            job = submitted.getvalue().strip()
        self.hub.schedule()
        controller.reconcile()
        (pod,) = api.pods.values()
        self.assertEqual(pod["spec"]["nodeSelector"]["kubernetes.io/hostname"], "newer")
        self.assertEqual(cluster.pod_gpus(pod), 1)
        pod["status"] = {
            "phase": "Failed",
            "containerStatuses": [
                {
                    "name": "job",
                    "imageID": "docker-pullable://docker.io/library/python@" + DIGEST,
                    "state": {"terminated": {"exitCode": 1, "reason": "Error"}},
                }
            ],
        }
        controller.reconcile()
        (record,) = self.alex.call("GET", f"jobs/{job}/attempts")
        self.assertEqual(record["image_digest"], DIGEST)
        self.assertEqual((record["gpu"], record["backend"]), ("RTX 4070", "cluster"))
        replay = self.alex.call("POST", f"jobs/{job}/rerun")["id"]
        self.assertEqual(self.alex.call("GET", f"jobs/{replay}")["min_compute"], "8.6")

    def test_bad_constraints_are_rejected_in_plan_and_submit(self) -> None:
        for fields in (
            {"min_compute": 8.9},
            {"min_compute": "8"},
            {"min_driver": "unknown"},
            {"gpu_name": "   "},
            {"min_driver": "1..5"},
        ):
            for endpoint in ("plan", "jobs"):
                self.refused(
                    400, self.alex, "POST", endpoint, {"image": IMAGE, **fields}
                )

    def test_docker_uses_container_id_and_matching_repository(self) -> None:
        refs = ["unrelated@" + CONFIG_DIGEST, "library/python@" + DIGEST]
        with mock.patch.object(
            cli, "docker", side_effect=[CONFIG_DIGEST, json.dumps(refs)]
        ) as docker:
            self.assertEqual(
                cli.image_report("container", IMAGE),
                {"image_id": CONFIG_DIGEST, "image_digest": DIGEST},
            )
        self.assertIn(CONFIG_DIGEST, docker.call_args.args)
        with mock.patch.object(cli, "docker", side_effect=[CONFIG_DIGEST, "null"]):
            self.assertEqual(
                cli.image_report("container", IMAGE), {"image_id": CONFIG_DIGEST}
            )
        with mock.patch.object(cli, "docker", side_effect=cli.Failure("unavailable")):
            self.assertEqual(cli.image_report("container", IMAGE), {})
