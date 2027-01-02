from __future__ import annotations

import json
import os
import re
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import yaml

ROOT = Path(__file__).resolve().parents[1]
# Registry pull credentials are rendered from the image lock by the registry
# rollout operations after registry-verify, so CI keeps owning them.
CI_OWNED = {
    "/persist/secrets/k3s-registries.yaml",
    "/persist/secrets/registry-auth.json",
}
OPERATORS = {"operator_flux", "operator_recovery"}


def recipient_anchors() -> dict[str, str]:
    """Map each .sops.yaml key anchor name to its age recipient."""
    events = yaml.parse((ROOT / ".sops.yaml").read_text())
    return {
        event.anchor: event.value
        for event in events
        if isinstance(event, yaml.ScalarEvent) and event.anchor
    }


def rule_recipients(path: str) -> set[str]:
    rules = yaml.safe_load((ROOT / ".sops.yaml").read_text())["creation_rules"]
    for rule in rules:
        if re.search(rule["path_regex"], path):
            if "key_groups" in rule:
                return {key for group in rule["key_groups"] for key in group["age"]}
            return set(rule["age"].split(","))
    raise AssertionError(f"no .sops.yaml rule matches {path}")


def load_bundle(path: Path) -> dict:
    text = path.read_text()
    return json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)


def repository_path(store_path: str) -> str:
    return "secrets/" + store_path.split("/secrets/", 1)[1]


HOST = os.environ.get("HOST_SECRETS_HOST", "")


def only(*hosts: str) -> Callable[[Callable[..., None]], Callable[..., None]]:
    return unittest.skipUnless(HOST in hosts, f"reads {', '.join(hosts)}")


@unittest.skipUnless(HOST, "runs in the flake's host-secrets checks")
class HostSecretsTest(unittest.TestCase):
    """One host's facts, evaluated by hostSecrets in flake/flake.nix."""

    config: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.config = json.loads(Path(os.environ["HOST_SECRETS_FACTS"]).read_text())

    def unit(self, name: str) -> str:
        return self.config["units"][name]

    def restarts(self, secret: str) -> list[str]:
        return self.config["secrets"][secret]["restartUnits"]

    def test_host_decrypts_its_own_file_with_the_persisted_host_key(self) -> None:
        self.assertEqual(
            self.config["ageKeys"], ["/persist/etc/ssh/ssh_host_ed25519_key"]
        )
        own = f"secrets/hosts/{HOST}.sops.yaml"
        if (ROOT / own).exists():
            self.assertEqual(repository_path(self.config["defaultSopsFile"]), own)
        else:
            self.assertIsNone(self.config["defaultSopsFile"])

    def test_file_recipients_are_operators_plus_consuming_hosts(self) -> None:
        anchors = recipient_anchors()
        operators = {anchors[name] for name in OPERATORS}
        consumed = {
            repository_path(secret["sopsFile"])
            for secret in self.config["secrets"].values()
        }
        for path in sorted(consumed):
            if not path.startswith(("secrets/hosts/", "secrets/shared/")):
                continue
            with self.subTest(path=path):
                expected = rule_recipients(path)
                self.assertTrue(operators <= expected)
                if path.startswith("secrets/hosts/"):
                    owner = path.removeprefix("secrets/hosts/").removesuffix(
                        ".sops.yaml"
                    )
                    self.assertEqual(expected - operators, {anchors[owner]})
                bundle = load_bundle(ROOT / path)
                actual = {entry["recipient"] for entry in bundle["sops"]["age"]}
                self.assertEqual(actual, expected)
        # Every host's check together: a shared file's recipients are exactly
        # the hosts that read it.
        for file in sorted((ROOT / "secrets/shared").iterdir()):
            path = file.relative_to(ROOT).as_posix()
            with self.subTest(path=path):
                self.assertEqual(
                    anchors[HOST] in rule_recipients(path), path in consumed
                )

    def test_every_declared_secret_exists_in_its_file(self) -> None:
        for name, secret in self.config["secrets"].items():
            with self.subTest(secret=name):
                if secret["key"]:
                    bundle = load_bundle(ROOT / repository_path(secret["sopsFile"]))
                    self.assertIn(secret["key"], set(bundle) - {"sops"})
                self.assertEqual(secret["mode"], "0400")
                self.assertEqual(secret["path"], f"/run/secrets/{name}")

    def test_no_unit_reads_hand_placed_secrets(self) -> None:
        for unit, text in self.config["units"].items():
            with self.subTest(unit=unit):
                paths = set(re.findall(r"/persist/secrets/[A-Za-z0-9._-]+", text))
                self.assertLessEqual(paths, CI_OWNED)

    @only("homelab-01")
    def test_first_k3s_node_holds_no_join_token(self) -> None:
        self.assertNotIn("k3s-token", self.config["secrets"])

    @only("homelab-02", "homelab-03", "homelab-04", "homelab-05")
    def test_joining_k3s_nodes_share_one_token(self) -> None:
        secret = self.config["secrets"]["k3s-token"]
        self.assertEqual(
            repository_path(secret["sopsFile"]), "secrets/shared/k3s.sops.yaml"
        )
        self.assertEqual(secret["restartUnits"], [])
        self.assertIn("--token-file /run/secrets/k3s-token", self.unit("k3s"))

    @only("adguard-netbird-01")
    def test_secret_changes_restart_their_consumers(self) -> None:
        for name in (
            "mosquitto-home-assistant-password",
            "mosquitto-zigbee2mqtt-password",
            "mosquitto-roku-bridge-password",
            "mosquitto-bus-display-password",
        ):
            self.assertEqual(self.restarts(name), ["mosquitto.service"])
        self.assertEqual(self.restarts("roku-bridge-bulbs"), ["roku-bridge.service"])
        for template, unit in (
            ("roku-bridge-mqtt.env", "roku-bridge.service"),
            ("ledfx-roku-bridge-mqtt.env", "ledfx-roku-bridge.service"),
            ("zigbee2mqtt-secret.yaml", "zigbee2mqtt-secrets.service"),
        ):
            with self.subTest(template=template):
                self.assertEqual(
                    self.config["templates"][template]["restartUnits"], [unit]
                )

    @only("adguard-netbird-01")
    def test_bridges_read_owned_secrets_directly(self) -> None:
        self.assertIn(
            "secrets/shared/mqtt-roku-bridge.sops.yaml",
            {repository_path(s["sopsFile"]) for s in self.config["secrets"].values()},
        )
        self.assertEqual(
            self.config["secrets"]["roku-bridge-bulbs"]["owner"], "roku-bridge"
        )
        bridge = self.unit("roku-bridge")
        self.assertIn("--config /run/secrets/roku-bridge-bulbs", bridge)
        self.assertIn("/run/secrets/rendered/roku-bridge-mqtt.env", bridge)

    @only("homelab-04")
    def test_ci_host_secrets_restart_their_consumers(self) -> None:
        approvals = self.unit("approvals")
        self.assertIn("operator-token:/run/secrets/approvals-operator-token", approvals)
        self.assertIn('"EnvironmentFile":"/run/secrets/approvals.env"', approvals)
        for name in ("approvals-operator-token", "approvals.env"):
            self.assertEqual(self.restarts(name), ["approvals.service"])
        # The workshop display replaced kiosk-rotate as the token's consumer.
        self.assertIn(
            "ha-token:/run/secrets/kiosk-ha-token", self.unit("workshop-display")
        )
        self.assertEqual(self.restarts("kiosk-ha-token"), ["workshop-display.service"])
        self.assertIn(
            "/run/secrets/agent-workspace-backup.env",
            self.unit("agent-workspace-backup"),
        )

    @only("homelab-05")
    def test_voice_host_secrets_restart_their_consumers(self) -> None:
        self.assertIn(
            "/run/secrets/agent-workspace-backup.env",
            self.unit("agent-workspace-backup"),
        )
        self.assertEqual(
            sorted(self.restarts("mosquitto-roku-bridge-password")),
            [
                "apollo-ble-bridge-kitchen.service",
                "apollo-ble-bridge-living-room.service",
                "controller-pairer.service",
            ],
        )

    @only("homelab-04", "nas-01")
    def test_platform_backup_reads_its_environment_from_sops(self) -> None:
        self.assertIn("/run/secrets/platform-backup.env", self.unit("platform-backup"))

    @only("nas-01")
    def test_nas_state_and_backup_credentials_use_sops(self) -> None:
        self.assertIn(
            self.config["templates"]["restic-server.htpasswd"]["path"],
            self.unit("restic-rest-server"),
        )
        for name in (
            "tofu-state-credentials.json",
            "tofu-state-server.pem",
            "tofu-state-server-key.pem",
        ):
            with self.subTest(secret=name):
                self.assertEqual(self.config["secrets"][name]["owner"], "tofu-state")
                self.assertIn(f"/run/secrets/{name}", self.unit("tofu-state"))
        self.assertIn(
            "RESTIC_PASSWORD_FILE=/run/secrets/registry-restic-password",
            self.unit("registry-backup"),
        )

    @only("homelab-04")
    def test_ci_host_reads_woodpecker_environments_from_sops(self) -> None:
        server = self.unit("woodpecker-server")
        for name in ("woodpecker-server.env", "woodpecker-clone.env"):
            self.assertIn(f"/run/secrets/{name}", server)
        clone = self.config["secrets"]["woodpecker-clone.env"]
        self.assertEqual(
            repository_path(clone["sopsFile"]), "secrets/woodpecker-clone.sops.env"
        )
        for tier in ("sandbox", "trusted", "deploy"):
            with self.subTest(tier=tier):
                self.assertIn(
                    f"/run/secrets/woodpecker-agent-{tier}.env",
                    self.unit(f"woodpecker-agent-{tier}"),
                )
        self.assertIn(
            "/run/secrets/woodpecker-policy.env", self.unit("woodpecker-policy")
        )


if __name__ == "__main__":
    unittest.main()
