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
ONSET_SR = 22050
ONSET_HOP = ONSET_SR // timeline.ENVELOPE_FPS
ONSET_MELS = 40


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


def onset_envelope(path: Path) -> tuple[list[float], float]:
    """Half-wave rectified change in log mel energy at ENVELOPE_FPS, and the
    duration in seconds."""
    audio, sr = librosa.load(path, sr=ONSET_SR, mono=True)
    mel = librosa.feature.melspectrogram(
        y=audio, sr=sr, hop_length=ONSET_HOP, n_fft=2048, n_mels=ONSET_MELS
    )
    level = np.log1p(mel.sum(axis=0))
    onsets = np.maximum(0.0, np.diff(level, prepend=level[:1]))
    return onsets.tolist(), len(audio) / sr


def _low_band(stems: Path) -> tuple[np.ndarray, int]:
    drums, sr = soundfile.read(stems / "drums.wav", always_2d=True)
    bass, bass_sr = soundfile.read(stems / "bass.wav", always_2d=True)
    if bass_sr != sr:
        raise ValueError("demucs stems disagree on sample rate")
    length = min(len(drums), len(bass))
    return (drums[:length] + bass[:length]).mean(axis=1), sr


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
        low, sr = _low_band(work / "demix" / "htdemucs" / path.stem)
        onsets, duration = onset_envelope(path)
        beats = [float(t) for t in result.beats]
        return timeline.build(
            path=relative,
            duration=duration,
            bpm=float(result.bpm or 0),
            beats=beats,
            downbeats=[float(t) for t in result.downbeats],
            segments=[
                timeline.Section(float(s.start), float(s.end), str(s.label))
                for s in result.segments
            ],
            beat_energy=beat_energy(low, sr, beats, float(result.bpm or 0)),
            onsets=onsets,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
