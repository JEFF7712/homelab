"""Analyse one library file into a timeline (timeline.build).

All-In-One (allin1) separates the stems with demucs, then gives beats,
downbeats and labelled segments. The event streams add a six-stem pass
(guitar, piano and the rest: htdemucs_6s, or BS-RoFormer SW for the rich
tier), DrumSep on the drums stem (separate.py) and basic-pitch note
transcription. The drums and bass stems give each beat's
low-band energy for drop detection, and the mix gives the onset envelope
Home Assistant syncs against. Weights are baked into the image (see the
Dockerfile); nothing is downloaded at runtime.
"""

from __future__ import annotations

import base64
import gc
import os
import shutil
from pathlib import Path
from typing import Any

# isort: off
import natten_compat  # noqa: F401 - restores the NATTEN names allin1 imports
import allin1
import allin1.models.loaders
from allin1.demix import demix

# isort: on
import eventstreams
import librosa
import numpy as np
import separate
import soundfile
import timeline
import torch
from demucs.apply import apply_model
from demucs.audio import AudioFile
from demucs.pretrained import get_model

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


# Event streams (eventstreams.py): envelopes at EVENT_SR / EVENT_HOP frames
# a second, signals resampled to SIGNAL_FPS as uint8. Loudness signals share
# one scale (LOUDNESS_FLOOR_DB below the loudest stem's 99th percentile up to
# it), so stems compare; pitch signals use eventstreams.pitch_scale.
EVENT_SR = 22050
EVENT_HOP = 256
DRUM_BANDS = {"kick": (30, 120), "snare": (200, 3000), "hat": (6000, 11000)}
SIGNAL_FPS = 100
LOUDNESS_FLOOR_DB = 60.0
# Onsets of bass, vocals and other weaker than this share of the stream's
# 95th percentile are dropped; full-mix onsets this strong are "hit".
MIN_STRENGTH = 0.15
HIT_STRENGTH = 0.5


# The six-stem pass: htdemucs_6s, or BS-RoFormer SW for rich songs (about
# 1.2x the song's length on the T600, against 0.1x), adds guitar and piano;
# its "other" is published as remainder, so the four-stem names keep their
# meaning. DrumSep splits the four-stem drums at DRUM_OVERLAP (half its
# default: 0.25x the song's length, and on the 2026-12 corpus a clean
# backbeat). basic-pitch (ONNX, CPU) transcribes the melodic stems, capped
# at the container's two CPUs.
SIX_STEMS = (("guitar", "guitar"), ("piano", "piano"), ("remainder", "other"))
TRANSCRIBED = (("bass", True), ("guitar", False), ("piano", False), ("other", False))
TRANSCRIBE_THREADS = 2
DRUM_OVERLAP = 2
_models: dict[str, Any] = {}


def _mono_at_event_rate(audio: np.ndarray, rate: int) -> np.ndarray:
    return librosa.resample(
        np.asarray(audio, dtype=np.float32).mean(0), orig_sr=rate, target_sr=EVENT_SR
    )


def _release(device: str) -> None:
    gc.collect()
    if device != "cpu":
        torch.cuda.empty_cache()


def six_stems(path: Path, device: str, rich: bool = False) -> dict[str, np.ndarray]:
    """guitar, piano and remainder as mono at EVENT_SR."""
    if rich:
        roformer = separate.Separator.roformer(device)
        mix = AudioFile(path).read(
            streams=0, samplerate=separate.SAMPLE_RATE, channels=2
        )
        found = roformer(mix.numpy(), keep=tuple(source for _, source in SIX_STEMS))
        del roformer, mix
        _release(device)
        return {
            label: _mono_at_event_rate(found[source], separate.SAMPLE_RATE)
            for label, source in SIX_STEMS
        }
    model = get_model("htdemucs_6s").eval()
    wav = AudioFile(path).read(
        streams=0, samplerate=model.samplerate, channels=model.audio_channels
    )
    ref = wav.mean(0)
    wav = (wav - ref.mean()) / (ref.std() + 1e-8)
    with torch.no_grad():
        out = apply_model(
            model, wav[None], device=device, split=True, overlap=0.25, progress=False
        )[0]
    mono = (out * (ref.std() + 1e-8) + ref.mean()).mean(1)
    del out, wav
    named = dict(zip(model.sources, mono, strict=True))
    found = {
        label: librosa.resample(
            named[source].cpu().numpy().astype(np.float32),
            orig_sr=model.samplerate,
            target_sr=EVENT_SR,
        )
        for label, source in SIX_STEMS
    }
    del model, named, mono
    _release(device)
    return found


def drum_pieces(stems: Path, device: str) -> dict[str, np.ndarray]:
    """DrumSep's pieces of demucs' stereo drums stem, mono at EVENT_SR, keyed
    by their event names (eventstreams.DRUM_PIECES)."""
    drums, rate = soundfile.read(stems / "drums.wav", always_2d=True, dtype="float32")
    if rate != separate.SAMPLE_RATE:
        drums = librosa.resample(
            drums.T, orig_sr=rate, target_sr=separate.SAMPLE_RATE
        ).T
    drumsep = separate.Separator.drumsep(device, overlap=DRUM_OVERLAP)
    found = drumsep(drums.T)
    del drumsep, drums
    _release(device)
    return {
        eventstreams.DRUM_PIECES[name]: _mono_at_event_rate(audio, separate.SAMPLE_RATE)
        for name, audio in found.items()
    }


def transcribe(audio: np.ndarray, work: Path) -> list[eventstreams.Note]:
    """basic-pitch notes (start, end, MIDI pitch, amplitude) of a mono stem
    at EVENT_SR (basic-pitch's own rate, so it does not resample)."""
    if "pitch" not in _models:
        import basic_pitch
        import onnxruntime
        from basic_pitch.inference import Model

        onnx = Path(basic_pitch.__file__).parent / "saved_models/icassp_2022/nmp.onnx"
        model = Model(onnx)
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = TRANSCRIBE_THREADS
        options.inter_op_num_threads = 1
        model.model = onnxruntime.InferenceSession(
            str(onnx), options, providers=["CPUExecutionProvider"]
        )
        _models["pitch"] = model
    from basic_pitch.inference import predict

    target = work / "transcribe.wav"
    soundfile.write(target, audio, EVENT_SR)
    _, _, notes = predict(
        target,
        _models["pitch"],
        onset_threshold=0.5,
        frame_threshold=0.3,
        minimum_note_length=58,
    )
    target.unlink(missing_ok=True)
    return sorted(
        (float(a), float(b), int(pitch), float(amp)) for a, b, pitch, amp, _ in notes
    )


def _db(audio: np.ndarray) -> np.ndarray:
    return librosa.amplitude_to_db(
        librosa.feature.rms(y=audio, hop_length=EVENT_HOP)[0] + 1e-6
    )


def _frames_per_second() -> float:
    return EVENT_SR / EVENT_HOP


def _onsets(envelope: np.ndarray, gap: float) -> list[list[float]]:
    """[seconds, strength] at an onset envelope's peaks, at least gap apart."""
    scale = float(np.percentile(envelope, 95)) or 1.0
    found = librosa.util.peak_pick(
        envelope,
        pre_max=3,
        post_max=3,
        pre_avg=10,
        post_avg=10,
        delta=0.07 * scale,
        wait=max(1, round(gap * _frames_per_second())),
    )
    return [
        [float(i) / _frames_per_second(), min(1.0, float(envelope[i]) / scale)]
        for i in found
        if envelope[i] / scale >= MIN_STRENGTH
    ]


def _at_signal_fps(values: np.ndarray) -> np.ndarray:
    source = np.arange(len(values)) / _frames_per_second()
    return np.interp(np.arange(0, source[-1], 1 / SIGNAL_FPS), source, values)


def _uint8(values: np.ndarray) -> str:
    clipped = np.clip(np.round(values), 0, 255).astype(np.uint8)
    return base64.b64encode(clipped.tobytes()).decode()


def event_streams(
    tracks: dict[str, np.ndarray],
    sr: int,
    song: dict[str, Any],
    six: dict[str, np.ndarray],
    work: Path,
    pieces: dict[str, np.ndarray] | None = None,
    rich: bool = False,
) -> dict[str, Any]:
    """The events file (eventstreams.document) for a song's four demucs
    stems, its six-stem extras (six_stems), its drum pieces (drum_pieces;
    without them the band labels of drum_hits) and its timeline. Empties
    tracks."""
    # Popped as they are resampled: the full-rate stems of a nine-minute song
    # held to the end pushed the worker to 5.2 of its 6 GiB (lab, Runaway).
    stems = {
        name: librosa.resample(
            np.asarray(tracks.pop(name), dtype=np.float32),
            orig_sr=sr,
            target_sr=EVENT_SR,
        )
        for name in list(tracks)
    }
    fps = _frames_per_second()
    spectrum = np.abs(librosa.stft(stems["drums"], n_fft=1024, hop_length=EVENT_HOP))
    freqs = librosa.fft_frequencies(sr=EVENT_SR, n_fft=1024)
    log = np.log1p(100 * spectrum)
    bands = {}
    for name, (low, high) in DRUM_BANDS.items():
        band = log[(freqs >= low) & (freqs < high)]
        bands[name] = np.maximum(0.0, np.diff(band, axis=1, prepend=band[:, :1])).sum(
            axis=0
        )
    drum_onset = librosa.onset.onset_strength(
        y=stems["drums"], sr=EVENT_SR, hop_length=EVENT_HOP
    )
    events = eventstreams.drum_hits(drum_onset, bands, fps)
    drums_db = _db(stems["drums"])
    piece_levels = {}
    for name, audio in (pieces or {}).items():
        piece_levels[name] = _db(audio)
        events[name] = eventstreams.stem_hits(
            librosa.onset.onset_strength(y=audio, sr=EVENT_SR, hop_length=EVENT_HOP),
            eventstreams.audible(piece_levels[name], drums_db),
            fps,
        )
    for name, key in (("bass", "bass"), ("vocals", "vocal"), ("other", "other")):
        events[key] = _onsets(
            librosa.onset.onset_strength(
                y=stems[name], sr=EVENT_SR, hop_length=EVENT_HOP
            ),
            0.08,
        )
    mix = sum(stems.values())
    mix_onset = librosa.onset.onset_strength(y=mix, sr=EVENT_SR, hop_length=EVENT_HOP)
    events["hit"] = [e for e in _onsets(mix_onset, 0.15) if e[1] >= HIT_STRENGTH]
    mix_db = _db(mix)
    vocal_db = _db(stems["vocals"])
    events["phrase"], events["phrase_end"] = eventstreams.phrases(vocal_db, mix_db, fps)
    events.update(eventstreams.structure(song, mix_db, fps))

    signals: dict[str, Any] = {"fps": SIGNAL_FPS}
    levels = {name: _db(audio) for name, audio in stems.items()}
    # The scale's top comes from the four stems, so their signals do not
    # move with the six-stem extras.
    top = max(float(np.percentile(v, 99)) for v in levels.values())
    for name, audio in six.items():
        levels[name] = _db(audio)
        events[name] = eventstreams.heard(
            _onsets(
                librosa.onset.onset_strength(
                    y=audio, sr=EVENT_SR, hop_length=EVENT_HOP
                ),
                0.08,
            ),
            eventstreams.audible(levels[name], mix_db),
            fps,
        )
    duration = len(mix) / EVENT_SR
    for name, lowest in TRANSCRIBED:
        mask = eventstreams.audible(levels[name], mix_db)
        found = (
            transcribe((stems | six)[name], work)
            if mask.size and mask.mean() >= eventstreams.TRANSCRIBE_MIN
            else []
        )
        notes = eventstreams.heard_notes(found, mask, fps)
        events[f"{name}_note"] = eventstreams.note_starts(notes)
        signals[f"{name}.pitch"] = _uint8(
            eventstreams.pitch_track(notes, duration, SIGNAL_FPS, lowest)
        )
    levels.update({f"drums.{name}": level for name, level in piece_levels.items()})
    for name, level in levels.items():
        signals[name] = _uint8(
            _at_signal_fps((level - top + LOUDNESS_FLOOR_DB) / LOUDNESS_FLOOR_DB * 255)
        )
    for name, label in (
        ("kick", "drums.low"),
        ("snare", "drums.mid"),
        ("hat", "drums.high"),
    ):
        smooth = np.convolve(bands[name], np.ones(4) / 4, mode="same")
        signals[label] = _uint8(
            _at_signal_fps(smooth / (np.percentile(smooth, 99) or 1) * 255)
        )
    bright = librosa.feature.spectral_centroid(
        y=stems["other"], sr=EVENT_SR, hop_length=EVENT_HOP
    )[0]
    signals["other.bright"] = _uint8(
        _at_signal_fps(bright / (np.percentile(bright, 99) or 1) * 255)
    )
    f0, voiced, _ = librosa.pyin(
        stems["vocals"],
        fmin=65,
        fmax=1000,
        sr=EVENT_SR,
        hop_length=EVENT_HOP,
        frame_length=2048,
    )
    scaled = eventstreams.pitch_scale(librosa.hz_to_midi(np.where(voiced, f0, np.nan)))
    # Nearest frame, so unvoiced stays 0 rather than blending with a note.
    source = np.arange(len(scaled)) / fps
    grid = np.arange(0, source[-1], 1 / SIGNAL_FPS)
    signals["vocals.pitch"] = _uint8(
        scaled[np.clip(np.searchsorted(source, grid), 0, len(scaled) - 1)]
    )
    separation = {"six": eventstreams.RICH_SIX if rich else eventstreams.BASE_SIX}
    if pieces:
        separation["drums"] = eventstreams.DRUMS
    return eventstreams.document(song["duration"], events, signals, separation)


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
        data, sr = soundfile.read(
            stems / f"{name}.wav", always_2d=True, dtype="float32"
        )
        tracks[name] = data.mean(axis=1)
        rates.add(sr)
    if len(rates) != 1:
        raise ValueError("demucs stems disagree on sample rate")
    length = min(len(t) for t in tracks.values())
    tracks = {name: t[:length] for name, t in tracks.items()}
    low = tracks["drums"] + tracks["bass"]
    mix = sum(tracks.values())
    return low, mix, tracks, rates.pop()


def analyze(
    path: Path,
    relative: str,
    work: Path,
    device: str,
    known: dict[str, Any] | None = None,
    rich: bool = False,
) -> dict[str, Any]:
    """{"timeline", "events"} for the file at path (relative is its library
    path). With a known timeline (an events backfill) only the separations
    run. rich uses the rich tier's six-stem separation."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    try:
        # The six-stem pass first, while nothing else is held: its full-length
        # output (about 1 GiB for a nine-minute song) stacked on All-In-One's
        # peak reached the worker's 6 GiB limit. Only three mono stems stay.
        six = six_stems(path, device, rich)
        if known is not None:
            song = known
            stem_dir = demix([path], work / "demix", device)[0]
        else:
            song = _timeline(path, relative, work, device)
            stem_dir = work / "demix" / "htdemucs" / path.stem
        _release(device)
        pieces = drum_pieces(stem_dir, device)
        _, _, tracks, sr = read_stems(stem_dir)
        return {
            "timeline": None if known is not None else song,
            "events": event_streams(tracks, sr, song, six, work, pieces, rich),
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _timeline(path: Path, relative: str, work: Path, device: str) -> dict[str, Any]:
    """The timeline for the file at path; leaves demucs' stems in work."""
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
