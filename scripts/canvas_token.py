"""Install or rotate the Canvas API token (`just canvas-token`).

Prompts for the token without echo, checks it against Canvas, and writes
gitops/secrets/canvas-api-token.sops.yaml encrypted to the Flux recipient.
The plaintext only travels through sops' stdin; nothing can decrypt the
file locally afterwards, and rotation simply overwrites it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET = Path("gitops/secrets/canvas-api-token.sops.yaml")
KUSTOMIZATION = Path("gitops/secrets/kustomization.yaml")
BASE_URL = "https://canvas.wisc.edu"
# UW–Madison caps student tokens at 30 days.
MAX_LIFETIME = dt.timedelta(days=30)


def render_secret(token: str, expires: dt.date) -> str:
    return json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "canvas-api-token", "namespace": "canvas"},
            "type": "Opaque",
            "stringData": {"token": token, "expires": expires.isoformat()},
        }
    )


def list_secret(kustomization: str, entry: str) -> str:
    lines = kustomization.splitlines()
    if f"  - {entry}" in lines:
        return kustomization
    last = max(i for i, line in enumerate(lines) if line.startswith("  - "))
    lines.insert(last + 1, f"  - {entry}")
    return "\n".join(lines) + "\n"


def parse_expiry(text: str, today: dt.date) -> dt.date:
    expires = dt.date.fromisoformat(text) if text else today + MAX_LIFETIME
    if expires < today:
        raise ValueError(f"expiry {expires} is in the past")
    return expires


def check_token(token: str) -> str:
    request = urllib.request.Request(
        f"{BASE_URL}/api/v1/users/self/profile",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return str(json.load(response).get("name") or "unknown user")
    except urllib.error.HTTPError as error:
        raise SystemExit(
            f"Canvas rejected the token (HTTP {error.code}); nothing written"
        ) from None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install or rotate the Canvas API token."
    )
    parser.add_argument(
        "--skip-check", action="store_true", help="do not call Canvas first"
    )
    args = parser.parse_args()
    token = getpass.getpass("Canvas API token (hidden): ").strip()
    if not token:
        print("No token entered; nothing written", file=sys.stderr)
        return 1
    today = dt.date.today()
    default = today + MAX_LIFETIME
    answer = input(f"Expiry shown in Canvas, YYYY-MM-DD [{default}]: ").strip()
    try:
        expires = parse_expiry(answer, today)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if not args.skip_check:
        print(f"Token works for {check_token(token)}")
    encrypted = subprocess.run(
        [
            "sops",
            "--encrypt",
            "--filename-override",
            str(SECRET),
            "--input-type",
            "json",
            "--output-type",
            "yaml",
            "/dev/stdin",
        ],
        cwd=ROOT,
        input=render_secret(token, expires),
        capture_output=True,
        text=True,
        check=False,
    )
    if encrypted.returncode != 0:
        print(encrypted.stderr.strip(), file=sys.stderr)
        return 1
    (ROOT / SECRET).write_text(encrypted.stdout)
    kustomization = ROOT / KUSTOMIZATION
    kustomization.write_text(list_secret(kustomization.read_text(), SECRET.name))
    print(f"Wrote {SECRET} (expires {expires}). Ship it to install the token.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
