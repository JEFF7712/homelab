"""Per-beat audio features for corpus songs, run inside the musicir lab pod
(gitops/media/musicir-lab.yaml), which has the song-timeline image: demucs
weights, librosa, the library at /media and timelines at /data/timelines.

    kubectl -n media cp scripts/musicir/extract.py <pod>:/tmp/extract.py
    kubectl -n media cp scripts/musicir/corpus.json <pod>:/tmp/corpus.json
    kubectl -n media exec <pod> -- python /tmp/extract.py /tmp/corpus.json /data/research

Writes <out>/<sha>.features.npz per song: one row per beat of the song's
timeline, for the mix and each demucs stem, and <out>/<sha>.events.json:
timestamped hits (bass, vocal and other onsets; sung phrases) and dense
signals, and <out>/<sha>.drums.npz: the drums stem's onset envelope and
band flux, which events.py turns into kick, snare and hat hits. Only these are kept; the
stems are deleted. The representation layers that read them
(scripts/musicir/layers.py) need numpy only.
"""

from __future__ import annotations

import base64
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


# Drum bands of the drums stem (Hz), saved as flux for events.py to classify
# onsets with. Band-splitting one stem cannot separate a snare from
# a clap or a tom; strengths say how clear each hit was.
DRUM_BANDS = {"kick": (30, 120), "snare": (200, 3000), "hat": (6000, 11000)}
EVENT_HOP = 256
# Hits weaker than this share of the stream's 95th percentile are dropped.
MIN_STRENGTH = 0.15
# Sung phrases: vocals within PHRASE_DB of their loud level, gaps shorter
# than PHRASE_GAP joined, phrases shorter than PHRASE_MIN dropped.
PHRASE_DB = 20.0
PHRASE_GAP = 0.35
PHRASE_MIN = 0.4
# Full-mix onsets at least this strong are "hit" events.
HIT_STRENGTH = 0.5
# Dense signals for the effect language (fx-*.js): one shared rate, loudness
# from LOUDNESS_FLOOR_DB below the loudest stem up to it, vocal pitch over
# MIDI 36-96 (C2-C7).
SIGNAL_FPS = 100
LOUDNESS_FLOOR_DB = 60.0
PITCH_RANGE = (36.0, 96.0)


def _peaks(envelope: np.ndarray, gap: float) -> list[list[float]]:
    """[time, strength] at the envelope's peaks, strength against its 95th
    percentile (0-1), at least gap seconds apart."""
    scale = float(np.percentile(envelope, 95)) or 1.0
    found = librosa.util.peak_pick(
        envelope,
        pre_max=3,
        post_max=3,
        pre_avg=10,
        post_avg=10,
        delta=0.07 * scale,
        wait=max(1, round(gap * SR / EVENT_HOP)),
    )
    times = librosa.frames_to_time(found, sr=SR, hop_length=EVENT_HOP)
    return [
        [round(float(t), 3), round(min(1.0, float(envelope[i]) / scale), 2)]
        for t, i in zip(times, found, strict=True)
        if envelope[i] / scale >= MIN_STRENGTH
    ]


def events(stems: dict[str, np.ndarray]) -> dict[str, list]:
    """Hits per kind as [seconds, strength 0-1]: drum bands, bass, vocal and
    other onsets, strong full-mix onsets (hit), sung phrase starts and ends."""
    found: dict[str, list] = {}
    for name, key in (("bass", "bass"), ("vocals", "vocal"), ("other", "other")):
        onset = librosa.onset.onset_strength(y=stems[name], sr=SR, hop_length=EVENT_HOP)
        found[key] = _peaks(onset, 0.08)
    mix = sum(stems.values())
    onset = librosa.onset.onset_strength(y=mix, sr=SR, hop_length=EVENT_HOP)
    found["hit"] = [e for e in _peaks(onset, 0.15) if e[1] >= HIT_STRENGTH]
    rms = librosa.feature.rms(y=stems["vocals"], hop_length=EVENT_HOP)[0]
    level = librosa.amplitude_to_db(rms + 1e-6)
    sung = level > np.percentile(level, 90) - PHRASE_DB
    times = librosa.frames_to_time(np.arange(len(sung)), sr=SR, hop_length=EVENT_HOP)
    spans: list[list[float]] = []
    start = None
    for t, on in zip(times, sung, strict=True):
        if on and start is None:
            start = float(t)
        elif not on and start is not None:
            if spans and start - spans[-1][1] < PHRASE_GAP:
                spans[-1][1] = float(t)
            else:
                spans.append([start, float(t)])
            start = None
    spans = [span for span in spans if span[1] - span[0] >= PHRASE_MIN]
    peak = float(np.percentile(level, 99))
    found["phrase"], found["phrase_end"] = [], []
    for a, b in spans:
        inside = level[(times >= a) & (times < b)]
        loud = round(float(np.clip(1 + (inside.mean() - peak) / PHRASE_DB, 0, 1)), 2)
        found["phrase"].append([round(a, 3), loud])
        found["phrase_end"].append([round(b, 3), loud])
    return found


def _drum_bands(drums: np.ndarray) -> dict[str, np.ndarray]:
    """Spectral flux of each drum band of the drums stem, per EVENT_HOP frame."""
    spectrum = np.abs(librosa.stft(drums, n_fft=1024, hop_length=EVENT_HOP))
    freqs = librosa.fft_frequencies(sr=SR, n_fft=1024)
    log = np.log1p(100 * spectrum)
    flux = {}
    for name, (low, high) in DRUM_BANDS.items():
        band = log[(freqs >= low) & (freqs < high)]
        flux[name] = np.maximum(0.0, np.diff(band, axis=1, prepend=band[:, :1])).sum(
            axis=0
        )
    return flux


def _at_fps(values: np.ndarray) -> np.ndarray:
    """Frames at EVENT_HOP resampled onto the SIGNAL_FPS grid."""
    source = librosa.frames_to_time(np.arange(len(values)), sr=SR, hop_length=EVENT_HOP)
    grid = np.arange(0, source[-1], 1 / SIGNAL_FPS)
    return np.interp(grid, source, values)


def _bytes(values: np.ndarray) -> str:
    return base64.b64encode(
        np.clip(np.round(values), 0, 255).astype(np.uint8).tobytes()
    ).decode()


def signals(stems: dict[str, np.ndarray]) -> dict[str, Any]:
    """Dense envelopes at SIGNAL_FPS as base64 uint8. Stem loudness shares one
    scale (dB above LOUDNESS_FLOOR_DB below the loudest stem's 99th
    percentile), so stems compare; drum bands and brightness are each scaled
    to their own 99th percentile; vocals.pitch maps MIDI PITCH_RANGE to
    1-255 with 0 when unvoiced."""
    found: dict[str, Any] = {"fps": SIGNAL_FPS}
    levels = {
        name: librosa.amplitude_to_db(
            librosa.feature.rms(y=audio, hop_length=EVENT_HOP)[0] + 1e-6
        )
        for name, audio in stems.items()
    }
    top = max(float(np.percentile(v, 99)) for v in levels.values())
    for name, level in levels.items():
        found[name] = _bytes(
            _at_fps((level - top + LOUDNESS_FLOOR_DB) / LOUDNESS_FLOOR_DB * 255)
        )
    for name, flux in _drum_bands(stems["drums"]).items():
        band = {"kick": "drums.low", "snare": "drums.mid", "hat": "drums.high"}[name]
        smooth = np.convolve(flux, np.ones(4) / 4, mode="same")
        found[band] = _bytes(_at_fps(smooth / (np.percentile(smooth, 99) or 1) * 255))
    bright = librosa.feature.spectral_centroid(
        y=stems["other"], sr=SR, hop_length=EVENT_HOP
    )[0]
    found["other.bright"] = _bytes(
        _at_fps(bright / (np.percentile(bright, 99) or 1) * 255)
    )
    f0, voiced, _ = librosa.pyin(
        stems["vocals"],
        fmin=65,
        fmax=1000,
        sr=SR,
        hop_length=EVENT_HOP,
        frame_length=2048,
    )
    low, high = PITCH_RANGE
    midi = librosa.hz_to_midi(np.where(voiced, f0, np.nan))
    scaled = np.where(
        np.isfinite(midi), 1 + (np.clip(midi, low, high) - low) / (high - low) * 254, 0
    )
    # Unvoiced frames stay 0 after resampling: take the nearest frame.
    source = librosa.frames_to_time(np.arange(len(scaled)), sr=SR, hop_length=EVENT_HOP)
    grid = np.arange(0, source[-1], 1 / SIGNAL_FPS)
    nearest = np.clip(np.searchsorted(source, grid), 0, len(scaled) - 1)
    found["vocals.pitch"] = _bytes(scaled[nearest])
    return found


def _voiced_median(f0: np.ndarray, frames: np.ndarray) -> np.ndarray:
    out = np.zeros(len(frames) - 1, dtype=np.float32)
    for i, (a, b) in enumerate(itertools.pairwise(frames)):
        chunk = f0[a : max(b, a + 1)]
        chunk = chunk[np.isfinite(chunk)]
        out[i] = float(np.median(chunk)) if chunk.size else 0.0
    return out


def main(corpus_path: str, out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    work = Path("/tmp/musicir")
    for song in json.loads(Path(corpus_path).read_text()):
        relative = song["path"]
        key = hashlib.sha256(relative.encode()).hexdigest()[:32]
        target = out / f"{key}.features.npz"
        hits = out / f"{key}.events.json"
        if target.exists() and hits.exists() and (out / f"{key}.drums.npz").exists():
            print("skip", song["title"], flush=True)
            continue
        began = time.monotonic()
        timeline = timeline_for(relative)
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
            if not target.exists():
                frames = beat_frames(timeline["beats"], timeline["duration"])
                found = features(stems, stereo, frames)
                np.savez_compressed(
                    target,
                    beats=np.array(timeline["beats"], dtype=np.float32),
                    **{k: v.astype(np.float16) for k, v in found.items()},
                )
            bands = _drum_bands(stems["drums"])
            onset = librosa.onset.onset_strength(
                y=stems["drums"], sr=SR, hop_length=EVENT_HOP
            )
            np.savez_compressed(
                out / f"{key}.drums.npz",
                fps=np.float32(SR / EVENT_HOP),
                onset=onset.astype(np.float16),
                **{name: flux.astype(np.float16) for name, flux in bands.items()},
            )
            hits.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "duration": timeline["duration"],
                        "events": events(stems),
                        "signals": signals(stems),
                    }
                )
            )
            print(
                f"done {song['title']} in {time.monotonic() - began:.0f} s", flush=True
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
