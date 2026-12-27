from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOSQUITTO = ROOT / "flake/modules/adguard-netbird/mosquitto.nix"


class RokuBridgeContractTests(unittest.TestCase):
    def test_broker_user_is_scoped_to_roku_and_discovery(self) -> None:
        mosquitto = MOSQUITTO.read_text()

        self.assertIn("roku-bridge = {", mosquitto)
        self.assertIn('passwordFile = passwordFile "roku-bridge";', mosquitto)
        self.assertIn('"readwrite homeassistant/#"', mosquitto)
        self.assertIn('"readwrite roku/#"', mosquitto)

    def test_home_assistant_may_command_device_topics(self) -> None:
        mosquitto = MOSQUITTO.read_text()

        ha_start = mosquitto.index('"home-assistant" = {')
        ha_block = mosquitto[ha_start : mosquitto.index("};", ha_start)]
        self.assertIn('"readwrite roku/#"', ha_block)
        self.assertIn('"readwrite bus-display/#"', ha_block)


if __name__ == "__main__":
    unittest.main()
