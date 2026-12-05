from __future__ import annotations

import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from scripts.home_assistant.canonical import parse_yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
HA_ROOT = REPO_ROOT / "home-assistant"
MATRIX_POWER = "input_boolean.bedroom_matrix_power"


def load(relative: str) -> dict[str, Any]:
    path = HA_ROOT / relative
    if not path.is_file():
        raise AssertionError(f"missing Home Assistant source file: {relative}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise AssertionError(f"{relative} must parse to a mapping")
    return data


def walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def action_targets(document: dict[str, Any], action: str) -> set[str]:
    targets: set[str] = set()
    for step in walk(document):
        if step.get("action") != action:
            continue
        target = step.get("target")
        if not isinstance(target, dict):
            continue
        entities = target.get("entity_id")
        if isinstance(entities, list):
            targets.update(str(entity) for entity in entities)
        elif isinstance(entities, str):
            targets.add(entities)
    return targets


class TestBedroomMatrixLighting(unittest.TestCase):
    def test_matrix_power_starts_off(self) -> None:
        source = parse_yaml((HA_ROOT / "core/configuration.yaml").read_text())
        self.assertIs(source["input_boolean"]["bedroom_matrix_power"]["initial"], False)

    def test_bedroom_music_mode_requires_an_off_to_on_transition_to_power_matrix(
        self,
    ) -> None:
        automation = load("automations/bedroom_music_mode.yaml")
        trigger = next(
            step for step in automation["triggers"] if step["id"] == "mode_on"
        )
        self.assertEqual(trigger["from"], "off")
        self.assertEqual(trigger["to"], "on")
        self.assertIn(MATRIX_POWER, action_targets(automation, "input_boolean.turn_on"))

    def test_bedroom_lights_off_powers_matrix_down(self) -> None:
        script = load("scripts/bedroom_lights_off.yaml")
        self.assertIn(
            MATRIX_POWER,
            action_targets(script, "input_boolean.turn_off"),
        )

    def test_bedroom_lights_on_powers_matrix_up(self) -> None:
        script = load("scripts/bedroom_lights_on.yaml")
        self.assertIn(
            MATRIX_POWER,
            action_targets(script, "input_boolean.turn_on"),
        )

    def test_matrix_power_is_not_snapshot_by_the_bedroom_scripts(self) -> None:
        """The matrix follows the room, it is not restored from a snapshot."""
        off_script = load("scripts/bedroom_lights_off.yaml")
        snapshots = [
            step for step in walk(off_script) if step.get("action") == "scene.create"
        ]
        self.assertTrue(snapshots)
        for step in snapshots:
            entities = step.get("data", {}).get("snapshot_entities", [])
            self.assertNotIn(MATRIX_POWER, entities)

    def test_away_automation_snapshots_and_enforces_the_matrix(self) -> None:
        automation = load("automations/bedroom_away_lights.yaml")
        snapshots = [
            step for step in walk(automation) if step.get("action") == "scene.create"
        ]
        self.assertTrue(snapshots)
        for step in snapshots:
            entities = step.get("data", {}).get("snapshot_entities", [])
            self.assertIn(MATRIX_POWER, entities)

        enforced_entities: set[str] = set()
        for trigger in automation.get("triggers", []):
            if trigger.get("id") != "enforced":
                continue
            enforced_entities.update(trigger.get("entity_id", []))
        self.assertIn(MATRIX_POWER, enforced_entities)

    def test_wake_up_fade_powers_matrix_up(self) -> None:
        automation = load("automations/bedroom_lights_morning_wake_up.yaml")
        self.assertIn(
            MATRIX_POWER,
            action_targets(automation, "input_boolean.turn_on"),
        )

    def test_wake_up_fade_stops_after_a_manual_off(self) -> None:
        """Turning a fade target off must stop the per-minute tick re-lighting it."""
        automation = load("automations/bedroom_lights_morning_wake_up.yaml")
        dismissed = "input_boolean.bedroom_wake_fade_dismissed"
        self.assertTrue(
            (HA_ROOT / "helpers" / f"{dismissed.replace('.', '_')}.yaml").is_file()
        )
        self.assertNotEqual(automation.get("mode"), "single")

        watched: set[str] = set()
        for trigger in automation["triggers"]:
            if trigger.get("id") == "manual_off":
                self.assertEqual(trigger.get("to"), "off")
                watched.update(trigger["entity_id"])
        # The LED strip is lit by starting its Sunrise preset.
        presets = {
            target.replace("select.", "light.").removesuffix("_preset")
            for target in action_targets(automation, "select.select_option")
        }
        lit = (
            action_targets(automation, "switch.turn_on")
            | action_targets(automation, "light.turn_on")
            | action_targets(automation, "input_boolean.turn_on")
            | presets
        ) - {"switch.adaptive_lighting_all_dimmable_lights", dismissed}
        self.assertEqual(lit, watched)

        branches = automation["actions"][-1]["choose"]
        lighting = [
            b for b in branches if "light.turn_on" in {s.get("action") for s in walk(b)}
        ]
        self.assertEqual(len(lighting), 1)
        self.assertIn(
            {"condition": "state", "entity_id": dismissed, "state": "off"},
            lighting[0]["conditions"],
        )
        self.assertIn(dismissed, action_targets(automation, "input_boolean.turn_off"))

    def test_wake_up_fade_ignores_phone_alarm_sensors(self) -> None:
        """The only alarm sensor in HA is a housemate's phone; the helper is the source."""
        raw = (HA_ROOT / "automations/bedroom_lights_morning_wake_up.yaml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("next_alarm", raw)
        self.assertIn("input_datetime.bedroom_wake_time", raw)

    def test_lighting_director_drives_the_bedroom_through_the_scripts(self) -> None:
        """The director must reuse the scripts so the matrix keeps following."""
        director = load("automations/lighting_director.yaml")
        called = {
            step.get("action")
            for step in walk(director)
            if str(step.get("action", "")).startswith("script.")
        }
        self.assertIn("script.bedroom_lights_on", called)
        self.assertIn("script.bedroom_lights_off", called)

    def test_shared_space_scripts_leave_the_matrix_alone(self) -> None:
        for relative in (
            "scripts/shared_lights_off.yaml",
            "scripts/shared_lights_on.yaml",
        ):
            with self.subTest(relative=relative):
                raw = (HA_ROOT / relative).read_text(encoding="utf-8")
                self.assertNotIn(MATRIX_POWER, raw)


if __name__ == "__main__":
    unittest.main()
