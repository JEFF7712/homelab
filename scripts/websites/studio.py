"""Package only Music Director's offline modules for the isolated preview."""

from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "home-assistant/custom_components/music_director"
SITE = ROOT / "gitops/websites/music-studio"
MODULES = ("palette", "rules", "choreo", "sections", "sync")


def package(target: Path) -> None:
    with ZipFile(target, "w") as archive:
        archive.writestr(ZipInfo("director/__init__.py"), b"")
        for module in MODULES:
            name = f"{module}.py"
            archive.writestr(ZipInfo(f"director/{name}"), (SOURCE / name).read_bytes())


if __name__ == "__main__":
    package(SITE / "director.zip")
