import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EQ_PATH = ROOT / "flake" / "modules" / "soundbar-eq.py"
spec = importlib.util.spec_from_file_location("soundbar_eq", EQ_PATH)
assert spec and spec.loader
eq = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = eq  # dataclasses resolve annotations through it
spec.loader.exec_module(eq)

TOPIC = eq.TOPIC


class PresetTests(unittest.TestCase):
    def test_default_state_cuts_bass(self) -> None:
        state = eq.EqState()
        self.assertEqual(state.preset, "Less bass")
        self.assertLess(state.gains["bass"], 0)

    def test_every_preset_sets_every_band_in_range(self) -> None:
        for name, gains in eq.PRESETS.items():
            self.assertEqual(set(gains), set(eq.BAND_KEYS), name)
            for value in gains.values():
                self.assertEqual(eq.clamp_gain(value), value, name)

    def test_moving_a_slider_makes_custom_and_back(self) -> None:
        state = eq.apply_preset(eq.EqState(), "Flat")
        state = eq.set_band(state, "bass", -2)
        self.assertEqual(state.preset, eq.CUSTOM)
        state = eq.set_band(state, "bass", 0)
        self.assertEqual(state.preset, "Flat")

    def test_slider_values_are_clamped_and_snapped(self) -> None:
        state = eq.set_band(eq.EqState(), "treble", 40)
        self.assertEqual(state.gains["treble"], eq.GAIN_MAX)
        state = eq.set_band(state, "treble", -3.3)
        self.assertEqual(state.gains["treble"], -3.5)

    def test_unknown_preset_and_band_change_nothing(self) -> None:
        state = eq.EqState()
        self.assertEqual(eq.apply_preset(state, "Loudness war"), state)
        self.assertEqual(eq.set_band(state, "sub", 3), state)


class FilterTests(unittest.TestCase):
    def test_cuts_need_no_preamp(self) -> None:
        self.assertEqual(eq.preamp_db(eq.PRESETS["Less bass"]), 0.0)

    def test_boosts_are_offset_by_the_preamp(self) -> None:
        preamp = eq.preamp_db(eq.PRESETS["Bass boost"])
        self.assertLess(preamp, -4.5)
        self.assertGreaterEqual(preamp, -6.6)

    def test_response_matches_band_gains_where_bands_dominate(self) -> None:
        gains = dict(eq.PRESETS["Flat"], bass=-4.0)
        low, mid = eq.response_db(gains, (20.0, 2000.0))
        self.assertAlmostEqual(low, -4.0, delta=0.3)
        self.assertAlmostEqual(mid, 0.0, delta=0.2)

    def test_disabled_sends_flat_gains_but_keeps_settings(self) -> None:
        state = eq.set_enabled(eq.apply_preset(eq.EqState(), "Bass boost"), False)
        params = eq.filter_params(state)
        self.assertTrue(all(value == 0.0 for value in params.values()))
        self.assertEqual(state.gains, eq.PRESETS["Bass boost"])

    def test_spa_props_names_every_filter_node(self) -> None:
        props = eq.spa_props(eq.filter_params(eq.EqState()))
        self.assertTrue(props.startswith("{ params = [ ") and props.endswith(" ] }"))
        names = set(re.findall(r'"([a-z_]+):Gain"', props))
        self.assertEqual(names, {*eq.BAND_KEYS, "preamp"})

    def test_bands_match_the_filter_graph(self) -> None:
        source = (ROOT / "flake" / "modules" / "soundbar-eq.nix").read_text()
        for band in eq.BANDS:
            pattern = (
                rf'band "{band.key}" "bq_{band.kind}" {band.freq:g}(\.0)? {band.q:g}'
            )
            self.assertRegex(source, pattern, band.key)


class CommandTests(unittest.TestCase):
    def test_preset_band_and_switch_commands(self) -> None:
        state = eq.handle_command(eq.EqState(), f"{TOPIC}/preset/set", "Dialogue")
        self.assertEqual(state.preset, "Dialogue")
        state = eq.handle_command(state, f"{TOPIC}/mid/set", "4.0")
        self.assertEqual((state.gains["mid"], state.preset), (4.0, eq.CUSTOM))
        state = eq.handle_command(state, f"{TOPIC}/enabled/set", "OFF")
        self.assertFalse(state.enabled)

    def test_malformed_commands_are_ignored(self) -> None:
        state = eq.EqState()
        for topic, payload in (
            (f"{TOPIC}/mid/set", "loud"),
            (f"{TOPIC}/enabled/set", "maybe"),
            (f"{TOPIC}/state", "x"),
            ("roku/other/set", "1"),
        ):
            self.assertEqual(eq.handle_command(state, topic, payload), state)


class DiscoveryTests(unittest.TestCase):
    def test_entities_and_topics(self) -> None:
        messages = eq.discovery_messages()
        ids = {config["default_entity_id"] for config in messages.values()}
        self.assertEqual(
            ids,
            {
                "select.soundbar_eq_preset",
                "switch.soundbar_eq_enabled",
                "sensor.soundbar_eq_response",
                *(f"number.soundbar_eq_{key}" for key in eq.BAND_KEYS),
            },
        )
        for topic, config in messages.items():
            self.assertTrue(topic.startswith("homeassistant/"), topic)
            self.assertTrue(config.get("command_topic", TOPIC).startswith(TOPIC))
        preset = messages["homeassistant/select/soundbar_eq/preset/config"]
        self.assertEqual(preset["options"][-1], eq.CUSTOM)

    def test_state_payload_feeds_every_template(self) -> None:
        payload = eq.state_payload(eq.EqState())
        for config in eq.discovery_messages().values():
            for name in re.findall(r"value_json\.([a-z_]+)", json.dumps(config)):
                self.assertIn(name, payload)
        self.assertEqual(len(payload["frequencies"]), len(payload["response"]))


class StateFileTests(unittest.TestCase):
    def test_round_trip_and_corrupt_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = eq.set_band(eq.EqState(), "presence", 2.5)
            eq.save_state(path, state)
            self.assertEqual(eq.load_state(path), state)
            path.write_text("{not json")
            self.assertEqual(eq.load_state(path), eq.EqState())

    def test_find_node_id(self) -> None:
        dump = [
            {
                "id": 40,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"node.name": "soundbar_eq.output"}},
            },
            {
                "id": 41,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"node.name": "soundbar_eq"}},
            },
        ]
        self.assertEqual(eq.find_node_id(dump), 41)
        self.assertIsNone(eq.find_node_id(dump[:1]))


if __name__ == "__main__":
    unittest.main()
