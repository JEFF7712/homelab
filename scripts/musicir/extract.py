"""Per-beat audio features for corpus songs, run inside the musicir lab pod
(gitops/media/musicir-lab.yaml), which has the song-timeline image: demucs
weights, librosa, the library at /media and timelines at /data/timelines.

    kubectl -n media cp scripts/musicir/extract.py <pod>:/tmp/extract.py
    kubectl -n media cp scripts/musicir/corpus.json <pod>:/tmp/corpus.json
    kubectl -n media exec <pod> -- python /tmp/extract.py /tmp/corpus.json /data/research

Writes <out>/<sha>.features.npz per song: one row per beat of the song's
timeline, for the mix and each demucs stem, with <out>/<sha>.manifest.json
recording the audio, timeline and extractor it came from (a mismatch
re-extracts). The stems are deleted. Event streams come from the
song-timeline service (GET /events), not from here. The representation
layers that read the features (scripts/musicir/layers.py) need numpy only.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, "/app")

# isort: off
import natten_compat  # noqa: F401 - allin1 imports the old NATTEN names
from allin1.demix import demix

# isort: on
import itertools

import librosa
import numpy as np
import soundfile

LIBRARY = Path("/media/music")
TIMELINES = Path("/data/timelines")
STEMS = ("drums", "bass", "vocals", "other")
SR = 22050
HOP = 512


def timeline_for(relative: str) -> dict:
    name = hashlib.sha256(relative.encode()).hexdigest()[:32]
    return json.loads((TIMELINES / f"{name}.v2.json").read_text())


def beat_frames(beats: list[float], duration: float) -> np.ndarray:
    """Frame index of each beat's start, plus the end of the song."""
    edges = [*beats, duration]
    return librosa.time_to_frames(np.array(edges), sr=SR, hop_length=HOP)


def per_beat(values: np.ndarray, frames: np.ndarray, how=np.mean) -> np.ndarray:
    """Aggregate a (features, frames) matrix into one column per beat."""
    values = np.atleast_2d(values)
    out = np.zeros((values.shape[0], len(frames) - 1), dtype=np.float32)
    for i, (a, b) in enumerate(itertools.pairwise(frames)):
        b = max(b, a + 1)
        chunk = values[:, a:b]
        if chunk.shape[1]:
            out[:, i] = how(chunk, axis=1)
    return out


def features(
    stems: dict[str, np.ndarray], stereo_mix: np.ndarray, frames: np.ndarray
) -> dict:
    found: dict[str, np.ndarray] = {}
    mix = sum(stems.values())
    voices = {**stems, "mix": mix}
    for name, audio in voices.items():
        rms = librosa.feature.rms(y=audio, hop_length=HOP)[0]
        found[f"{name}_rms_db"] = per_beat(librosa.amplitude_to_db(rms + 1e-6), frames)[
            0
        ]
        onset = librosa.onset.onset_strength(y=audio, sr=SR, hop_length=HOP)
        found[f"{name}_onset"] = per_beat(onset, frames)[0]
        # Onsets per beat: how busy the part is, not how loud.
        peaks = librosa.onset.onset_detect(onset_envelope=onset, sr=SR, hop_length=HOP)
        counts = np.zeros_like(onset)
        counts[peaks] = 1
        found[f"{name}_onsets_per_beat"] = per_beat(counts, frames, np.sum)[0]
        if name in ("vocals", "other", "mix", "bass"):
            centroid = librosa.feature.spectral_centroid(y=audio, sr=SR, hop_length=HOP)
            found[f"{name}_centroid_hz"] = per_beat(centroid, frames, np.median)[0]
        if name in ("other", "mix"):
            flat = librosa.feature.spectral_flatness(y=audio, hop_length=HOP)
            found[f"{name}_flatness"] = per_beat(flat, frames)[0]
    # Harmony without drums: chroma of everything pitched.
    pitched = stems["bass"] + stems["vocals"] + stems["other"]
    chroma = librosa.feature.chroma_cqt(y=pitched, sr=SR, hop_length=HOP)
    found["chroma"] = per_beat(chroma, frames)
    mfcc = librosa.feature.mfcc(y=mix, sr=SR, n_mfcc=13, hop_length=HOP)
    found["mfcc"] = per_beat(mfcc, frames)
    # Vocal pitch: median f0 per beat where voiced (NaN otherwise).
    f0, voiced, _ = librosa.pyin(
        stems["vocals"], fmin=65, fmax=1000, sr=SR, hop_length=HOP, frame_length=2048
    )
    found["vocals_f0_hz"] = _voiced_median(np.where(voiced, f0, np.nan), frames)
    # Stereo width: side over mid energy of the mix.
    mid = (stereo_mix[0] + stereo_mix[1]) / 2
    side = (stereo_mix[0] - stereo_mix[1]) / 2
    mid_rms = librosa.feature.rms(y=mid, hop_length=HOP)[0]
    side_rms = librosa.feature.rms(y=side, hop_length=HOP)[0]
    found["mix_width"] = per_beat(side_rms / (mid_rms + 1e-6), frames)[0]
    return found


def _voiced_median(f0: np.ndarray, frames: np.ndarray) -> np.ndarray:
    out = np.zeros(len(frames) - 1, dtype=np.float32)
    for i, (a, b) in enumerate(itertools.pairwise(frames)):
        chunk = f0[a : max(b, a + 1)]
        chunk = chunk[np.isfinite(chunk)]
        out[i] = float(np.median(chunk)) if chunk.size else 0.0
    return out


def manifest(relative: str, timeline: dict[str, Any]) -> dict[str, str]:
    """What a song's features were made from. Extraction reruns when any of
    it changes: new audio at the same path, a re-analysed timeline, or an
    edited extractor (its source, constants included, is hashed)."""
    audio = hashlib.sha256()
    with (LIBRARY / relative).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            audio.update(block)
    return {
        "path": relative,
        "audio_sha256": audio.hexdigest(),
        "timeline_sha256": hashlib.sha256(
            json.dumps(timeline, sort_keys=True).encode()
        ).hexdigest(),
        "extractor_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }


def main(corpus_path: str, out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    work = Path("/tmp/musicir")
    for song in json.loads(Path(corpus_path).read_text()):
        relative = song["path"]
        key = hashlib.sha256(relative.encode()).hexdigest()[:32]
        target = out / f"{key}.features.npz"
        record = out / f"{key}.manifest.json"
        timeline = timeline_for(relative)
        wanted = manifest(relative, timeline)
        try:
            current = json.loads(record.read_text())
        except (OSError, ValueError):
            current = None
        if target.exists() and current == wanted:
            print("skip", song["title"], flush=True)
            continue
        began = time.monotonic()
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        try:
            stem_dir = demix([LIBRARY / relative], work, "cuda")[0]
            stems, stereo = {}, None
            for name in STEMS:
                data, rate = soundfile.read(stem_dir / f"{name}.wav", always_2d=True)
                data = data.T.astype(np.float32)
                data = librosa.resample(data, orig_sr=rate, target_sr=SR)
                stereo = data if stereo is None else stereo + data
                stems[name] = data.mean(axis=0)
            frames = beat_frames(timeline["beats"], timeline["duration"])
            found = features(stems, stereo, frames)
            np.savez_compressed(
                target,
                beats=np.array(timeline["beats"], dtype=np.float32),
                **{k: v.astype(np.float16) for k, v in found.items()},
            )
            record.write_text(json.dumps(wanted, indent=2))
            print(
                f"done {song['title']} in {time.monotonic() - began:.0f} s", flush=True
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
