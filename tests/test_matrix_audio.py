from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / "flake/modules/matrix-audio.py"
SAMPLES = SCRIPT.with_name("matrix-audio-samples")
spec = importlib.util.spec_from_file_location("matrix_audio", SCRIPT)
assert spec and spec.loader
audio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audio)


def packet(**changes: object) -> bytes:
    value = dict(
        session="test",
        seq=1,
        active=True,
        volume=0.25,
        sent_at=100.0,
        events=[dict(kind="boom", strength=0.7)],
    )
    value.update(changes)
    return json.dumps(value).encode()


class SessionTests(unittest.TestCase):
    def test_events_require_a_fresh_lease_and_stop_on_off_or_mute(self) -> None:
        session = audio.Session()
        self.assertEqual(len(session.receive(packet(), 1, 100)), 1)
        self.assertTrue(session.enabled(1.7))
        self.assertFalse(session.enabled(1.9))
        self.assertEqual(session.receive(packet(seq=2, active=False), 2, 100), [])
        self.assertFalse(session.enabled(2))
        session.receive(packet(seq=3, volume=0), 3, 100)
        self.assertFalse(session.enabled(3))

    def test_bad_stale_or_replayed_packets_do_not_extend_the_lease(self) -> None:
        session = audio.Session()
        fizz = dict(kind="fizz", strength=0.6, seconds=8.0)
        self.assertEqual(session.receive(packet(events=[fizz]), 1, 100), [fizz])
        for value in (
            b"{",
            b"null",
            b"[" * 2000 + b"]" * 2000,
            packet(seq=1),
            packet(sent_at=90),
            packet(volume=math.nan),
            packet(active="yes"),
            packet(events=[dict(kind="arbitrary-file", strength=1)]),
            packet(events=[dict(kind="boom", strength=-1)]),
            packet(seq=True),
            packet(seq=2, events=[None]),
            packet(seq=2, events=[{}]),
            packet(seq=2, events=[dict(kind="boom", strength=1, seconds=2)]),
            packet(seq=2, events=[dict(kind="fizz", strength=1, seconds=0)]),
            packet(seq=2, events=[dict(kind="fizz", strength=1, seconds=13)]),
            packet(seq=2, events=[dict(kind="fizz", strength=1, seconds="8")]),
        ):
            self.assertEqual(session.receive(value, 2, 100), [])
            self.assertFalse(session.enabled(2))
        self.assertEqual(session.rejected, 16)


class LibraryTests(unittest.TestCase):
    def test_shipped_recordings_are_distinct_bounded_pcm_with_silent_edges(
        self,
    ) -> None:
        library = audio.Library(SAMPLES)
        manifest = json.loads((SAMPLES / "manifest.json").read_text())
        sounds = []
        total = 0
        for kind, names in library.files.items():
            self.assertGreaterEqual(len(names), 3)
            for name, clip, entry in zip(
                names, library.samples[kind], manifest["samples"][kind], strict=True
            ):
                data = (SAMPLES / name).read_bytes()
                total += len(data)
                self.assertEqual(len(clip), entry["frames"])
                self.assertGreater(len(clip), audio.RATE // 4)
                self.assertLessEqual(len(clip), audio.RATE * 3)
                self.assertLessEqual(float(np.max(np.abs(clip))), 22938 / 32768)
                self.assertEqual(clip[0], 0)
                self.assertEqual(clip[-1], 0)
                self.assertGreater(float(np.sum(np.abs(clip[:480]))), 1000 / 32768)
                self.assertGreater(float(np.sum(np.abs(clip))), 10000 / 32768)
                self.assertIn(entry["source"], manifest["sources"])
                sounds.append(data)
        self.assertEqual(len(set(sounds)), len(sounds))
        self.assertLessEqual(total, 8 * 1024 * 1024)
        self.assertEqual(
            library.library,
            hashlib.sha256((SAMPLES / "manifest.json").read_bytes()).hexdigest(),
        )

    def test_every_launch_is_a_rocket_whistle_not_a_squeal_or_hiss(self) -> None:
        # The old fuse crops alternated between a squeal above 10 kHz and a
        # broadband hiss, so rotation changed what a launch sounded like.
        library = audio.Library(SAMPLES)
        for name, clip in zip(
            library.files["launch"], library.samples["launch"], strict=True
        ):
            with self.subTest(name=name):
                power = np.abs(np.fft.rfft(clip.astype(np.float64))) ** 2
                freq = np.fft.rfftfreq(len(clip), 1 / audio.RATE)
                share = power[(freq >= 1500) & (freq < 6000)].sum() / power.sum()
                high = power[freq >= 10000].sum() / power.sum()
                self.assertGreater(share, 0.6)
                self.assertLess(high, 0.05)

    def test_missing_or_corrupted_recordings_fail_at_startup(self) -> None:
        for fault in ("missing", "corrupt", "empty", "format", "path"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "samples"
                root.mkdir()
                for source in SAMPLES.iterdir():
                    shutil.copyfile(source, root / source.name)
                manifest = json.loads((root / "manifest.json").read_text())
                entry = manifest["samples"]["boom"][0]
                path = root / entry["file"]
                if fault == "missing":
                    path.unlink()
                elif fault == "corrupt":
                    data = bytearray(path.read_bytes())
                    data[100] ^= 255
                    path.write_bytes(data)
                elif fault == "empty":
                    manifest["samples"]["launch"] = []
                elif fault == "format":
                    manifest["rate"] = 24000
                else:
                    entry["file"] = "../outside.pcm"
                (root / "manifest.json").write_text(json.dumps(manifest))
                with self.assertRaises((ValueError, FileNotFoundError)):
                    audio.Library(root)


LIBRARY = audio.Library(SAMPLES)


def pcm(data: bytes) -> np.ndarray:
    return np.frombuffer(data, "<i2").astype(np.float64) / 32767


def drain(mixer: audio.Mixer, seconds: float) -> np.ndarray:
    blocks = int(seconds * audio.RATE) // audio.BLOCK
    return np.concatenate([pcm(mixer.render()) for _ in range(blocks)])


class MixerTests(unittest.TestCase):
    def test_overlapping_cues_sum_sample_accurately_in_one_stream(self) -> None:
        mixer = audio.Mixer(LIBRARY)
        mixer.add(dict(kind="boom", strength=1), 0.2)
        mixer.add(dict(kind="crackle", strength=1), 0.2)
        out = drain(mixer, 0.5)
        gain = 0.2 * audio.VOICE_GAIN
        frames = len(out)
        expected = (
            LIBRARY.samples["boom"][0][:frames] + LIBRARY.samples["crackle"][0][:frames]
        ) * gain
        self.assertLess(float(np.max(np.abs(expected))), audio.LIMIT)
        np.testing.assert_allclose(out, expected, atol=1.5 / 32767)

    def test_dense_finale_is_limited_instead_of_clipping(self) -> None:
        mixer = audio.Mixer(LIBRARY)
        for kind in ("boom", "salute", "crackle") * 8:
            mixer.add(dict(kind=kind, strength=1), 1.0)
        out = drain(mixer, 1.0)
        self.assertLessEqual(float(np.max(np.abs(out))), audio.CEILING + 1e-4)
        # Limited, not crushed: the burst stays loud.
        self.assertGreater(float(np.sqrt(np.mean(out[: audio.RATE // 4] ** 2))), 0.1)
        # The limiter recovers once the burst has decayed.
        mixer.voices.clear()
        drain(mixer, 2.0)
        self.assertGreater(mixer.gain, 0.99)

    def test_voice_budget_steals_the_nearest_finished_voice(self) -> None:
        mixer = audio.Mixer(LIBRARY)
        for _ in range(audio.MAX_VOICES):
            mixer.add(dict(kind="boom", strength=1), 0.1)
        mixer.render()
        mixer.add(dict(kind="fizz", strength=1, seconds=8), 0.1)
        self.assertEqual(mixer.dropped, 1)
        self.assertEqual(mixer.played, audio.MAX_VOICES + 1)
        self.assertEqual(sum(not v.stolen for v in mixer.voices), audio.MAX_VOICES)
        self.assertEqual(mixer.voices[-1].kind, "fizz")
        stolen = next(v for v in mixer.voices if v.stolen)
        self.assertEqual(stolen.remaining, audio.STEAL_FADE)
        self.assertAlmostEqual(float(stolen.data[-1]), 0)
        for _ in range(4):
            mixer.add(dict(kind="boom", strength=1), 0.1)
        self.assertEqual(sum(not v.stolen for v in mixer.voices), audio.MAX_VOICES)
        drain(mixer, 0.05)
        self.assertFalse(any(v.stolen for v in mixer.voices))

    def test_fountain_fizz_lasts_its_whole_duration_without_gaps(self) -> None:
        mixer = audio.Mixer(LIBRARY)
        mixer.add(dict(kind="fizz", strength=1, seconds=8.0), 1.0)
        self.assertEqual(len(mixer.voices[0].data), 8 * audio.RATE)
        out = drain(mixer, 8.5)
        window = audio.RATE // 4
        levels = [
            float(np.sqrt(np.mean(out[i : i + window] ** 2)))
            for i in range(audio.RATE // 2, int(7.2 * audio.RATE), window)
        ]
        self.assertGreater(min(levels), 0.25 * max(levels))
        self.assertEqual(out[0], 0)
        self.assertLess(float(np.max(np.abs(out[8 * audio.RATE - 48 :]))), 1e-3)
        self.assertEqual(mixer.voices, [])


class MonitorTests(unittest.TestCase):
    def test_monitor_yields_only_to_other_playback_on_the_bose_sink(self) -> None:
        sinks = [dict(name="bluez_output.AA_BB.1", index=7)]
        for name, sink, expected in (
            ("music on the Bose", 7, True),
            ("its own stream", 7, False),
            ("music elsewhere", 99, False),
        ):
            with self.subTest(name):
                app = audio.APP if name == "its own stream" else "Music"
                inputs = [
                    dict(sink=sink, corked=False, properties={"application.name": app})
                ]
                monitor = audio.SpeakerMonitor("AA:BB")
                with (
                    patch.object(
                        audio.subprocess,
                        "check_output",
                        side_effect=[json.dumps(sinks), json.dumps(inputs)],
                    ),
                    patch.object(
                        monitor.stop, "wait", side_effect=lambda _: monitor.stop.set()
                    ),
                ):
                    monitor.run()
                self.assertEqual(monitor.busy, expected)
                self.assertEqual(monitor.sink, sinks[0]["name"])


class ReceiverTests(unittest.TestCase):
    def test_receiver_plays_then_yields_and_expires_without_hardware(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = root / "inputs.json"
            inputs.write_text("[]")
            for name, code in {
                "pactl": "import json,sys; from pathlib import Path; print(Path(sys.argv[0]).with_name('inputs.json').read_text() if sys.argv[-1]=='sink-inputs' else json.dumps([dict(name='bluez_output.AA_BB.1',index=7)]))",
                # Records its arguments and drains stdin at roughly real
                # time, like a stream connected to a speaker.
                "pacat": (
                    "import json, sys, time\n"
                    "from pathlib import Path\n"
                    "root = Path(sys.argv[0]).parent\n"
                    "(root / 'args.json').write_text(json.dumps(sys.argv[1:]))\n"
                    "with open(root / 'out.pcm', 'ab') as out:\n"
                    "    while block := sys.stdin.buffer.read(960):\n"
                    "        out.write(block)\n"
                    "        out.flush()\n"
                    "        time.sleep(0.01)\n"
                ),
            }.items():
                script = root / name
                script.write_text(f"#!{sys.executable}\n{code}\n")
                script.chmod(0o700)
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--samples",
                    str(SAMPLES),
                    "--mac",
                    "AA:BB",
                ],
                env={
                    **os.environ,
                    "PATH": directory + os.pathsep + os.environ.get("PATH", ""),
                },
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )

            def health() -> dict:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=1
                ) as response:
                    return json.load(response)

            def until(predicate) -> dict:
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    try:
                        value = health()
                        if predicate(value):
                            return value
                    except OSError:
                        pass
                    time.sleep(0.05)
                self.fail("receiver did not reach expected state")

            try:
                until(lambda h: h["connected"] and not h["yielding"])
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:

                    def send(seq: int, **changes: object) -> None:
                        sender.sendto(
                            packet(seq=seq, sent_at=time.time(), **changes),
                            ("127.0.0.1", port),
                        )

                    send(1)
                    until(lambda h: h["played"] == 1 and h["streaming"])
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        # The fake pacat may not have started yet.
                        out = root / "out.pcm"
                        heard = out.read_bytes() if out.exists() else b""
                        if np.any(np.frombuffer(heard[: len(heard) // 2 * 2], "<i2")):
                            break
                        time.sleep(0.05)
                    else:
                        self.fail("mixed boom never reached the stream")
                    args = json.loads((root / "args.json").read_text())
                    self.assertIn("--device=bluez_output.AA_BB.1", args)
                    self.assertIn(f"--client-name={audio.APP}", args)
                    inputs.write_text(
                        json.dumps(
                            [
                                dict(
                                    sink=7,
                                    corked=False,
                                    properties={"application.name": "Music"},
                                )
                            ]
                        )
                    )
                    until(
                        lambda h: (
                            h["yielding"] and not h["streaming"] and h["voices"] == 0
                        )
                    )
                    send(2)
                    self.assertEqual(health()["played"], 1)
                    inputs.write_text("[]")
                    until(lambda h: not h["yielding"])
                    send(3)
                    until(lambda h: h["played"] == 2)
                    until(lambda h: not h["active"] and not h["streaming"])
                    send(4)
                    until(lambda h: h["played"] == 3 and h["streaming"])
                    send(5, active=False)
                    stopped = until(
                        lambda h: (
                            not h["active"] and not h["streaming"] and h["voices"] == 0
                        )
                    )
                    self.assertEqual(stopped["failed"], 0)
                    self.assertEqual(stopped["streams"], 3)
            finally:
                process.terminate()
                _, errors = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0, errors.decode())


if __name__ == "__main__":
    unittest.main()
