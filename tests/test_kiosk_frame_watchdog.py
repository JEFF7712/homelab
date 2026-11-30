from __future__ import annotations

import importlib.util
import json
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
WATCHDOG_PATH = REPO_ROOT / "flake" / "modules" / "kiosk-frame-watchdog.py"


def load_watchdog() -> Any:
    spec = importlib.util.spec_from_file_location("kiosk_frame_watchdog", WATCHDOG_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WATCHDOG = load_watchdog()


def view(visible: bool, app_id: str | None = None, cls: str | None = None) -> dict:
    node: dict[str, Any] = {
        "type": "con",
        "pid": 42,
        "visible": visible,
        "app_id": app_id,
        "nodes": [],
        "floating_nodes": [],
    }
    if cls is not None:
        node["window_properties"] = {"class": cls, "instance": "Workshop"}
    return node


def tree(outputs: dict[str, list[dict]]) -> dict:
    return {
        "type": "root",
        "nodes": [
            {
                "type": "output",
                "name": "__i3",
                "nodes": [{"type": "workspace", "nodes": [], "floating_nodes": []}],
            },
            *(
                {
                    "type": "output",
                    "name": name,
                    "nodes": [
                        {"type": "workspace", "nodes": views, "floating_nodes": []}
                    ],
                }
                for name, views in outputs.items()
            ),
        ],
    }


POWERED = [{"name": "HDMI-A-1", "active": True, "power": True}]
CHROMIUM = "chrome-127.0.0.1__-Default"


class SkipReasonTests(unittest.TestCase):
    def test_visible_browser_on_powered_output_is_probed(self) -> None:
        layout = tree({"HDMI-A-1": [view(True, CHROMIUM)]})
        self.assertIsNone(WATCHDOG.skip_reason(layout, POWERED))

    def test_airplay_window_over_browser_skips(self) -> None:
        layout = tree(
            {"HDMI-A-1": [view(False, CHROMIUM), view(True, None, "GStreamer")]}
        )
        self.assertEqual(
            WATCHDOG.skip_reason(layout, POWERED), "GStreamer is on HDMI-A-1"
        )

    def test_window_on_another_output_does_not_skip(self) -> None:
        layout = tree(
            {
                "HDMI-A-1": [view(True, "moonlight")],
                "HDMI-A-2": [view(True, "chromium-browser")],
            }
        )
        outputs = POWERED + [{"name": "HDMI-A-2", "active": True, "power": True}]
        self.assertIsNone(WATCHDOG.skip_reason(layout, outputs))

    def test_powered_off_output_skips(self) -> None:
        layout = tree({"HDMI-A-1": [view(True, CHROMIUM)]})
        off = [{"name": "HDMI-A-1", "active": True, "power": False}]
        self.assertEqual(WATCHDOG.skip_reason(layout, off), "output HDMI-A-1 is off")

    def test_missing_browser_skips(self) -> None:
        layout = tree({"HDMI-A-1": []})
        self.assertEqual(WATCHDOG.skip_reason(layout, POWERED), "no browser window")


class AssessTests(unittest.TestCase):
    def test_restarts_after_consecutive_frozen_probes(self) -> None:
        strikes = 0
        for expected in (False, False, True):
            strikes, restart = WATCHDOG.assess(0, None, strikes, 3, None, 100.0, 900)
            self.assertEqual(restart, expected)
        self.assertEqual(strikes, 0)

    def test_frames_or_skips_reset_the_count(self) -> None:
        self.assertEqual(WATCHDOG.assess(12, None, 2, 3, None, 0.0, 900), (0, False))
        self.assertEqual(
            WATCHDOG.assess(0, "output is off", 2, 3, None, 0.0, 900), (0, False)
        )
        self.assertEqual(WATCHDOG.assess(None, None, 2, 3, None, 0.0, 900), (0, False))

    def test_cooldown_holds_a_second_restart(self) -> None:
        self.assertEqual(WATCHDOG.assess(0, None, 2, 3, 500.0, 600.0, 900), (3, False))
        self.assertEqual(WATCHDOG.assess(0, None, 3, 3, 500.0, 1500.0, 900), (0, True))


class SwayIpcTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "sway-ipc.1001.7.sock")
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(path)
            server.listen(1)
            seen: list[int] = []

            def serve() -> None:
                conn, _ = server.accept()
                with conn:
                    header = WATCHDOG.recv_exact(conn, 14)
                    seen.append(struct.unpack("<II", header[6:])[1])
                    body = json.dumps([{"name": "HDMI-A-1"}]).encode()
                    conn.sendall(b"i3-ipc" + struct.pack("<II", len(body), 3) + body)

            thread = threading.Thread(target=serve)
            thread.start()
            try:
                self.assertEqual(WATCHDOG.sway_socket(tmp), path)
                reply = WATCHDOG.sway_call(path, WATCHDOG.GET_OUTPUTS, 5)
            finally:
                thread.join()
                server.close()
        self.assertEqual(reply, [{"name": "HDMI-A-1"}])
        self.assertEqual(seen, [WATCHDOG.GET_OUTPUTS])


class FrameProbeTests(unittest.TestCase):
    def probe(self, value: Any) -> int:
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        requests: list[dict] = []

        def serve() -> None:
            conn, _ = server.accept()
            with conn:
                data = b""
                while b"\r\n\r\n" not in data:
                    data += conn.recv(4096)
                conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
                buf = bytearray()
                while len(buf) < 4:
                    buf += conn.recv(4096)
                length, offset = buf[1] & 0x7F, 2
                if length == 126:
                    length, offset = struct.unpack("!H", bytes(buf[2:4]))[0], 4
                while len(buf) < offset + 4 + length:
                    buf += conn.recv(4096)
                mask = bytes(buf[offset : offset + 4])
                payload = bytes(
                    b ^ mask[i % 4]
                    for i, b in enumerate(buf[offset + 4 : offset + 4 + length])
                )
                requests.append(json.loads(payload))
                for message in (
                    {"method": "Runtime.consoleAPICalled", "params": {}},
                    {"id": 1, "result": {"result": {"type": "number", "value": value}}},
                ):
                    body = json.dumps(message).encode()
                    conn.sendall(bytes([0x81, len(body)]) + body)

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            return WATCHDOG.count_frames(
                f"ws://127.0.0.1:{port}/devtools/page/X", 3000, 5
            )
        finally:
            thread.join()
            server.close()
            self.assertEqual(requests[0]["method"], "Runtime.evaluate")
            self.assertTrue(requests[0]["params"]["awaitPromise"])

    def test_returns_frame_count(self) -> None:
        self.assertEqual(self.probe(0), 0)
        self.assertEqual(self.probe(180), 180)

    def test_rejects_non_integer_result(self) -> None:
        with self.assertRaises(RuntimeError):
            self.probe(None)


if __name__ == "__main__":
    unittest.main()
