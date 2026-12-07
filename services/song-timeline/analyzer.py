"""Analyse one library file into a timeline (timeline.build).

All-In-One (allin1) separates the stems with demucs, then gives beats,
downbeats and labelled segments. The drums and bass stems give each beat's
low-band energy for drop detection, and the mix gives the onset envelope
Home Assistant syncs against. Weights are baked into the image (see the
Dockerfile); nothing is downloaded at runtime.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

# isort: off
import natten_compat  # noqa: F401 - restores the NATTEN names allin1 imports
import allin1
import allin1.models.loaders

# isort: on
import librosa
import numpy as np
import soundfile
import timeline

WEIGHTS = Path(os.environ.get("ALLIN1_WEIGHTS", "/models/allinone"))
MODEL = os.environ.get("ALLIN1_MODEL", "harmonix-all")
ONSET_MELS = 40
STEMS = ("drums", "bass", "other", "vocals")


def _local_checkpoint(repo_id: str, filename: str, **_: Any) -> str:
    """allin1 asks Hugging Face for each fold; serve the baked copy."""
    path = WEIGHTS / filename
    if not path.is_file():
        raise FileNotFoundError(f"missing baked checkpoint {filename} ({repo_id})")
    return str(path)


allin1.models.loaders.hf_hub_download = _local_checkpoint


def beat_energy(
    low: np.ndarray, sr: int, beats: list[float], bpm: float
) -> list[float]:
    """RMS of the low band over each beat; the last beat runs one beat long."""
    if not beats:
        return []
    step = 60.0 / bpm if bpm > 0 else 0.5
    ends = [*beats[1:], beats[-1] + step]
    energy = []
    for start, end in zip(beats, ends, strict=True):
        chunk = low[int(start * sr) : max(int(end * sr), int(start * sr) + 1)]
        energy.append(float(np.sqrt(np.mean(chunk**2))) if chunk.size else 0.0)
    return energy


def onset_envelope(audio: np.ndarray, sr: int) -> list[float]:
    """Half-wave rectified change in log mel energy at ENVELOPE_FPS."""
    mel = librosa.feature.melspectrogram(
        y=audio,
        sr=sr,
        hop_length=sr // timeline.ENVELOPE_FPS,
        n_fft=4096,
        n_mels=ONSET_MELS,
    )
    level = np.log1p(mel.sum(axis=0))
    return np.maximum(0.0, np.diff(level, prepend=level[:1])).tolist()


def stem_levels(tracks: dict[str, np.ndarray], sr: int) -> dict[str, list[float]]:
    """RMS of each stem per 1 / STEM_FPS seconds."""
    hop = sr // timeline.STEM_FPS
    levels = {}
    for name, audio in tracks.items():
        frames = len(audio) // hop
        blocks = audio[: frames * hop].reshape(frames, hop)
        levels[name] = np.sqrt(np.mean(blocks**2, axis=1)).tolist()
    return levels


def onset_strength_at(audio: np.ndarray, sr: int, times: list[float]) -> list[float]:
    """The strongest onset within 40 ms of each time."""
    hop = 512
    envelope = librosa.onset.onset_strength(y=audio, sr=sr, hop_length=hop)
    reach = max(1, round(0.04 * sr / hop))
    strengths = []
    for moment in times:
        centre = round(moment * sr / hop)
        window = envelope[max(0, centre - reach) : centre + reach + 1]
        strengths.append(float(window.max()) if window.size else 0.0)
    return strengths


def read_stems(
    stems: Path,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray], int]:
    """Mono low band (drums and bass), full mix and each stem, from
    demucs' WAV stems.
    The stems, not the source file: libsndfile fails to seek in some FLACs
    ("Internal psf_fseek() failed"), and the stems add up to the mix."""
    tracks = {}
    rates = set()
    for name in STEMS:
        data, sr = soundfile.read(stems / f"{name}.wav", always_2d=True)
        tracks[name] = data.mean(axis=1)
        rates.add(sr)
    if len(rates) != 1:
        raise ValueError("demucs stems disagree on sample rate")
    length = min(len(t) for t in tracks.values())
    tracks = {name: t[:length] for name, t in tracks.items()}
    low = tracks["drums"] + tracks["bass"]
    mix = sum(tracks.values())
    return low, mix, tracks, rates.pop()


def analyze(path: Path, relative: str, work: Path, device: str) -> dict[str, Any]:
    """The timeline for the file at path (relative is its library path)."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    try:
        result = allin1.analyze(
            path,
            model=MODEL,
            device=device,
            demix_dir=work / "demix",
            spec_dir=work / "spec",
            keep_byproducts=True,
            multiprocess=False,
        )
        low, mix, tracks, sr = read_stems(work / "demix" / "htdemucs" / path.stem)
        onsets = onset_envelope(mix.astype(np.float32), sr)
        duration = len(mix) / sr
        beats = [float(t) for t in result.beats]
        bpm = float(result.bpm or 0)
        drums = tracks["drums"].astype(np.float32)
        middles = [(a + b) / 2 for a, b in zip(beats, beats[1:])]
        tempo_beats, tempo_bpm, doubled = timeline.undouble(
            beats,
            bpm,
            onset_strength_at(drums, sr, beats),
            onset_strength_at(drums, sr, middles),
        )
        return timeline.build(
            path=relative,
            duration=duration,
            bpm=bpm,
            beats=beats,
            downbeats=[float(t) for t in result.downbeats],
            segments=[
                timeline.Section(float(s.start), float(s.end), str(s.label))
                for s in result.segments
            ],
            beat_energy=beat_energy(low, sr, beats, bpm),
            onsets=onsets,
            stems=stem_levels(tracks, sr),
            tempo_beats=tempo_beats if doubled else None,
            tempo_bpm=tempo_bpm if doubled else None,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
