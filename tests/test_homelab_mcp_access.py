import json
import unittest
from pathlib import Path


class AccessTest(unittest.TestCase):
    def test_owner_and_claude_only(self) -> None:
        path = (
            Path(__file__).resolve().parents[1]
            / "tofu/cloudflare-access/applications.tf.json"
        )
        apps = json.loads(path.read_text())["resource"][
            "cloudflare_zero_trust_access_application"
        ]
        for key in ("homelab_mcp", "forgejo_mcp"):
            self.check_app(apps[key], key.replace("_", "-") + ".rupan.dev")

    def check_app(self, app: dict, domain: str) -> None:
        self.assertEqual(app["destinations"], [{"type": "public", "uri": domain}])
        self.assertEqual(
            app["policies"],
            [
                {
                    "id": "${cloudflare_zero_trust_access_policy.main_rupan.id}",
                    "precedence": 1,
                }
            ],
        )
        oauth = app["oauth_configuration"]
        self.assertTrue(oauth["enabled"])
        self.assertEqual(oauth["grant"]["access_token_lifetime"], "15m")
        self.assertEqual(
            oauth["dynamic_client_registration"],
            {
                "enabled": True,
                "allow_any_on_localhost": False,
                "allow_any_on_loopback": False,
                "allowed_uris": ["https://claude.ai/api/mcp/auth_callback"],
            },
        )
