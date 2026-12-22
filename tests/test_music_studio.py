"""Offline contract for the Roommates-only simulator."""

import base64
import gzip
import importlib.util
import json
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

from scripts.verifier.websites import MAX_FILE_BYTES
from scripts.websites.studio import (
    ROOT,
    SITE,
    asset_maps,
    manifests,
    package,
    programs,
    room_outputs,
)


def programs_maps() -> list[dict]:
    """The generated programs ConfigMaps in order: programs.yaml, programs-2..."""
    generated = manifests()
    names = sorted(
        (n for n in generated if re.fullmatch(r"programs(-\d+)?\.yaml", n)),
        key=lambda n: int(re.sub(r"\D", "", n) or 1),
    )
    return [yaml.safe_load(generated[n]) for n in names]


class MusicStudioTests(unittest.TestCase):
    def test_pure_modules_match_home_assistant(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "director.zip"
            package(output)
            self.assertEqual(
                output.read_bytes(),
                (SITE / "director.zip").read_bytes(),
                "Regenerate with python -m scripts.websites.studio",
            )

    def test_assets_match_source(self) -> None:
        for name, contents in manifests().items():
            self.assertLessEqual(len(contents.encode()), MAX_FILE_BYTES, name)
            self.assertTrue((SITE / name).read_text() == contents, name)

    def test_frame_controls_are_bounded(self) -> None:
        spec = importlib.util.spec_from_file_location("studio", SITE / "server.py")
        assert spec and spec.loader
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        controls = {
            "genre": "House",
            "bpm": 120,
            "mood": 50,
            "energy": 70,
            "power": 70,
            "flash": True,
            "key": "demo",
            "section": "",
            "color": "",
            "art": "",
            "effects": {
                "windows": "auto",
                "counter": "power",
                "dining": "track",
                "bars": "auto",
            },
            "bars": ["group"] * 4,
        }
        self.assertTrue(server.valid_controls(controls))
        for field, value in [
            ("genre", "unknown"),
            ("section", "unknown"),
            ("bpm", 0),
            ("power", 101),
            ("art", "00"),
            ("effects", {}),
            ("bars", ["group"] * 5),
            ("bars", ["invalid"] * 8),
            ("color", "bad"),
            ("effects", controls["effects"] | {"dining": "not_an_effect"}),
        ]:
            with self.subTest(field=field):
                self.assertFalse(server.valid_controls(controls | {field: value}))

    def test_isolated_engine_image_and_mounts(self) -> None:
        source = list(
            yaml.safe_load_all((ROOT / "gitops/music-assistant/ledfx.yaml").read_text())
        )
        live = next(doc for doc in source if doc["kind"] == "Deployment")
        studio = yaml.safe_load((SITE / "deployment.yaml").read_text())
        pod = studio["spec"]["template"]["spec"]
        self.assertEqual(
            pod["containers"][0]["image"],
            live["spec"]["template"]["spec"]["containers"][0]["image"],
        )
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertFalse(pod.get("hostNetwork"))
        self.assertFalse(any("hostPath" in volume for volume in pod["volumes"]))
        self.assertEqual(
            [
                volume["secret"]["secretName"]
                for volume in pod["volumes"]
                if "secret" in volume
            ],
            ["studio-model"],
        )

    def test_room_player_targets_only_reserved_strip_controllers(self) -> None:
        reservations = json.loads((ROOT / "tofu/opnsense/main.tf.json").read_text())[
            "locals"
        ]["dhcpv4_reservations"]
        layout = room_outputs()
        self.assertEqual(
            [c["output"] for c in layout["controllers"]],
            ["windows", "bars", "dining", "counter"],
        )
        controllers = json.loads((ROOT / "config/wled/controllers.json").read_text())[
            "controllers"
        ]
        wled = {
            c["device"]: c["settings"]["hw.led.total"] for c in controllers.values()
        }
        for controller in layout["controllers"]:
            with self.subTest(controller=controller["output"]):
                self.assertEqual(
                    controller["address"],
                    reservations[controller["device"]]["ip_address"],
                )
                self.assertEqual(controller["pixels"], wled[controller["device"]])
        docs = list(yaml.safe_load_all((SITE / "room-show.yaml").read_text()))
        deployment, service, policy = docs
        pod = deployment["spec"]["template"]["spec"]
        container = pod["containers"][0]
        self.assertTrue(
            container["image"].startswith(
                "registry.rupan.dev/upstream/docker.io/library/node@sha256:"
            )
        )
        self.assertFalse(pod.get("hostNetwork", False))
        # Plain ConfigMap volumes: the merge policy vets no projected sources.
        self.assertEqual(
            pod["volumes"][0], {"name": "app", "configMap": {"name": "studio-room"}}
        )
        self.assertEqual(
            [v["configMap"]["name"] for v in pod["volumes"][1:]],
            [doc["metadata"]["name"] for doc in programs_maps()],
        )
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])
        egress = policy["spec"]["egress"]
        self.assertEqual(
            egress[1]["toCIDR"],
            [f"{c['address']}/32" for c in layout["controllers"]],
        )
        self.assertEqual(
            {p["port"] for p in egress[1]["toPorts"][0]["ports"]}, {"80", "4048"}
        )
        self.assertEqual(service["spec"]["ports"][0]["port"], 8081)

    def room_pack(self) -> tuple[zipfile.ZipFile, dict]:
        pack = zipfile.ZipFile(SITE / "assets/room.zip")
        mesh = gzip.decompress(pack.read("room.mesh"))
        size = struct.unpack_from("<I", mesh)[0]
        return pack, json.loads(mesh[4 : 4 + size])

    def test_room_pack_is_split_over_config_maps(self) -> None:
        joined = b""
        for k in range(1, len(asset_maps()) + 1):
            doc = yaml.safe_load((SITE / f"assets-{k}.yaml").read_text())
            self.assertEqual(doc["metadata"]["name"], f"studio-assets-{k}")
            joined += base64.b64decode(doc["binaryData"]["room.part"])
        self.assertEqual(joined, (SITE / "assets/room.zip").read_bytes())
        # The server joins the mounted parts in numeric order.
        spec = importlib.util.spec_from_file_location("studio", SITE / "server.py")
        assert spec and spec.loader
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        with tempfile.TemporaryDirectory() as directory:
            for k in range(1, 13):
                part = Path(directory) / str(k)
                part.mkdir()
                (part / "room.part").write_bytes(bytes([k]))
            self.assertEqual(server.room_pack(Path(directory)), bytes(range(1, 13)))

    def test_room_pack_has_light_for_every_source(self) -> None:
        pack, model = self.room_pack()
        names = set(pack.namelist())
        light = json.loads(pack.read("light.json"))
        self.assertEqual(
            light["strips"],
            ["left", "right", "dining", "counter", *(f"bar{i}" for i in range(8))],
        )
        for target in ("furniture", "shell"):
            for layer in light["layers"]:
                self.assertIn(f"{target}-{layer}.webp", names)
                self.assertGreater(light["scales"][f"{target}-{layer}"], 0)
            for strip in light["strips"]:
                self.assertIn(f"{target}-{strip}-seen.webp", names)
        for name, finish in model["finishes"].items():
            if "map" in finish:
                self.assertTrue(
                    {f"{finish['map']}.webp", f"{finish['map']}-d.webp"} & names, name
                )
        # The scan stays in its Secret. Only furnishings are published.
        used = {group["finish"] for group in model["groups"]}
        self.assertFalse(used & {"floor", "ceiling", "tile"})
        self.assertNotIn("room.json", names)
        self.assertTrue({"teal", "grey", "rug", "bronze", "oak"} <= used)

    def test_preview(self) -> None:
        spec = importlib.util.spec_from_file_location("studio", SITE / "server.py")
        assert spec and spec.loader
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        sheet = server.preview("House", 120, 75, 45)
        self.assertEqual(sheet["family"], "drive")
        self.assertEqual(sheet["duration"], 32)
        cues = {cue["name"]: cue for cue in sheet["cues"]}
        self.assertEqual(cues["drop"]["time"], 12)
        self.assertGreater(cues["drop"]["brightness"], cues["build"]["brightness"])
        self.assertNotEqual(cues["bridge"]["colors"], cues["verse"]["colors"])
        self.assertEqual(server.preview("Ambient", 60, 10, 10)["family"], "calm")
        for args in [
            ("House", 0, 50, 50),
            ("unknown", 120, 50, 50),
            ("House", 120, 101, 0),
        ]:
            with self.assertRaises(ValueError):
                server.preview(*args)

    def test_published_shows_split_across_programs_maps(self) -> None:
        maps = programs_maps()
        merged: dict = {}
        for doc in maps:
            data = base64.b64decode(doc["binaryData"]["programs.json.gz"])
            part = json.loads(gzip.decompress(data))
            self.assertFalse(set(part) & set(merged), "a show sits in two maps")
            merged.update(part)
            # Copies of a recording travel with the show they point at.
            for entry in part.values():
                if "alias" in entry:
                    self.assertIn(entry["alias"], part)
        self.assertEqual(set(merged), set(programs()))
        kustomization = (SITE / "kustomization.yaml").read_text()
        for k in range(len(maps)):
            name = "programs.yaml" if k == 0 else f"programs-{k + 1}.yaml"
            self.assertIn(f"  - {name}\n", kustomization)

    def test_effect_language(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        result = subprocess.run(
            [
                node,
                "--test",
                "check_fx.mjs",
                "check_golden.mjs",
                "check_production.mjs",
                "check_pack.mjs",
            ],
            cwd=SITE,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        self.assertEqual(
            result.returncode, 0, result.stdout[-6000:] + result.stderr[-2000:]
        )

    def test_served_assets_are_packaged(self) -> None:
        spec = importlib.util.spec_from_file_location("studio", SITE / "server.py")
        assert spec and spec.loader
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        # Mount directory -> generated ConfigMap. /model is a Secret.
        mounts = {
            "": "app.yaml",
            "/scores": "scores.yaml",
            "/fx": "fx.yaml",
            "/visual": "visual.yaml",
            "/vendor": "vendor.yaml",
        }
        generated = manifests()
        for route, (path, _) in server.ASSETS.items():
            directory, _, name = path.rpartition("/")
            if directory == "/model":
                continue
            with self.subTest(route=route):
                self.assertIn(f"\n  {name}: ", generated[mounts[directory]])
        # Rehearsal is a mode of the single studio page.
        self.assertEqual(server.ASSETS["/score"], server.ASSETS["/"])
        # Only the show renderer's worker may evaluate generated code.
        self.assertIn(server.WORKER, server.ASSETS)
        self.assertIn("'unsafe-eval'", server.WORKER_POLICY)
        self.assertIn("default-src 'none'", server.WORKER_POLICY)

    def test_roommates_and_music_assistant_only(self) -> None:
        stack = json.loads(
            (ROOT / "tofu/cloudflare-access/applications.tf.json").read_text()
        )
        app = stack["resource"]["cloudflare_zero_trust_access_application"][
            "music_studio"
        ]
        self.assertEqual(app["domain"], "music-studio.rupan.dev")
        self.assertEqual(
            app["policies"],
            [
                {
                    "id": "${cloudflare_zero_trust_access_policy.roommates.id}",
                    "precedence": 1,
                }
            ],
        )
        policy = yaml.safe_load((SITE / "network-policy.yaml").read_text())["spec"]
        self.assertIn("Egress", policy["policyTypes"])
        self.assertFalse(policy.get("egress"))
        access = yaml.safe_load((SITE / "music-egress.yaml").read_text())["spec"]
        self.assertEqual(
            access["endpointSelector"], {"matchLabels": {"app": "music-studio-web"}}
        )
        self.assertEqual(
            access["egress"],
            [
                {
                    "toEntities": ["host", "remote-node"],
                    "toPorts": [{"ports": [{"port": "8095", "protocol": "TCP"}]}],
                }
            ],
        )
        self.assertEqual(policy["podSelector"], {})
