import json
import sqlite3
import unittest

from scripts.nas.forgejo_oidc import DISCOVERY, provision


class ForgejoLoginTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(
            """CREATE TABLE login_source (
            type, name UNIQUE, is_active, is_sync_enabled, cfg, created_unix, updated_unix
            )"""
        )
        self.client = {"ClientID": "example", "ClientSecret": "fixture"}

    def test_add_once_without_role_or_sync_changes(self) -> None:
        provision(self.db, self.client)
        provision(self.db, self.client)
        (row,) = self.db.execute("SELECT * FROM login_source")
        self.assertEqual(row[:4], (6, "Authentik", 1, 0))
        config = json.loads(row[4])
        self.assertEqual(config["OpenIDConnectAutoDiscoveryURL"], DISCOVERY)
        self.assertNotIn("AdminGroup", config)
        self.assertNotIn("SkipLocalTwoFA", config)

    def test_preserve_disabled_source(self) -> None:
        provision(self.db, self.client)
        with self.db:
            self.db.execute("UPDATE login_source SET is_active=0")
        with self.assertRaises(ValueError):
            provision(self.db, self.client)
        self.assertEqual(
            self.db.execute("SELECT is_active FROM login_source").fetchone(), (0,)
        )

    def test_refuse_empty_secret(self) -> None:
        with self.assertRaises(ValueError):
            provision(self.db, {**self.client, "ClientSecret": ""})
