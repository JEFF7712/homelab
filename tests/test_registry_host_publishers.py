from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.ci.service_release import RELEASES, host_credential, release_auth
from scripts.registry.provision_host_publishers import (
    host_identities,
    merge,
    provision,
)
from scripts.registry.provision_publisher import auth_file

ROOT = Path(__file__).resolve().parents[1]
SONG = RELEASES["song-timeline"]
LIVE_USERS = b"node:$2y$node\nmaintenance:$2y$m\n"


def policy(users: list[str]) -> bytes:
    return json.dumps(
        {
            "repositories": {
                release.repository: {
                    "defaultPolicy": [],
                    "policies": [
                        {"users": ["node"], "actions": ["read"]},
                        {
                            "users": users if release is SONG else [release.identity],
                            "actions": ["read", "create", "update"],
                        },
                    ],
                }
                for release in RELEASES.values()
            }
        }
    ).encode()


class Hosts:
    """Records SSH commands and answers the reads the provisioner makes."""

    def __init__(self, grant: list[str], held: bytes = b"", users: bytes = LIVE_USERS):
        self.policy = policy(grant)
        self.held = held
        self.users = users
        self.calls: list[tuple[str, str, bytes | None]] = []

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        data = kwargs.get("input")
        if argv[0] == "htpasswd":
            return subprocess.CompletedProcess(argv, 0, f"{argv[-1]}:$2y$new\n", "")
        host, command = argv[-2], argv[-1]
        self.calls.append((host, command, data))
        output = b""
        if command == "sudo cat /persist/zot/access-control.json":
            output = self.policy
        elif command == "sudo cat /persist/zot/htpasswd":
            output = self.users
        elif "|| sudo cat" in command:
            output = self.held
        return subprocess.CompletedProcess(argv, 0, output, b"")

    def writes(self) -> list[tuple[str, str, bytes | None]]:
        return [call for call in self.calls if "cat" not in call[1]]


def run(hosts: Hosts, authenticates: bool = True) -> tuple[str, Any]:
    out = io.StringIO()
    with (
        patch.dict("os.environ", {"NIX_SSHOPTS": "-i key"}),
        patch("scripts.registry.provision_host_publishers.subprocess.run", hosts.run),
        patch(
            "scripts.registry.provision_host_publishers.RELEASES",
            {SONG.name: SONG},
        ),
        patch(
            "scripts.registry.provision_host_publishers.authenticates",
            return_value=authenticates,
        ),
        patch("scripts.registry.provision_host_publishers.verify") as verify,
        contextlib.redirect_stdout(out),
    ):
        provision()
    return out.getvalue(), verify


class ProvisionHostPublishersTest(unittest.TestCase):
    def test_every_release_is_builder_held(self) -> None:
        self.assertTrue(
            {release.identity for release in RELEASES.values()} <= host_identities()
        )
        self.assertIn("publisher-spotify-matrix", host_identities())

    def test_platform_retains_live_application_logins(self) -> None:
        self.assertEqual(
            merge(
                "node:x\nforgejo-residue:old\n",
                "node:y\nforgejo-residue:new\n",
                host_identities(),
            ),
            "node:x\nforgejo-residue:new\n",
        )

    def test_missing_credential_is_issued_swapped_and_installed(self) -> None:
        hosts = Hosts([SONG.identity])
        output, verify = run(hosts)
        swap = next(call for call in hosts.calls if "systemctl restart zot" in call[1])
        self.assertIn(hashlib.sha256(LIVE_USERS).hexdigest(), swap[1])
        staged = next(
            call for call in hosts.calls if call[1].endswith("/htpasswd") and call[2]
        )
        assert staged[2] is not None
        self.assertEqual(
            staged[2].decode().splitlines(),
            [*LIVE_USERS.decode().splitlines(), f"{SONG.identity}:$2y$new"],
        )
        install = hosts.writes()[-1]
        self.assertEqual(install[0], "rupan@10.0.30.14")
        self.assertIn(
            f"-o service-release -g service-release /dev/stdin {host_credential(SONG)}",
            install[1],
        )
        assert install[2] is not None
        document = json.loads(install[2])
        user, password = (
            base64.b64decode(document["auths"]["registry.rupan.dev"]["auth"])
            .decode()
            .split(":", 1)
        )
        self.assertEqual(user, SONG.identity)
        verify.assert_called_once_with(SONG.identity, password)
        self.assertNotIn(password, output)

    def test_a_working_held_credential_changes_nothing(self) -> None:
        hosts = Hosts(
            [SONG.identity],
            held=auth_file(SONG.identity, "pw").encode(),
            users=LIVE_USERS + f"{SONG.identity}:$2y$old\n".encode(),
        )
        output, _ = run(hosts)
        self.assertEqual(hosts.writes(), [])
        self.assertIn("unchanged", output)

    def test_a_rejected_held_credential_is_reissued(self) -> None:
        hosts = Hosts(
            [SONG.identity],
            held=auth_file(SONG.identity, "pw").encode(),
            users=LIVE_USERS + f"{SONG.identity}:$2y$old\n".encode(),
        )
        run(hosts, authenticates=False)
        staged = next(
            call for call in hosts.calls if call[1].endswith("/htpasswd") and call[2]
        )
        assert staged[2] is not None
        self.assertEqual(staged[2].decode().count(SONG.identity + ":"), 1)
        self.assertIn(f"{SONG.identity}:$2y$new", staged[2].decode())

    def test_a_policy_for_another_identity_writes_nothing(self) -> None:
        for grant in ([], ["publisher-other"], [SONG.identity, "publisher-other"]):
            hosts = Hosts(grant)
            with self.subTest(grant=grant), self.assertRaises(ValueError):
                run(hosts)
            self.assertEqual(hosts.writes(), [])

    def test_merge_takes_builder_held_entries_from_the_live_file(self) -> None:
        secret = "node:$2y$secret\npublisher-spotify-matrix:$2y$stale\n"
        live = (
            "node:$2y$live\n"
            f"{SONG.identity}:$2y$held\n"
            "publisher-spotify-matrix:$2y$rotated\n"
            "publisher-stale:$2y$x\n"
        )
        identities = {SONG.identity, "publisher-spotify-matrix", "publisher-gone"}
        # Live wins for a builder-held identity, even over the secret's entry;
        # every other identity comes only from the secret.
        self.assertEqual(
            merge(secret, live, identities),
            "node:$2y$secret\n"
            f"{SONG.identity}:$2y$held\n"
            "publisher-spotify-matrix:$2y$rotated\n",
        )
        # Before provisioning the secret's entry stays.
        self.assertEqual(merge(secret, "node:$2y$live\n", identities), secret)

    def test_platform_deploy_installs_the_merged_htpasswd(self) -> None:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        commands = catalog["deploy-registry-platform"]["commands"]
        installs = [c for c in commands if "/dev/stdin /persist/zot/htpasswd" in c]
        self.assertEqual(len(installs), 1)
        self.assertTrue(installs[0].endswith("< /tmp/zot-htpasswd"))
        merging = commands.index(
            next(c for c in commands if "provision_host_publishers merge" in c)
        )
        self.assertLess(merging, commands.index(installs[0]))
        operation = catalog["registry-provision-publishers"]
        self.assertTrue(operation["agent"])
        self.assertTrue(operation["mutation"])
        self.assertFalse(operation["automatic"])
        self.assertEqual(operation["group"], "registry-platform")
        self.assertNotIn("REGISTRY_HTPASSWD_FILE", operation["environment"])


class BuilderHeldCredentialTest(unittest.TestCase):
    def test_worker_reads_the_held_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            held = Path(directory)
            with patch("scripts.ci.service_release.HOST_CREDENTIALS", held):
                with self.assertRaisesRegex(
                    ValueError, "registry-provision-publishers"
                ):
                    release_auth(SONG)
                document = json.loads(auth_file(SONG.identity, "pw"))
                (held / "song-timeline.json").write_text(json.dumps(document))
                self.assertEqual(release_auth(SONG), document)


if __name__ == "__main__":
    unittest.main()
