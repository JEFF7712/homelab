"""Bootstrap independent read-only deployment tokens. Only export sealed bundles."""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import yaml

from scripts.ci.mcp_provision import REPO, check_permissions, remote, require
from scripts.forgejo_org import Forgejo

HOSTS = {"adguard-netbird-01": "10.0.30.10", "nas-01": "10.0.30.20"}
KEY = "mcp-deploy-source-token"
DIR = "/run/mcp-deploy-source-bootstrap"
# Use the existing restricted homelab collaborator. Never distribute the CI clone credential.
MINT = r"""
set -euo pipefail
install -d -m 0700 /run/mcp-deploy-source-bootstrap
cd /run/mcp-deploy-source-bootstrap
umask 077
if ! test -s "$1"; then
    export FORGEJO_WORK_DIR=/persist/forgejo FORGEJO_CUSTOM=/persist/forgejo/custom
    for credential in /run/credentials/forgejo.service/FORGEJO__*; do
        if test -e "$credential"; then export "$(basename "$credential")=$credential"; fi
    done
    forgejo="$(readlink -e /proc/$(systemctl show -p MainPID --value forgejo.service)/exe)"
    runuser -u forgejo -- "$forgejo" admin user generate-access-token \
        --username homelab-mcp-reader --token-name "mcp-deploy-$1" --scopes read:repository --raw > "$1.new"
    mv "$1.new" "$1"
fi
cat "$1"
"""
# The host's identity never leaves that host. Read the token on stdin only.
SEAL = r"""
set -euo pipefail
test "$(hostname)" = "$1"
umask 077
work=$(mktemp -d /run/mcp-source.XXXXXXXX)
trap 'unlink "$work/bundle.yaml"; rmdir "$work"' EXIT
read -r value
cat > "$work/bundle.yaml"
export SOPS_AGE_KEY_CMD="$2/bin/ssh-to-age -private-key -i /persist/etc/ssh/ssh_host_ed25519_key"
printf '%s' "$value" | "$3/bin/sops" set --value-stdin "$work/bundle.yaml" '["mcp-deploy-source-token"]'
test "$("$3/bin/sops" decrypt --extract '["mcp-deploy-source-token"]' "$work/bundle.yaml")" = "${value//\"/}"
cat "$work/bundle.yaml"
"""


def verify(before: bytes, after: bytes, token: str) -> None:
    old, new = yaml.safe_load(before), yaml.safe_load(after)
    require(
        token.encode() not in after and new.pop(KEY).startswith("ENC[AES256_GCM,"),
        "Unsealed token",
    )
    require(old["sops"]["age"] == new["sops"]["age"], "Changed recipients")
    del old["sops"], new["sops"]
    require(old == new, "Existing ciphertext changed")


def run(host: str, cmd: str, data: bytes = b"") -> bytes:
    result = subprocess.run(
        ["ssh", *shlex.split(os.environ["NIX_SSHOPTS"]), "rupan@" + HOSTS[host], cmd],
        input=data,
        capture_output=True,
        timeout=180,
    )
    require(result.returncode == 0, f"{host} remote step failed ({result.returncode})")
    return result.stdout


def main() -> None:
    paths = []
    for package in ("ssh-to-age", "sops"):
        expr = (
            "(builtins.getFlake (toString ./flake)).inputs.nixpkgs.legacyPackages.x86_64-linux."
            + package
        )
        path = subprocess.check_output(
            [
                "nix",
                "build",
                "--impure",
                "--no-link",
                "--print-out-paths",
                "--expr",
                expr,
            ],
            text=True,
        ).strip()
        require(
            bool(re.fullmatch("/nix/store/[a-z0-9.-]+", path)), "Unexpected store path"
        )
        paths.append(path)
    for host, ip in HOSTS.items():
        before = Path(f"secrets/hosts/{host}.sops.yaml").read_bytes()
        stage = f"/run/{host}.mcp-deploy.sops.yaml"
        print(host, "checking persisted public key", flush=True)
        public = (
            run(host, "sudo cat /persist/etc/ssh/ssh_host_ed25519_key.pub")
            .decode()
            .split()
        )
        line = " ".join([ip, *public[:2]])
        require(
            line in Path("gitops/homelab-mcp/known_hosts").read_text().splitlines(),
            "Host key mismatch",
        )
        run(
            host,
            "sudo install -m 0444 /dev/stdin /run/mcp-source-host.pub",
            (line + "\n").encode(),
        )
        if (
            KEY in yaml.safe_load(before)
            or run(host, f"if test -s {stage}; then echo staged; fi").strip()
        ):
            print(host, "already provisioned")
            continue
        print(host, "realising pinned tools", flush=True)
        subprocess.run(
            ["nix", "copy", "--to", "ssh://rupan@" + ip, *paths],
            check=True,
            timeout=240,
        )
        print(host, "checking dedicated token", flush=True)
        token = remote("sudo bash -se -- " + host, MINT.encode()).decode().strip()
        require(bool(re.fullmatch("[0-9a-f]{40}", token)), "Invalid token")
        client = Forgejo(token)
        check_permissions(client.call("GET", REPO)["permissions"])
        rev = client.call("GET", REPO + "/branches/main")["commit"]["id"]
        client.call("GET", REPO + "/commits/" + rev + "/status")
        print(host, "sealing host bundle", flush=True)
        after = run(
            host,
            "sudo bash -c " + shlex.quote(SEAL) + " -- " + host + " " + " ".join(paths),
            json.dumps(token).encode() + b"\n" + before,
        )
        verify(before, after, token)
        run(host, "sudo install -m 0444 /dev/stdin " + stage, after)
        remote("sudo unlink " + DIR + "/" + host)
        print(host, "verified and staged ciphertext", flush=True)


if __name__ == "__main__":
    main()
