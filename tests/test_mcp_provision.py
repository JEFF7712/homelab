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
