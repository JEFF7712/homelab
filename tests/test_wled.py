"""WLED controller settings: config/wled/controllers.json and scripts/wled.py."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts import wled
from scripts.ci import notify
from scripts.ci.policy import SCHEDULES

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


def ctrl(
    settings: dict[str, object], presets: dict[str, dict] | None = None
) -> wled.Controller:
    return wled.Controller("test", "test_wled", "wled-test", settings, presets or {})


class FakeClient:
    """Stands in for Pod or Direct: serves fixed JSON or raises for every path."""

    host = "10.0.20.9"

    def __init__(self, docs: dict[str, object] | None = None) -> None:
        self.docs = docs

    def get(self, path: str) -> object:
        if self.docs is None:
            raise OSError("timed out")
        return self.docs[path]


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

    def test_power_limit_and_total_length_across_outputs(self) -> None:
        for name, entry in self.config["controllers"].items():
            with self.subTest(controller=name):
                settings = entry["settings"]
                global_limit = settings["hw.led.maxpwr"]
                self.assertGreater(global_limit, 0)
                outputs = {
                    path.removesuffix(".len"): length
                    for path, length in settings.items()
                    if path.startswith("hw.led.ins.") and path.endswith(".len")
                }
                self.assertTrue(outputs)
                self.assertEqual(settings["hw.led.total"], sum(outputs.values()))
                for output in outputs:
                    # WLED uses the global limit when it is set.
                    self.assertIn(settings[f"{output}.maxpwr"], (0, global_limit))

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


class PresetTest(unittest.TestCase):
    WANT = {
        "1": {
            "n": "Default 51-52",
            "mainseg": 0,
            "seg": [
                {"id": 0, "start": 0, "stop": 51},
                {"id": 1, "start": 51, "stop": 103},
            ],
        }
    }

    def test_live_preset_with_extra_fields_matches(self) -> None:
        live = {
            "0": {},
            "1": {
                "n": "Default 51-52",
                "mainseg": 0,
                "seg": [
                    {"id": 0, "start": 0, "stop": 51, "fx": 27, "col": [[0, 255, 0]]},
                    {"id": 1, "start": 51, "stop": 103, "fx": 27},
                    {"stop": 0},
                ],
            },
        }
        self.assertEqual(wled.preset_drift(live, self.WANT), [])

    def test_missing_or_changed_preset_drifts(self) -> None:
        self.assertEqual(wled.preset_drift({"0": {}}, self.WANT), ["1"])
        changed = {"1": {**self.WANT["1"], "seg": [{"id": 0, "start": 0, "stop": 103}]}}
        self.assertEqual(wled.preset_drift(changed, self.WANT), ["1"])

    def test_save_body_stores_the_object_not_the_live_state(self) -> None:
        body = wled.preset_save_body("1", self.WANT["1"])
        self.assertEqual(body["psave"], 1)
        self.assertIs(body["o"], True)
        self.assertNotIn("on", body)
        self.assertNotIn("bri", body)

    def test_configured_boot_presets_exist(self) -> None:
        config = wled.load_config(ROOT)
        for name, entry in config["controllers"].items():
            boot = str(entry["settings"].get("def.ps", 0))
            with self.subTest(controller=name):
                if boot != "0":
                    self.assertIn(boot, entry.get("presets", {}))


class LibraryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = wled.load_config(ROOT)
        self.names = {body["n"] for body in self.config["library"].values()}

    def test_every_controller_gets_the_library_on_each_segment(self) -> None:
        for name, entry in self.config["controllers"].items():
            presets = wled.controller(self.config, name).presets
            segments = entry.get("segments", [0])
            with self.subTest(controller=name):
                for pid, body in self.config["library"].items():
                    self.assertEqual(presets[pid]["n"], body["n"])
                    self.assertEqual(
                        [seg["id"] for seg in presets[pid]["seg"]], segments
                    )
                    for seg in presets[pid]["seg"]:
                        self.assertEqual(seg["fx"], body["seg"]["fx"])
        living = wled.controller(self.config, "living-room").presets
        self.assertEqual(len(living["16"]["seg"]), 2)
        # The boot preset is still the controller's own.
        self.assertEqual(living["1"]["n"], "Default 51-52")

    def test_library_ids_cannot_shadow_a_controller_preset(self) -> None:
        config = json.loads((ROOT / wled.CONFIG).read_text())
        config["controllers"]["kitchen-counter"]["presets"] = {"10": {"n": "x"}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / wled.CONFIG).parent.mkdir(parents=True)
            (root / wled.CONFIG).write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "reuse library IDs"):
                wled.load_config(root)

    def test_library_looks_turn_the_strip_on_and_names_are_unique(self) -> None:
        bodies = self.config["library"].values()
        self.assertEqual(len(self.names), len(self.config["library"]))
        for body in bodies:
            with self.subTest(preset=body["n"]):
                self.assertIs(body["on"], True)
                self.assertGreater(body["bri"], 0)

    def test_home_assistant_names_only_library_presets(self) -> None:
        """A renamed preset would otherwise fail its scene or automation."""
        used: set[str] = set()
        ha = ROOT / "home-assistant"
        for path in sorted(ha.glob("scenes/*.yaml")):
            for entity, value in yaml.safe_load(path.read_text())["entities"].items():
                if entity.endswith("_led_strip_preset"):
                    used.add(value)
        for path in [*ha.glob("automations/*.yaml"), *ha.glob("scripts/*.yaml")]:
            text = path.read_text()
            if "_led_strip_preset" not in text:
                continue
            used.update(re.findall(r"option: ([A-Z][A-Za-z ]+)\n", text))
            used.update(re.findall(r"'(Sunrise|Bedtime)'", text))
        theme = yaml.safe_load(
            (ha / "automations/bedroom_strip_matrix_theme.yaml").read_text()
        )
        variables = theme["actions"][0]["variables"]
        used.update(variables["themes"].values())
        used.update(variables["replaceable"])
        evening = yaml.safe_load((ha / "scripts/evening_strips.yaml").read_text())
        looks = evening["fields"]["look"]["selector"]["select"]["options"]
        self.assertEqual(looks, evening["sequence"][0]["variables"]["automatic"])
        used.update(looks)
        self.assertGreaterEqual(len(used), 10)
        self.assertLessEqual(used, self.names)


class ReportTest(unittest.TestCase):
    CONFIG = {"firmware": {"version": "16.0.1"}}
    INFO = {"ver": "16.0.1"}

    def test_matching_controller_is_ok(self) -> None:
        client = FakeClient(
            {
                "json/info": self.INFO,
                "json/cfg": {"def": {"on": False}},
                "presets.json": {},
            }
        )
        result = wled.inspect(self.CONFIG, ctrl({"def.on": False}), client, False)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["problems"], [])

    def test_drift_lists_settings_firmware_and_presets(self) -> None:
        client = FakeClient(
            {
                "json/info": {"ver": "0.15.4"},
                "json/cfg": {"def": {"on": True}},
                "presets.json": {},
            }
        )
        controller = ctrl({"def.on": False}, {"1": {"n": "x"}})
        result = wled.inspect(self.CONFIG, controller, client, False)
        self.assertEqual(result["status"], "drift")
        self.assertEqual(
            result["problems"],
            [
                "firmware 0.15.4 -> 16.0.1",
                "def.on: True -> False",
                "preset 1 missing or different",
            ],
        )

    def test_unreachable_controller_is_an_error_not_a_crash(self) -> None:
        result = wled.inspect(self.CONFIG, ctrl({}), FakeClient(None), False)
        self.assertEqual(result["status"], "error")
        self.assertIn("unreachable", result["problems"][0])

    def test_notification_names_each_failing_controller(self) -> None:
        report = {
            "controllers": [
                {"name": "a", "address": "10.0.20.1", "status": "ok", "problems": []},
                {
                    "name": "b",
                    "address": "10.0.20.2",
                    "status": "drift",
                    "problems": ["ota.lock: False -> True"],
                },
            ]
        }
        title, message = notify.summarise_wled(report)
        self.assertEqual(title, "WLED drift: 1 controller(s)")
        self.assertIn("b (10.0.20.2): drift", message)
        self.assertIn("ota.lock: False -> True", message)
        self.assertNotIn("a (10.0.20.1)", message)


class ScheduleTest(unittest.TestCase):
    def test_weekly_drift_check_is_read_only(self) -> None:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        operation = catalog["wled-drift-weekly"]
        self.assertFalse(operation["mutation"])
        self.assertEqual(operation["environment"]["TF_HTTP_USERNAME"], "plan")
        command = " ".join(operation["commands"])
        self.assertIn(
            "scripts.wled check --direct --report artifacts/wled/drift.json", command
        )
        self.assertIn("scripts.ci.notify wled-drift artifacts/wled/drift.json", command)
        for verb in ("apply", "flash", "secret"):
            self.assertNotIn(f"scripts.wled {verb}", command)
        for name, operations in SCHEDULES.items():
            with self.subTest(schedule=name):
                expected = 1 if name == "weekly" else 0
                self.assertEqual(operations.count("wled-drift-weekly"), expected)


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
