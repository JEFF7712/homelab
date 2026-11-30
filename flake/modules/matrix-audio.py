"""Bounded fireworks sound receiver for the NAS PulseAudio bedroom output.

Every cue is mixed here into one persistent pacat stream, so overlapping
bursts sum sample-accurately instead of racing separate PulseAudio streams,
a limiter keeps dense finales from clipping, and sustained cues (fountains,
willows) loop their recording for as long as the panel shows them.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import signal
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

RATE = 48000
KINDS = ("launch", "boom", "crackle", "fizz", "salute")
# Kinds whose events may carry `seconds`, looped to that length.
SUSTAINED = ("fizz",)
MAX_SECONDS = 12.0
MAX_VOICES = 32
BLOCK = RATE // 100  # 10 ms of mono frames per stream write
VOICE_GAIN = 0.5
CROSSFADE = RATE * 3 // 10
ATTACK = RATE * 3 // 10
RELEASE = RATE * 6 // 10
STEAL_FADE = RATE // 100
LIMIT = 0.8  # block peak the limiter holds the mix to
KNEE = 0.8  # soft clip starts here and approaches CEILING
CEILING = 0.98
# Limiter recovery per block: a 250 ms time constant.
RECOVERY = 1 - math.exp(-BLOCK / (0.25 * RATE))
# The smallest Linux pipe buffer (one page, 43 ms) keeps blocking writes close
# to the speaker clock instead of queueing most of a second of audio.
PIPE_BYTES = 4096
LEASE = 0.8
APP = "Matrix Fireworks"


def number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)  # type: ignore[arg-type]


class Session:
    def __init__(self) -> None:
        self.session = ""
        self.retired: list[str] = []
        self.sequence = -1
        self.last_seen = -math.inf
        self.active = False
        self.volume = 0.0
        self.received = 0
        self.rejected = 0

    def receive(self, data: bytes, now: float, wall: float) -> list[dict[str, Any]]:
        try:
            value = json.loads(data)
            session, seq = value["session"], value["seq"]
            volume, sent = value["volume"], value["sent_at"]
            events = value["events"]
            valid = (
                isinstance(session, str)
                and 1 <= len(session) <= 64
                and isinstance(seq, int)
                and not isinstance(seq, bool)
                and seq >= 0
                and type(value["active"]) is bool
                and number(volume)
                and 0 <= volume <= 1
                and number(sent)
                and abs(wall - sent) <= 2
                and isinstance(events, list)
                and len(events) <= 16
            )
            if not valid:
                raise ValueError("invalid packet")
            for event in events:
                strength = event["strength"]
                seconds = event.get("seconds")
                if (
                    event["kind"] not in KINDS
                    or not number(strength)
                    or not 0 <= strength <= 1
                    or (
                        seconds is not None
                        and (
                            event["kind"] not in SUSTAINED
                            or not number(seconds)
                            or not 0 < seconds <= MAX_SECONDS
                        )
                    )
                ):
                    raise ValueError("invalid event")
            if session in self.retired or (
                session == self.session and seq <= self.sequence
            ):
                raise ValueError("old session or sequence")
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError,
            RecursionError,
        ):
            self.rejected += 1
            return []
        if session != self.session:
            if self.session:
                self.retired = (self.retired + [self.session])[-16:]
            self.session = session
        self.sequence = seq
        self.last_seen = now
        self.active = value["active"]
        self.volume = float(volume)
        self.received += 1
        return events if self.active else []

    def enabled(self, now: float) -> bool:
        return self.active and self.volume > 0 and now - self.last_seen < LEASE


class SpeakerMonitor:
    def __init__(self, mac: str) -> None:
        self.mac = mac.replace(":", "_").lower()
        self.sink: str | None = None
        self.busy = True
        self.error: str | None = None
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                sinks = json.loads(
                    subprocess.check_output(
                        ["pactl", "--format=json", "list", "sinks"],
                        timeout=1,
                        stderr=subprocess.DEVNULL,
                    )
                )
                inputs = json.loads(
                    subprocess.check_output(
                        ["pactl", "--format=json", "list", "sink-inputs"],
                        timeout=1,
                        stderr=subprocess.DEVNULL,
                    )
                )
                sink = next(
                    (
                        s
                        for s in sinks
                        if s["name"].startswith("bluez_output.")
                        and self.mac in s["name"].lower()
                    ),
                    None,
                )
                self.sink = sink["name"] if sink else None
                self.busy = (
                    any(
                        s.get("sink") == sink["index"]
                        and not s.get("corked", False)
                        and s.get("properties", {}).get("application.name") != APP
                        for s in inputs
                    )
                    if sink
                    else True
                )
                self.error = None
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                subprocess.SubprocessError,
            ) as error:
                self.sink = None
                self.busy = True
                self.error = type(error).__name__
            self.stop.wait(0.5)


class Library:
    """The verified recordings, decoded once to float samples."""

    def __init__(self, directory: Path) -> None:
        manifest_data = (directory / "manifest.json").read_bytes()
        manifest = json.loads(manifest_data)
        if (
            manifest["version"] != 1
            or manifest["rate"] != RATE
            or manifest["format"] != "s16le"
            or manifest["channels"] != 1
            or set(manifest["samples"]) != set(KINDS)
        ):
            raise ValueError("unsupported recorded sound library")
        self.files: dict[str, list[str]] = {}
        self.samples: dict[str, list[np.ndarray]] = {}
        total = 0
        for kind in KINDS:
            names, clips = [], []
            for sample in manifest["samples"][kind]:
                name = sample["file"]
                if Path(name).name != name or not name.endswith(".pcm"):
                    raise ValueError("invalid sample filename")
                data = (directory / name).read_bytes()
                total += len(data)
                if (
                    not RATE // 4 <= sample["frames"] <= RATE * 3
                    or len(data) != sample["frames"] * 2
                    or total > 8 * 1024 * 1024
                    or hashlib.sha256(data).hexdigest() != sample["sha256"]
                ):
                    raise ValueError(f"invalid recorded sample: {name}")
                names.append(name)
                clips.append(np.frombuffer(data, "<i2").astype(np.float32) / 32768)
            if not clips:
                raise ValueError(f"missing recorded samples: {kind}")
            self.files[kind] = names
            self.samples[kind] = clips
        self.library = hashlib.sha256(manifest_data).hexdigest()


class Voice:
    __slots__ = ("kind", "data", "pos", "stolen")

    def __init__(self, kind: str, data: np.ndarray) -> None:
        self.kind = kind
        self.data = data
        self.pos = 0
        self.stolen = False

    @property
    def remaining(self) -> int:
        return len(self.data) - self.pos


class Mixer:
    """Sums every voice into one stream, then limits the result."""

    def __init__(self, library: Library) -> None:
        self.library = library
        self.next_sample = dict.fromkeys(KINDS, 0)
        self.voices: list[Voice] = []
        self.gain = 1.0
        self.lock = threading.Lock()
        self.played = 0
        self.dropped = 0
        self.stops = 0

    def _clip(self, kind: str) -> np.ndarray:
        clips = self.library.samples[kind]
        index = self.next_sample[kind]
        self.next_sample[kind] = index + 1
        return clips[index % len(clips)]

    def _sustain(self, kind: str, seconds: float) -> np.ndarray:
        """Chain rotating clips with equal-power crossfades to `seconds`,
        ramping in and out the way the fountain itself does."""
        frames = int(seconds * RATE)
        first = self._clip(kind)
        if frames <= len(first):
            out = first[:frames].copy()
        else:
            out = np.zeros(frames + RATE * 3, np.float32)
            ramp = np.linspace(0, np.pi / 2, CROSSFADE, dtype=np.float32)
            fade_in, fade_out = np.sin(ramp), np.cos(ramp)
            cursor, clip = 0, first
            while True:
                piece = clip.copy()
                if cursor:
                    piece[:CROSSFADE] *= fade_in
                piece[-CROSSFADE:] *= fade_out
                out[cursor : cursor + len(piece)] += piece
                cursor += len(piece) - CROSSFADE
                if cursor + CROSSFADE >= frames:
                    break
                clip = self._clip(kind)
            out = out[:frames]
        attack = min(ATTACK, frames // 2)
        release = min(RELEASE, frames // 2)
        out[:attack] *= np.linspace(0, 1, attack, dtype=np.float32)
        out[frames - release :] *= np.linspace(1, 0, release, dtype=np.float32)
        return out

    def add(self, event: dict[str, Any], volume: float) -> None:
        kind = event["kind"]
        gain = np.float32(volume * event["strength"] * VOICE_GAIN)
        seconds = event.get("seconds")
        data = (self._sustain(kind, seconds) if seconds else self._clip(kind)) * gain
        with self.lock:
            live = [v for v in self.voices if not v.stolen]
            if len(live) >= MAX_VOICES:
                # Fade out the voice closest to finishing rather than
                # dropping the newest cue, which is the one on screen.
                victim = min(live, key=lambda v: v.remaining)
                tail = victim.data[victim.pos : victim.pos + STEAL_FADE]
                victim.data = tail * np.linspace(1, 0, len(tail), dtype=np.float32)
                victim.pos = 0
                victim.stolen = True
                self.dropped += 1
            self.voices.append(Voice(kind, data))
            self.played += 1

    def render(self, frames: int = BLOCK) -> bytes:
        mix = np.zeros(frames, np.float32)
        with self.lock:
            alive = []
            for voice in self.voices:
                chunk = voice.data[voice.pos : voice.pos + frames]
                mix[: len(chunk)] += chunk
                voice.pos += len(chunk)
                if voice.remaining > 0:
                    alive.append(voice)
            self.voices = alive
        peak = float(np.max(np.abs(mix)))
        target = LIMIT / peak if peak > LIMIT else 1.0
        if target < self.gain:
            gain = target
        else:
            gain = self.gain + (min(target, 1.0) - self.gain) * RECOVERY
        mix *= np.linspace(self.gain, gain, frames, dtype=np.float32)
        self.gain = gain
        over = np.abs(mix) > KNEE
        mix[over] = np.sign(mix[over]) * (
            KNEE
            + (CEILING - KNEE) * np.tanh((np.abs(mix[over]) - KNEE) / (CEILING - KNEE))
        )
        return (np.round(mix * 32767)).astype("<i2").tobytes()

    def clear(self) -> None:
        with self.lock:
            if self.voices:
                self.stops += 1
            self.voices.clear()
            self.gain = 1.0


class Stream:
    """One pacat process fed by the mixer while a sink is wanted."""

    def __init__(self, mixer: Mixer) -> None:
        self.mixer = mixer
        self.sink: str | None = None
        self.current: str | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.opened = 0
        self.failed = 0

    @property
    def streaming(self) -> bool:
        process = self.process
        return process is not None and process.poll() is None

    def want(self, sink: str | None) -> None:
        """Called from the receive loop; kills a stream that must stop so a
        blocked write returns at once."""
        with self.lock:
            self.sink = sink
            if sink != self.current and self.process and self.process.poll() is None:
                self.process.kill()

    def _open(self, sink: str) -> None:
        try:
            process = subprocess.Popen(
                [
                    "pacat",
                    "--playback",
                    "--raw",
                    f"--rate={RATE}",
                    "--channels=1",
                    "--format=s16le",
                    f"--device={sink}",
                    f"--client-name={APP}",
                    f"--stream-name={APP}",
                    "--latency-msec=40",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=None,
                bufsize=0,
            )
        except OSError:
            self.failed += 1
            self.stop.wait(1)
            return
        assert process.stdin
        try:
            fcntl.fcntl(process.stdin.fileno(), fcntl.F_SETPIPE_SZ, PIPE_BYTES)
        except OSError:
            pass
        with self.lock:
            self.process, self.current = process, sink
            if self.sink != sink:
                process.kill()
        self.opened += 1

    def _close(self) -> None:
        with self.lock:
            process, self.process, self.current = self.process, None, None
        if process:
            if process.poll() is None:
                process.kill()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.failed += 1
            if process.stdin:
                try:
                    process.stdin.close()
                except OSError:
                    pass
        self.mixer.clear()

    def run(self) -> None:
        try:
            while not self.stop.is_set():
                sink = self.sink
                if sink != self.current or not self.process:
                    if self.process:
                        self._close()
                    if sink is None:
                        self.mixer.clear()
                        self.stop.wait(BLOCK / RATE)
                    else:
                        # Cues queued before the stream connects still play.
                        self._open(sink)
                    continue
                process = self.process
                try:
                    assert process and process.stdin
                    # Blocks once the small pipe is full, pacing the mixer
                    # to the speaker clock.
                    process.stdin.write(self.mixer.render())
                except (OSError, ValueError, AssertionError):
                    if self.sink == sink:
                        self.failed += 1
                        self._close()
                        self.stop.wait(0.5)
        finally:
            self._close()


def serve(host: str, port: int, directory: Path, mac: str) -> None:
    session = Session()
    mixer = Mixer(Library(directory))
    stream = Stream(mixer)
    speaker = SpeakerMonitor(mac)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    threading.Thread(target=speaker.run, daemon=True).start()
    output = threading.Thread(target=stream.run, daemon=True)
    output.start()

    class Health(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/health":
                self.send_error(404)
                return
            body = json.dumps(
                dict(
                    active=session.enabled(time.monotonic()),
                    connected=speaker.sink is not None,
                    yielding=speaker.busy,
                    monitor_error=speaker.error,
                    streaming=stream.streaming,
                    streams=stream.opened,
                    received=session.received,
                    rejected=session.rejected,
                    played=mixer.played,
                    dropped=mixer.dropped,
                    failed=stream.failed,
                    voices=len(mixer.voices),
                    stops=mixer.stops,
                    library=mixer.library.library,
                )
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer((host, port), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((host, port))
        sock.settimeout(0.05)
        try:
            while not stop.is_set():
                events = []
                try:
                    data, _ = sock.recvfrom(8193)
                    if len(data) <= 8192:
                        events = session.receive(data, time.monotonic(), time.time())
                except TimeoutError:
                    pass
                playing = (
                    session.enabled(time.monotonic())
                    and not speaker.busy
                    and speaker.sink
                )
                stream.want(speaker.sink if playing else None)
                if playing:
                    for event in events:
                        mixer.add(event, session.volume)
        finally:
            stream.want(None)
            stream.stop.set()
            output.join(timeout=2)
            speaker.stop.set()
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8891)
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--mac", required=True)
    args = parser.parse_args()
    serve(args.host, args.port, args.samples, args.mac)
