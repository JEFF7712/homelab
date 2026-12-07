from __future__ import annotations

import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

BEDROOM_LIGHTS = {
    "light.desk_lamp_desk_lamp",
    "light.floor_lamp_floor_lamp",
    "light.bedroom_led_strip",
}

SHARED_ZIGBEE_LIGHTS = {
    "light.kitchen_ceiling_light_1",
    "light.kitchen_ceiling_light_2",
    "light.living_room_floor_lamp",
    "light.living_room_tulip_lamp",
}


class TestBedroomMusicMode(unittest.TestCase):
    def test_helper_definition(self) -> None:
        helper_file = (
            REPO_ROOT
            / "home-assistant"
            / "helpers"
            / "input_boolean_bedroom_music_mode.yaml"
        )
        self.assertTrue(helper_file.is_file(), "Helper file must exist")
        data = yaml.safe_load(helper_file.read_text(encoding="utf-8"))
        self.assertEqual(data.get("entity_id"), "input_boolean.bedroom_music_mode")
        self.assertEqual(data.get("name"), "Bedroom Music Mode")

    def test_entity_registry_registration(self) -> None:
        entities_file = REPO_ROOT / "home-assistant" / "registries" / "entities.yaml"
        data = yaml.safe_load(entities_file.read_text(encoding="utf-8"))
        registered = [
            entry.get("entity_id") for entry in data if isinstance(entry, dict)
        ]
        self.assertIn("input_boolean.bedroom_music_mode", registered)
        # Separate toggle from the shared-spaces one.
        self.assertIn("input_boolean.shared_music_mode", registered)

    def test_effects_script(self) -> None:
        script_file = (
            REPO_ROOT / "home-assistant" / "scripts" / "effects_bedroom_music_mode.yaml"
        )
        self.assertTrue(script_file.is_file(), "Effects script must exist")
        data = yaml.safe_load(script_file.read_text(encoding="utf-8"))
        self.assertEqual(data.get("alias"), "Effects: Bedroom Music Mode")
        sequence = data.get("sequence", [])
        self.assertEqual(len(sequence), 1)
        self.assertEqual(sequence[0].get("action"), "input_boolean.toggle")
        self.assertEqual(
            sequence[0].get("target", {}).get("entity_id"),
            "input_boolean.bedroom_music_mode",
        )

    def test_lighting_automation_uses_separate_ledfx_scene(self) -> None:
        auto_file = (
            REPO_ROOT / "home-assistant" / "automations" / "bedroom_music_mode.yaml"
        )
        self.assertTrue(auto_file.is_file(), "Automation file must exist")
        raw_text = auto_file.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_text)

        self.assertEqual(data.get("id"), "bedroom_music_mode")
        self.assertEqual(data.get("alias"), "Lighting: Bedroom Music Mode")

        # No polling loops or delays, mirroring the shared contract; repeats
        # only walk the fixed list of lamps.
        self.assertNotIn("while:", raw_text)
        self.assertNotIn("until:", raw_text)
        self.assertNotIn("delay:", raw_text)
        self.assertNotIn("states.media_player", raw_text)

        # The matrix display takes part through its toggle; the integration
        # sets its effect, so no fixed LedFx scene runs any more.
        self.assertIn("input_boolean.bedroom_matrix_power", raw_text)
        self.assertIn("input_boolean.bedroom_music_mode_matrix", raw_text)
        self.assertNotIn("rest_command.ledfx", raw_text)

        # Bedroom lights follow the bedroom zone, never the shared one.
        self.assertIn("sensor.music_director_bedroom", raw_text)
        self.assertNotIn("sensor.music_director\n", raw_text)
        self.assertIn("light.bedroom_led_strip", raw_text)
        self.assertIn("script.bedroom_music_area", raw_text)
        for light in SHARED_ZIGBEE_LIGHTS:
            self.assertNotIn(light, raw_text)
        self.assertIn("input_boolean.bedroom_music_mode", raw_text)
        self.assertNotIn("input_boolean.shared_music_mode", raw_text)
        self.assertNotIn("script.shared_music_area", raw_text)

    def test_area_script_paints_only_bedroom_lamps(self) -> None:
        script = yaml.safe_load(
            (
                REPO_ROOT / "home-assistant" / "scripts" / "bedroom_music_area.yaml"
            ).read_text(encoding="utf-8")
        )
        areas = script["sequence"][0]["variables"]["areas"]
        lamps = {light for area in areas.values() for light in area["lights"]}
        self.assertEqual(lamps, BEDROOM_LIGHTS - {"light.bedroom_led_strip"})
        raw = yaml.safe_dump(script)
        self.assertIn("sensor.music_director_bedroom", raw)
        self.assertIn("pre_bedroom_music_", raw)
        # The shared Adaptive Lighting switches stay on: lamps are marked
        # manually controlled instead.
        self.assertNotIn("switch.turn_off", raw)

    def test_director_has_a_bedroom_zone(self) -> None:
        from scripts.home_assistant.canonical import DuplicateKeySafeLoader

        core = yaml.load(
            (REPO_ROOT / "home-assistant" / "core" / "configuration.yaml").read_text(
                encoding="utf-8"
            ),
            Loader=DuplicateKeySafeLoader,
        )
        zone = core["music_director"]["zones"]["bedroom"]
        self.assertEqual(zone["player"], "media_player.bedroom_speaker")
        self.assertEqual(zone["enabled"], "input_boolean.bedroom_music_mode")
        self.assertEqual(
            zone["strips"],
            {
                "input_boolean.bedroom_music_mode_led_strip": "bedroom-led-strip",
                "input_boolean.bedroom_music_mode_matrix": "bedroom-matrix-2d",
            },
        )
        self.assertEqual(zone["areas"], ["desk_lamp", "floor_lamp"])
        for area in zone["areas"]:
            self.assertIn(f"bedroom_music_mode_{area}", core["input_boolean"])
        self.assertIn("bedroom_music_mode_led_strip", core["input_boolean"])
        self.assertIn("bedroom_music_mode_matrix", core["input_boolean"])
        self.assertIn("bedroom_music_mode_effect", core["input_select"])
        from tests.test_music_director import rules

        matrix = zone["profiles"]["bedroom-matrix-2d"]
        self.assertTrue(matrix["matrix"])
        helper = matrix["effect_select"].split(".", 1)[1]
        options = core["input_select"][helper]["options"]
        self.assertEqual(options[:2], ["Auto", "Track Auto"])
        self.assertEqual(options[-1], "Spotify Vinyl")
        self.assertEqual(options[-1].lower().replace(" ", "_"), rules.MATRIX_VINYL)
        self.assertEqual(
            {option.lower().replace(" ", "_") for option in options[2:-1]},
            set(rules.MATRIX_EFFECTS),
        )
        # The matrix's own Auto shows the vinyl once Music Mode lets go.
        self.assertIn("Spotify", core["input_select"]["bedroom_matrix_mode"]["options"])

    def test_the_matrix_follows_music_mode_only_while_it_takes_part(self) -> None:
        from scripts.home_assistant.canonical import DuplicateKeySafeLoader

        core = yaml.load(
            (REPO_ROOT / "home-assistant" / "core" / "configuration.yaml").read_text(
                encoding="utf-8"
            ),
            Loader=DuplicateKeySafeLoader,
        )
        sensors = [
            sensor
            for block in core["template"]
            for sensor in block.get("binary_sensor", [])
        ]
        (gate,) = [s for s in sensors if s["name"] == "Bedroom Matrix Music Mode"]
        for entity in (
            "input_boolean.bedroom_music_mode",
            "input_boolean.bedroom_music_mode_matrix",
            "'Spotify Vinyl'",
        ):
            self.assertIn(entity, gate["state"])
        deployment = yaml.safe_load(
            (REPO_ROOT / "gitops" / "led-matrix" / "deployment.yaml").read_text(
                encoding="utf-8"
            )
        )
        (container,) = [
            c
            for c in deployment["spec"]["template"]["spec"]["containers"]
            if any(e["name"] == "MUSIC_MODE_ENTITY" for e in c.get("env", []))
        ]
        env = {e["name"]: e.get("value") for e in container["env"]}
        self.assertEqual(
            env["MUSIC_MODE_ENTITY"], "binary_sensor.bedroom_matrix_music_mode"
        )
        # The display switches itself; the automation never picks its mode.
        automation = (
            REPO_ROOT / "home-assistant" / "automations" / "bedroom_music_mode.yaml"
        ).read_text(encoding="utf-8")
        self.assertNotIn("input_select.bedroom_matrix_mode", automation)

    def test_dashboard_offers_the_matrix_controls(self) -> None:
        bedroom = (
            REPO_ROOT / "home-assistant" / "dashboards" / "bedroom-lights.yaml"
        ).read_text(encoding="utf-8")
        self.assertIn("input_boolean.bedroom_music_mode_matrix", bedroom)
        self.assertIn("input_select.bedroom_music_mode_matrix_effect", bedroom)

    def test_lights_off_and_on_end_bedroom_music_mode_first(self) -> None:
        for name in ("bedroom_lights_off", "bedroom_lights_on"):
            script = yaml.safe_load(
                (REPO_ROOT / "home-assistant" / "scripts" / f"{name}.yaml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                script["sequence"][0], {"action": "script.bedroom_music_mode_end"}
            )

    def test_voice_automation_has_bedroom_triggers(self) -> None:
        voice_file = (
            REPO_ROOT
            / "home-assistant"
            / "automations"
            / "jarvis_voice_music_mode.yaml"
        )
        data = yaml.safe_load(voice_file.read_text(encoding="utf-8"))
        triggers = data.get("triggers", [])
        trigger_ids = [t.get("id") for t in triggers]
        self.assertIn("on", trigger_ids)
        self.assertIn("off", trigger_ids)
        self.assertIn("bedroom_on", trigger_ids)
        self.assertIn("bedroom_off", trigger_ids)

        raw_text = voice_file.read_text(encoding="utf-8")
        self.assertIn("input_boolean.bedroom_music_mode", raw_text)
        self.assertIn("input_boolean.shared_music_mode", raw_text)
        # Bare "music mode" keeps targeting shared spaces; bedroom needs qualifier.
        self.assertIn("turn on bedroom music mode", raw_text)
        self.assertIn("turn off bedroom music mode", raw_text)

    def test_dashboards_contain_bedroom_music_mode(self) -> None:
        bedroom = (
            REPO_ROOT / "home-assistant" / "dashboards" / "bedroom-lights.yaml"
        ).read_text(encoding="utf-8")
        self.assertIn("script.effects_bedroom_music_mode", bedroom)
        self.assertIn("input_boolean.bedroom_music_mode", bedroom)


if __name__ == "__main__":
    unittest.main()
