import unittest
from unittest.mock import patch

from scripts.ci import mcp_provision as provision


class ProvisionTest(unittest.TestCase):
    def test_permission_gates(self) -> None:
        expected = {"pull": True, "push": False, "admin": False}
        provision.check_permissions(expected)
        for key, value in expected.items():
            with self.assertRaises(SystemExit):
                provision.check_permissions({**expected, key: not value})
            with self.assertRaises(SystemExit):
                provision.check_permissions(
                    {k: v for k, v in expected.items() if k != key}
                )

    def test_oauth_origin(self) -> None:
        with patch.object(provision.urllib.request, "build_opener") as opener:
            for target in (
                "https://git.rupan.dev.evil/login/oauth/authorize",
                "http://git.rupan.dev/login/oauth/authorize",
                "https://git.rupan.dev/user/login",
            ):
                with (
                    patch.object(
                        provision,
                        "request",
                        side_effect=[("", ""), ("/", ""), (target, "")],
                    ) as request,
                    self.assertRaises(SystemExit),
                ):
                    provision.woodpecker("fake")
                self.assertEqual(request.call_count, 3)
            opener.return_value.open.assert_not_called()

    def test_no_plaintext(self) -> None:
        with patch.object(provision.subprocess, "run") as run:
            run.return_value.stdout = b"sops: " + b"x" * 40
            with self.assertRaises(SystemExit):
                provision.seal({"token": "x" * 40})


class BranchTest(unittest.TestCase):
    def test_no_relaxation(self) -> None:
        from scripts.verifier import claude_branches as bot

        for rule in (
            {},
            {"enable_push": True},
            {"enable_push": False, "unprotected_file_patterns": "*"},
        ):
            with self.assertRaises(SystemExit):
                bot.check_rule(rule)
        bot.check_rule({"enable_push": False})

    def test_unprotected_release_denied(self) -> None:
        from scripts.verifier import claude_branches as bot

        with patch.object(bot.org, "Forgejo") as api:
            api.call.side_effect = [
                {"permissions": {"admin": False, "push": True}},
                [
                    {"name": "main", "protected": True, "user_can_push": False},
                    {"name": "release/v1", "protected": False, "user_can_push": True},
                ],
                [],
            ]
            with self.assertRaises(SystemExit):
                bot.verify_bot(api, "homelab")
            api.call.reset_mock()
            with self.assertRaises(SystemExit):
                bot.protect(api, "other")
            api.call.assert_not_called()


class DeploySourceTest(unittest.TestCase):
    def test_existing_values_and_recipients_must_be_preserved(self) -> None:
        from scripts.ci.mcp_deploy_source import verify

        before = b"existing: original\nsops: {age: [host]}\n"
        after = before + b"mcp-deploy-source-token: ENC[AES256_GCM,data:sealed]\n"
        verify(before, after, "plaintext")
        for bad in (
            after.replace(b"original", b"other"),
            after.replace(b"host", b"extra"),
            after.replace(b"sealed", b"plaintext"),
            after.replace(b"ENC[", b"bad["),
        ):
            with self.assertRaises(SystemExit):
                verify(before, bad, "plaintext")
