"""Install pinned Minecraft Java 26.4.1 on Fabric, Temurin 25, Playit and the bridge."""

import base64
import hashlib
import json
import shutil
import tarfile
from pathlib import Path
from urllib.request import urlopen

runtime = Path("/runtime")
data = Path("/data")
backup = Path("/backup")
MODRINTH = "https://cdn.modrinth.com/data/"
# Server-side only: vanilla clients join without installing anything.
MODS = {
    "fabric-api.jar": (
        "P7dR8mSH/versions/ePTbzLyF/fabric-api-0.170.0%2B26.4.1.jar",
        "649df19056da119fea75615b92ec2d33998c3cec23c519c0c7c7feb1a30b9af1",
    ),
    "lithium.jar": (
        "gvQqBUqZ/versions/8yeb3Imo/lithium-fabric-0.27.1%2Bmc26.4.jar",
        "bacc39d892276ee41d9936f1eb6b192a7c47bb430ff35eefa1cc6b05d270e927",
    ),
    "ferritecore.jar": (
        "uXXizFIs/versions/d5ddUdiB/ferritecore-9.0.0-fabric.jar",
        "213966c72ed967acc7392beb28a866fba301ff56b9976c2e7801c2db7de6bf22",
    ),
    "chunky.jar": (
        "fALzjamp/versions/bxJB76HB/Chunky-Fabric-1.5.123.jar",
        "f12775feb3c408640d9c603f0d3d1e65ba498bc18c9fcdfc3573982edbdd5f7d",
    ),
    "floodgate.jar": (
        "bWrNNfkb/versions/B2A3nP6t/Floodgate-Fabric-2.2.8-b72.jar",
        "9b14ec94c1a49afc6e14f20709f92781b7da9eb280ee4b62a78940a161fa0794",
    ),
}


def download(path, url, digest):
    with urlopen(url, timeout=90) as response, path.open("wb") as output:
        shutil.copyfileobj(response, output)
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {path.name}")
    return path


def restore(source: Path, target: Path) -> None:
    """Seed an empty world volume from the NFS copy, keeping the copy intact."""
    if (target / "world/level.dat").exists() or not (source / "world").is_dir():
        return
    partial = target / "world.partial"
    shutil.rmtree(partial, ignore_errors=True)
    shutil.copytree(source / "world", partial)
    for path in source.glob("*.json"):
        shutil.copy2(path, target / path.name)
    partial.rename(target / "world")


archive = download(
    runtime / "java.tar.gz",
    "https://github.com/adoptium/temurin25-binaries/releases/download/"
    "jdk-25.0.5.1%2B2/OpenJDK25U-jre_x64_linux_hotspot_25.0.5.1_2.tar.gz",
    "2edef9e4f81ec5ee426d023336d4cfbd7b4644e99884e7a73a6a867b70b17acf",
)
with tarfile.open(archive) as package:
    package.extractall(runtime, filter="data")
archive.unlink()
(runtime / "java").symlink_to("jdk-25.0.5.1+2-jre/bin/java")
# The launcher fetches the vanilla 26.4.1 jar into /data/.fabric on first boot
# and checks it against Mojang's version manifest.
download(
    runtime / "fabric.jar",
    "https://meta.fabricmc.net/v2/versions/loader/26.4.1/0.20.1/2.0.1/server/jar",
    "4915a5af8af1ee618b7a7efc7d8cb9fb123fa1675e5cc77faea2876d362903ed",
)
download(
    runtime / "playit",
    "https://github.com/playit-cloud/playit-agent/releases/download/v2.1.1/playit-linux-amd64",
    "b7ec3d5894257881b47b0955f67c5e23961338c934e5fdbbabfe44ad9330eb09",
).chmod(0o755)
restore(backup, data)
mods = data / "mods"
shutil.rmtree(mods, ignore_errors=True)
mods.mkdir()
for name, (path, digest) in MODS.items():
    download(mods / name, MODRINTH + path, digest)
# Bedrock players arrive through ViaProxy, because Geyser speaks Java 26.3 only.
download(
    runtime / "viaproxy.jar",
    "https://github.com/ViaVersion/ViaProxy/releases/download/v3.5.1/ViaProxy-3.5.1.jar",
    "d2e5a69bea90e3b5d9e1c8be182070f9af22b008d1ba2ddae998bd3961be660c",
)
bridge = data / "bridge"
(bridge / "plugins/Geyser").mkdir(parents=True, exist_ok=True)
download(
    bridge / "plugins/geyser.jar",
    "https://download.geysermc.org/v2/projects/geyser/versions/2.12.2/builds/1351/"
    "downloads/viaproxy",
    "e7e5543cfae70e0ddaa1e6d552d99768ae2263783a3bfbff34cc347bcd24dc3f",
)
floodgate = data / "config/floodgate"
floodgate.mkdir(parents=True, exist_ok=True)
chunky = data / "config/chunky"
chunky.mkdir(parents=True, exist_ok=True)
(chunky / "config.json").write_text(
    json.dumps(
        {
            "version": 2,
            "language": "en",
            "continueOnRestart": True,
            "forceLoadExistingChunks": False,
            "silent": False,
            "updateInterval": 30,
        }
    )
)
config = Path("/config")
shutil.copyfile(config / "floodgate.yml", floodgate / "config.yml")
shutil.copyfile(config / "viaproxy.yml", bridge / "viaproxy.yml")
shutil.copyfile(config / "geyser.yml", bridge / "plugins/Geyser/config.yml")
shutil.copyfile(config / "server.properties", data / "server.properties")
(data / "server-icon.png").write_bytes(
    base64.b64decode((config / "icon.png.b64").read_bytes())
)
# Vanilla owns the live list after first boot. Never discard dashboard approvals.
if not (data / "whitelist.json").exists():
    shutil.copyfile(config / "whitelist.json", data / "whitelist.json")
(data / "eula.txt").write_text("eula=true\n")
