from __future__ import annotations

import unittest
from pathlib import Path

import yaml
from jinja2.nativetypes import NativeEnvironment

AUTOMATIONS = Path(__file__).resolve().parents[1] / "home-assistant" / "automations"
THERMOSTAT = "climate.living_room_ac_living_room_ac_thermostat"


class ApartmentAwayTest(unittest.TestCase):
    def test_shared_light_reconnection_triggers_shutoff(self) -> None:
        automation = yaml.safe_load(
            (AUTOMATIONS / "shared_spaces_empty_lights_off.yaml").read_text()
        )
        enforcement = next(t for t in automation["triggers"] if t["id"] == "enforced")
        self.assertEqual(enforcement["to"], "on")
        self.assertNotIn("from", enforcement)
        for entity in (
            "light.kitchen_ceiling_light_1",
            "light.kitchen_ceiling_light_2",
            "switch.kitchen_mushroom_lamp",
        ):
            self.assertIn(entity, enforcement["entity_id"])

    def test_reconcile_only_retries_on_shared_lights_and_switches(self) -> None:
        automation = yaml.safe_load(
            (AUTOMATIONS / "shared_spaces_empty_lights_off.yaml").read_text()
        )
        branch = next(
            b
            for b in automation["actions"][0]["choose"]
            if {"condition": "trigger", "id": "reconcile"} in b["conditions"]
        )
        self.assertIn(
            {
                "condition": "state",
                "entity_id": "input_boolean.guest_mode",
                "state": "off",
            },
            branch["conditions"],
        )
        sequence = branch["sequence"]
        states = {
            "light.kitchen_ceiling_light_1": ("light", "on"),
            "light.kitchen_ceiling_light_2": ("light", "off"),
            "switch.kitchen_mushroom_lamp": ("switch", "on"),
            "switch.exit_sign": ("switch", "unavailable"),
            "binary_sensor.motion": ("binary_sensor", "on"),
            "light.bedroom": ("light", "on"),
        }
        labeled = set(states) - {"light.bedroom"}
        template = NativeEnvironment().from_string(
            sequence[0]["variables"]["shared_lights_on"]
        )
        result = template.render(
            label_entities=lambda label: (
                sorted(labeled) if label == "shared_space" else []
            ),
            expand=lambda entities: [
                {
                    "entity_id": entity,
                    "domain": states[entity][0],
                    "state": states[entity][1],
                }
                for entity in entities
            ],
        )
        self.assertEqual(
            result, ["light.kitchen_ceiling_light_1", "switch.kitchen_mushroom_lamp"]
        )
        self.assertEqual(
            sequence[-1]["target"], {"entity_id": "{{ shared_lights_on }}"}
        )

    def test_every_ac_shutoff_uses_the_supported_hvac_mode(self) -> None:
        automation = yaml.safe_load(
            (AUTOMATIONS / "living_room_ac_away_setback.yaml").read_text()
        )
        branches = {
            branch["conditions"][0]["id"]: branch["sequence"]
            for branch in automation["actions"][0]["choose"]
        }
        for trigger in ("left_empty", "enforced", "restart"):
            with self.subTest(trigger=trigger):
                self.assertEqual(
                    branches[trigger][-1],
                    {
                        "action": "climate.set_hvac_mode",
                        "target": {"entity_id": THERMOSTAT},
                        "data": {"hvac_mode": "off"},
                    },
                )
