"""WLED controller settings: config/wled/controllers.json and scripts/wled.py."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts import wled

ROOT = Path(__file__).resolve().parents[1]
SECRET = {"ota-passcode": "p" * 24, "ap-password": "a" * 20}
CFG = {
    "def": {"on": True, "ps": 0},
    "hw": {
        "led": {
            "maxpwr": 4800,
            "ins": [
                {"type": 22, "pin": [16], "len": 166, "ledma": 255, "maxpwr": 4065},
                {"type": 22, "pin": [2], "len": 30, "ledma": 55, "maxpwr": 900},
            ],
        }
    },
    "ota": {"lock": False, "aota": True, "pskl": 7},
    "ap": {"pskl": 8},
}


def ctrl(settings: dict[str, object]) -> wled.Controller:
    return wled.Controller("test", "test_wled", "wled-test", settings)


class ConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = wled.load_config(ROOT)

    def test_every_controller_has_a_reservation(self) -> None:
        for name, entry in self.config["controllers"].items():
            with self.subTest(controller=name):
                address = wled.address(entry["device"], ROOT)
                self.assertTrue(address.startswith("10.0.20."), address)

    def test_every_controller_secret_is_encrypted_and_deployed(self) -> None:
        kustomization = yaml.safe_load((ROOT / wled.SECRETS_KUSTOMIZATION).read_text())
        for name, entry in self.config["controllers"].items():
            with self.subTest(controller=name):
                manifest = f"{entry['secret']}.sops.yaml"
                doc = yaml.safe_load((ROOT / wled.SECRETS_DIR / manifest).read_text())
                self.assertIn("sops", doc)
                for key in wled.SECRET_LENGTHS.values():
                    self.assertTrue(doc["stringData"][key].startswith("ENC["))
                self.assertIn(manifest, kustomization["resources"])

    def test_names_and_hostnames_are_unique(self) -> None:
        for field in ("id.name", "id.mdns"):
            values = [c["settings"][field] for c in self.config["controllers"].values()]
            self.assertEqual(len(values), len(set(values)), field)

    def test_firmware_is_pinned(self) -> None:
        firmware = self.config["firmware"]
        self.assertRegex(firmware["sha256"], r"^[0-9a-f]{64}$")
        self.assertIn(f"/v{firmware['version']}/", firmware["url"])
        self.assertTrue(firmware["url"].endswith("/" + firmware["asset"]))

    def test_power_limit_fits_each_output(self) -> None:
        for name, entry in self.config["controllers"].items():
            with self.subTest(controller=name):
                settings = entry["settings"]
                self.assertEqual(
                    settings["hw.led.maxpwr"], settings["hw.led.ins.0.maxpwr"]
                )
                self.assertEqual(settings["hw.led.total"], settings["hw.led.ins.0.len"])

    def test_repeating_a_baseline_path_is_rejected(self) -> None:
        bad = json.loads((ROOT / wled.CONFIG).read_text())
        bad["controllers"]["living-room"]["settings"]["def.on"] = True
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / wled.CONFIG).parent.mkdir(parents=True)
            (Path(tmp) / wled.CONFIG).write_text(json.dumps(bad))
            with self.assertRaisesRegex(ValueError, "repeats baseline"):
                wled.load_config(Path(tmp))


class DriftTest(unittest.TestCase):
    def test_list_index_paths(self) -> None:
        self.assertEqual(wled.get_path(CFG, "hw.led.ins.1.len"), 30)
        self.assertIs(wled.get_path(CFG, "hw.led.ins.2.len"), wled._MISSING)
        self.assertIs(wled.get_path(CFG, "nw.dns"), wled._MISSING)

    def test_secret_lengths_join_the_desired_settings(self) -> None:
        want = wled.desired(ctrl({"def.on": False}), SECRET)
        self.assertEqual(want, {"def.on": False, "ota.pskl": 24, "ap.pskl": 20})
        self.assertEqual(wled.desired(ctrl({"def.on": False}), None), {"def.on": False})

    def test_missing_paths_drift_as_none(self) -> None:
        drifts = wled.drift(CFG, {"nw.dns": [10, 0, 20, 1], "def.ps": 0})
        self.assertEqual(drifts, [wled.Drift("nw.dns", None, [10, 0, 20, 1])])

    def test_patch_copies_whole_list_and_changes_one_field(self) -> None:
        drifts = wled.drift(CFG, {"hw.led.ins.0.maxpwr": 5000, "hw.led.maxpwr": 5000})
        patch = wled.build_patch(CFG, drifts, None)
        ins = patch["hw"]["led"]["ins"]
        self.assertEqual(len(ins), 2)
        self.assertEqual(ins[0]["maxpwr"], 5000)
        self.assertEqual(ins[0]["len"], 166)
        self.assertEqual(ins[1], CFG["hw"]["led"]["ins"][1])
        self.assertEqual(patch["hw"]["led"]["maxpwr"], 5000)
        self.assertEqual(CFG["hw"]["led"]["ins"][0]["maxpwr"], 4065, "source mutated")

    def test_passwords_replace_lengths_and_ota_carries_passcode(self) -> None:
        want = wled.desired(ctrl({"ota.lock": True, "def.on": False}), SECRET)
        patch = wled.build_patch(CFG, wled.drift(CFG, want), SECRET)
        self.assertEqual(
            patch,
            {
                "def": {"on": False},
                "ota": {"lock": True, "psk": SECRET["ota-passcode"]},
                "ap": {"psk": SECRET["ap-password"]},
            },
        )
        self.assertNotIn(SECRET["ota-passcode"], json.dumps(wled.redact(patch)))

    def test_ota_change_without_secret_is_refused(self) -> None:
        drifts = wled.drift(CFG, {"ota.aota": False})
        with self.assertRaises(SystemExit):
            wled.build_patch(CFG, drifts, None)

    def test_reboot_needed_only_for_boot_time_settings(self) -> None:
        self.assertFalse(wled.needs_reboot([wled.Drift("light.gc.col", 1, 2.8)]))
        self.assertTrue(wled.needs_reboot([wled.Drift("id.mdns", "a", "b")]))
        self.assertTrue(wled.needs_reboot([wled.Drift("if.ntp.tz", 0, 5)]))

    def test_restore_body_keeps_light_state_only(self) -> None:
        state = {
            "on": True,
            "bri": 200,
            "transition": 7,
            "seg": [
                {
                    "id": 0,
                    "start": 0,
                    "stop": 166,
                    "col": [[1, 2, 3]],
                    "fx": 9,
                    "len": 166,
                }
            ],
        }
        self.assertEqual(
            wled.restore_body(state),
            {
                "on": True,
                "bri": 200,
                "seg": [
                    {"id": 0, "start": 0, "stop": 166, "col": [[1, 2, 3]], "fx": 9}
                ],
            },
        )


class SecretManifestTest(unittest.TestCase):
    def test_manifest_is_a_home_assistant_secret(self) -> None:
        doc = yaml.safe_load(
            wled.secret_manifest(
                "wled-test", {"ota-passcode": 'a"b', "ap-password": "x"}
            )
        )
        self.assertEqual(doc["kind"], "Secret")
        self.assertEqual(
            doc["metadata"], {"name": "wled-test", "namespace": "home-assistant"}
        )
        self.assertEqual(doc["stringData"], {"ota-passcode": 'a"b', "ap-password": "x"})

    def test_remote_program_compiles(self) -> None:
        compile(wled.REMOTE, "remote", "exec")
        self.assertIsNone(re.search(r"\bprint\([^)]*psk", wled.REMOTE))


if __name__ == "__main__":
    unittest.main()
