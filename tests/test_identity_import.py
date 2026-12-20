import unittest

from scripts.identity_import import GROUPS, accounts


class AccessImportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.policies = {
            key: {
                "decision": "allow",
                "include": [{"email": {"email": f"{key}@example.org"}}],
            }
            for key in GROUPS
        }

    def test_overlapping_memberships_preserve_owner_boundary(self) -> None:
        self.policies["roommates"]["include"].append(
            {"email": {"email": "FRIENDS@example.org"}}
        )
        entries = accounts(self.policies)
        self.assertEqual(entries["friends@example.org"], ["friends", "roommates"])
        self.assertEqual(entries["main_rupan@example.org"], ["owner"])

    def test_refuses_ambiguous_owner_and_non_email_grants(self) -> None:
        self.policies["main_rupan"]["include"].extend(
            self.policies["friends"]["include"]
        )
        with self.assertRaises(ValueError):
            accounts(self.policies)
        self.policies["main_rupan"]["include"].pop()
        self.policies["friends"]["include"].append({"everyone": {}})
        with self.assertRaises(ValueError):
            accounts(self.policies)
