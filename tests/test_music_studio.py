"""Offline contract for the Roommates-only simulator."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.websites.studio import ROOT, SITE, manifests, package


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
            self.assertTrue((SITE / name).read_text() == contents, name)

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

    def test_roommates_and_no_egress(self) -> None:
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
        self.assertEqual(policy["podSelector"], {})
