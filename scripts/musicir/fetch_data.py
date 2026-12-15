"""Assemble a document DATA directory for the corpus: each song's v2
timeline, the service's event streams and extracted features (with their
manifest) from the song-timeline volume (read through the server pod), and
its enrichment from enrich.py's output.

    python -m scripts.musicir.fetch_data DATA [ENRICHMENT_DIR]
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from scripts.musicir import sources

CORPUS = Path(__file__).with_name("corpus.json")


def pod_file(path: str) -> bytes | None:
    result = subprocess.run(
        ["kubectl", "-n", "media", "exec", "deploy/song-timeline", "--", "cat", path],
        capture_output=True,
        check=False,
    )
    return result.stdout if result.returncode == 0 else None


def main(argv: list[str]) -> int:
    data = Path(argv[0])
    enrichment = Path(argv[1]) if len(argv) > 1 else None
    data.mkdir(parents=True, exist_ok=True)
    for song in json.loads(CORPUS.read_text()):
        slug = "-".join(sources.normalize(song["title"]).split())
        key = hashlib.sha256(song["path"].encode()).hexdigest()[:32]
        got = []
        for remote, local in (
            (f"/data/timelines/{key}.v2.json", f"{slug}.timeline.json"),
            (f"/data/research/{key}.features.npz", f"{slug}.features.npz"),
            (f"/data/research/{key}.manifest.json", f"{slug}.manifest.json"),
            (f"/data/timelines/{key}.events.v3.json", f"{slug}.service-events.json"),
        ):
            body = pod_file(remote)
            if body:
                (data / local).write_bytes(body)
                got.append(local.split(".")[1])
        if enrichment and (enrichment / f"{slug}.enrichment.json").exists():
            shutil.copy(
                enrichment / f"{slug}.enrichment.json", data / f"{slug}.enrichment.json"
            )
            got.append("enrichment")
        if enrichment and (enrichment / f"{slug}.cover.jpg").exists():
            shutil.copy(enrichment / f"{slug}.cover.jpg", data / f"{slug}.cover.jpg")
            got.append("cover")
        print(f"{song['title']}: {', '.join(got) or 'nothing'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
