"""Build-time download of the pinned model weights, verified by SHA-256.

Runs in the Dockerfile only (the build has network; the pod does not).
All-In-One's harmonix folds come from a fixed Hugging Face revision;
demucs' htdemucs (four stems, for allin1) and htdemucs_6s (guitar and piano
for the event streams) go where torch.hub looks for them under TORCH_HOME.
separate.py's BS-RoFormer SW and MDX23C DrumSep checkpoints and configs come
from python-audio-separator's model release and go to a second directory
(argv[2]), which the Dockerfile copies in layers under 1 GiB.
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

ALLINONE_REVISION = "379e5fd010b3fdd0ee8381ff8cbcfa51d70b5c19"
ALLINONE = {
    "harmonix-fold0-0vra4ys2.pth": "0db596dfb0995f41d62f6267d76a9d54c046f1649bd35e1dbeca0c5f9a7b8acd",
    "harmonix-fold1-3ozjhtsj.pth": "607b4864eaabccd4f6951410d5ea6676666ad1cfa6ce2e18bc99f3824b77c3b7",
    "harmonix-fold2-gmgo0nsy.pth": "67c28ec7ca612d365e5fcb152f6530eb53e34c4303940afb30fd17a295c958a4",
    "harmonix-fold3-i92b7m8p.pth": "446d05672b2669cdb7d9b8bbbc228a4f3592484335a7995cca89a744e3950ddc",
    "harmonix-fold4-1bql5qo0.pth": "96327222ab9b33c005388b788ba602f529aa03cc4dde1c859c011f1004490493",
    "harmonix-fold5-x4z5zeef.pth": "c87f162a1090290bcbb863688746784919cf912c56744fb3d81a1a7dba3b114e",
    "harmonix-fold6-x7t226rq.pth": "13e7e639bf30fcd3fa049ad863088773a4e57b06d7c68581385b3ef625c60688",
    "harmonix-fold7-qwwskhg6.pth": "b888b7fba95efa3d5a37ca013fe7efe2741621ea9ca335e6b2723e4fd0fade57",
}
HTDEMUCS = (
    (
        "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th",
        "8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4",
    ),
    (
        "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/5c90dfd2-34c22ccb.th",
        "34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd",
    ),
)


SEPARATION_BASE = (
    "https://github.com/nomadkaraoke/python-audio-separator/releases/download/"
    "model-configs"
)
SEPARATION = {
    "BS-Roformer-SW.ckpt": "24e7d35ee9c64415673d3fd33e06a67cac2c103c5df6267ba1576459c775916e",
    "BS-Roformer-SW.yaml": "b558996f1e25eb48798bd6502505a5de94c4f966d6edfb1a0420f06cc40b501a",
    "MDX23C-DrumSep-aufr33-jarredou.ckpt": "d2a4aa53eb584d21eead358a4e66d1882ad182911be018f052b5da73be9096d0",
    "config_drumsep_mdx23c.yaml": "17d1649a227f841165bdb4c11a42082898192a1ea3ceab7e7e0b9293d6589dd6",
}


def fetch(url: str, digest: str, target: Path) -> None:
    with urllib.request.urlopen(url, timeout=900) as response:
        data = response.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != digest:
        sys.exit(f"hash mismatch for {url}: {actual} != {digest}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    print(f"verified {target.name}")


def main() -> None:
    models = Path(sys.argv[1])
    base = f"https://huggingface.co/taejunkim/allinone/resolve/{ALLINONE_REVISION}"
    for name, digest in ALLINONE.items():
        fetch(f"{base}/{name}", digest, models / "allinone" / name)
    for url, digest in HTDEMUCS:
        target = models / "torch" / "hub" / "checkpoints" / url.rsplit("/", 1)[1]
        fetch(url, digest, target)
    separation = Path(sys.argv[2])
    for name, digest in SEPARATION.items():
        fetch(f"{SEPARATION_BASE}/{name}", digest, separation / name)


if __name__ == "__main__":
    main()
