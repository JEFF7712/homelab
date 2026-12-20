"""Install pinned Minecraft Java 26.4.1, Temurin 25 and the Playit agent."""

import base64
import hashlib
import shutil
import tarfile
from pathlib import Path
from urllib.request import urlopen

runtime = Path("/runtime")
data = Path("/data")


def download(name, url, digest):
    path = runtime / name
    with urlopen(url, timeout=90) as response, path.open("wb") as output:
        shutil.copyfileobj(response, output)
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {name}")
    return path


archive = download(
    "java.tar.gz",
    "https://github.com/adoptium/temurin25-binaries/releases/download/"
    "jdk-25.0.5.1%2B2/OpenJDK25U-jre_x64_linux_hotspot_25.0.5.1_2.tar.gz",
    "2edef9e4f81ec5ee426d023336d4cfbd7b4644e99884e7a73a6a867b70b17acf",
)
with tarfile.open(archive) as package:
    package.extractall(runtime, filter="data")
archive.unlink()
(runtime / "java").symlink_to("jdk-25.0.5.1+2-jre/bin/java")
download(
    "server.jar",
    "https://piston-data.mojang.com/v1/objects/20079a472e74225dc17f924ae69eb7710b372f58/server.jar",
    "ca9ff6a1b27e603d4abb3660eb00884019675471f8cfe99a4f4659d2c79ffa96",
)
download(
    "playit",
    "https://github.com/playit-cloud/playit-agent/releases/download/v2.1.1/playit-linux-amd64",
    "b7ec3d5894257881b47b0955f67c5e23961338c934e5fdbbabfe44ad9330eb09",
).chmod(0o755)
config = Path("/config")
shutil.copyfile(config / "server.properties", data / "server.properties")
(data / "server-icon.png").write_bytes(
    base64.b64decode((config / "icon.png.b64").read_bytes())
)
# Vanilla owns the live list after first boot. Never discard dashboard approvals.
if not (data / "whitelist.json").exists():
    shutil.copyfile(config / "whitelist.json", data / "whitelist.json")
(data / "eula.txt").write_text("eula=true\n")
