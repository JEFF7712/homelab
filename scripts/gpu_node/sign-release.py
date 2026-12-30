#!/usr/bin/env python3
"""Sign the GPU lender client with an offline OpenSSH Ed25519 key."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "gitops/gpu-hub/app"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--serial", required=True, type=int)
    parser.add_argument("--app", type=Path, default=APP)
    args = parser.parse_args()
    manifest = args.app / "gpu-pool.release.json"
    previous = json.loads(manifest.read_text())["serial"] if manifest.exists() else 0
    if args.serial <= previous:
        parser.error(f"release serial must exceed {previous}")
    source = (args.app / "gpu_pool_cli.py").read_bytes()
    data = {
        "serial": args.serial,
        "sha256": hashlib.sha256(source).hexdigest(),
        "size": len(source),
    }
    payload = (json.dumps(data, sort_keys=True) + "\n").encode()
    signature = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(args.key), "-n", "gpu-pool-release"],
        input=payload,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    if not signature.startswith(b"-----BEGIN SSH SIGNATURE-----"):
        raise ValueError("missing OpenSSH signature")
    manifest.with_suffix(".json.sig").write_bytes(signature)
    manifest.write_bytes(payload)
    print(f"Signed release {args.serial} with SHA-256 {data['sha256']}")


if __name__ == "__main__":
    main()
