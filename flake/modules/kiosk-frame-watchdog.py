"""Restart the Sway kiosk when its browser stops receiving frames.

A failed i915 page flip ("Atomic commit failed: Device or resource busy") can
leave Sway never scheduling another frame on the output. Chromium then waits
forever for a frame callback, and the monitor keeps showing the last frame
while the page underneath keeps updating. Nothing crashes, so Restart=always
never fires.

Every interval this asks the kiosk page, over its loopback DevTools port, how
many animation frames it gets in a short window. Zero frames while Chromium is
the visible window on a powered output is a frozen compositor; after several
consecutive frozen probes the Sway unit is restarted. Another window covering
Chromium (AirPlay, Moonlight) or a powered-off output legitimately stops
frames, so those probes are skipped. Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from typing import Any
from urllib.parse import urlsplit

BROWSER = re.compile(r"(?i)^(chromium|chrome)")
SWAY_MAGIC = b"i3-ipc"
GET_TREE = 4
GET_OUTPUTS = 3
# Counts animation frames for a window; -1 when the page itself is hidden.
FRAME_PROBE_JS = """new Promise(resolve => {
  if (document.visibilityState !== 'visible') { resolve(-1); return; }
  let frames = 0, done = false;
  const tick = () => { if (done) return; frames++; requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
  setTimeout(() => { done = true; resolve(frames); }, %d);
})"""


def is_browser(node: dict[str, Any]) -> bool:
    app_id = node.get("app_id") or ""
    window_class = (node.get("window_properties") or {}).get("class") or ""
    return bool(BROWSER.match(app_id) or BROWSER.match(window_class))


def views_by_output(tree: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Map each output name to the application windows placed on it."""
    found: dict[str, list[dict[str, Any]]] = {}

    def walk(node: dict[str, Any], output: str | None) -> None:
        if node.get("type") == "output":
            output = node.get("name")
        children = node.get("nodes", []) + node.get("floating_nodes", [])
        # Leaf containers with a client process are windows; __i3 is the scratchpad.
        is_window = not children and node.get("type") in ("con", "floating_con")
        if is_window and node.get("pid") and output and not output.startswith("__"):
            found.setdefault(output, []).append(node)
        for child in children:
            walk(child, output)

    walk(tree, None)
    return found


def skip_reason(tree: dict[str, Any], outputs: list[dict[str, Any]]) -> str | None:
    """Why a frameless probe would not mean a frozen compositor, if it would not."""
    placed = views_by_output(tree)
    output = next(
        (name for name, views in placed.items() if any(map(is_browser, views))), None
    )
    if output is None:
        return "no browser window"
    info = next((o for o in outputs if o.get("name") == output), {})
    if not info.get("active", True) or not info.get("power", info.get("dpms", True)):
        return f"output {output} is off"
    browser_visible = False
    for view in placed[output]:
        if not view.get("visible"):
            continue
        if not is_browser(view):
            name = view.get("app_id") or (view.get("window_properties") or {}).get(
                "class"
            )
            return f"{name or 'another window'} is on {output}"
        browser_visible = True
    return None if browser_visible else "browser window is not visible"


def assess(
    frames: int | None,
    reason: str | None,
    strikes: int,
    needed: int,
    last_restart: float | None,
    now: float,
    cooldown: float,
) -> tuple[int, bool]:
    """Return the new frozen-probe count and whether to restart the compositor now."""
    if reason is not None or frames is None or frames != 0:
        return 0, False
    strikes += 1
    cooling = last_restart is not None and now - last_restart < cooldown
    if strikes >= needed and not cooling:
        return 0, True
    return strikes, False


def sway_call(path: str, kind: int, timeout: float) -> Any:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(SWAY_MAGIC + struct.pack("<II", 0, kind))
        header = recv_exact(sock, len(SWAY_MAGIC) + 8)
        if not header.startswith(SWAY_MAGIC):
            raise RuntimeError("unexpected Sway IPC reply")
        length, _ = struct.unpack("<II", header[len(SWAY_MAGIC) :])
        return json.loads(recv_exact(sock, length))


def recv_exact(sock: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise RuntimeError("connection closed mid-message")
        data += chunk
    return bytes(data)


def sway_socket(runtime_dir: str) -> str:
    sockets = glob.glob(os.path.join(runtime_dir, "sway-ipc.*.sock"))
    if not sockets:
        raise RuntimeError(f"no Sway IPC socket in {runtime_dir}")
    # A restarted Sway leaves its old socket behind until the runtime dir is cleaned.
    return max(sockets, key=os.path.getmtime)


def page_target(cdp_http: str, timeout: float) -> str:
    with urllib.request.urlopen(cdp_http + "/json", timeout=timeout) as resp:
        targets = json.loads(resp.read())
    for target in targets:
        url = target.get("webSocketDebuggerUrl")
        if target.get("type") == "page" and url:
            return url
    raise RuntimeError("no kiosk page target")


def count_frames(ws_url: str, window_ms: int, timeout: float) -> int:
    parts = urlsplit(ws_url)
    host, port = parts.hostname or "127.0.0.1", parts.port or 9222
    with socket.create_connection((host, port), timeout=timeout) as sock:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        sock.sendall(
            (
                f"GET {parts.path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode("ascii")
        )
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("debugger handshake closed")
            header += chunk
        if b" 101 " not in header.split(b"\r\n", 1)[0]:
            raise RuntimeError("debugger handshake rejected")
        rest = header.split(b"\r\n\r\n", 1)[1]
        params = {
            "expression": FRAME_PROBE_JS % window_ms,
            "awaitPromise": True,
            "returnByValue": True,
        }
        payload = json.dumps(
            {"id": 1, "method": "Runtime.evaluate", "params": params}
        ).encode()
        mask = os.urandom(4)
        frame = bytearray([0x81])
        if len(payload) < 126:
            frame.append(0x80 | len(payload))
        else:
            frame += bytes([0x80 | 126]) + struct.pack("!H", len(payload))
        frame += mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        sock.sendall(bytes(frame))
        while True:
            message, rest = read_message(sock, rest)
            if message.get("id") == 1:
                value = message.get("result", {}).get("result", {}).get("value")
                if not isinstance(value, int):
                    raise RuntimeError(f"frame probe failed: {message}")
                return value


def read_message(sock: socket.socket, buf: bytes) -> tuple[dict[str, Any], bytes]:
    """Read one unmasked server text frame; the browser never fragments these replies."""

    def need(size: int) -> None:
        nonlocal buf
        while len(buf) < size:
            chunk = sock.recv(65536)
            if not chunk:
                raise RuntimeError("debugger connection closed")
            buf += chunk

    need(2)
    length, offset = buf[1] & 0x7F, 2
    if length == 126:
        need(4)
        length, offset = struct.unpack("!H", buf[2:4])[0], 4
    elif length == 127:
        need(10)
        length, offset = struct.unpack("!Q", buf[2:10])[0], 10
    need(offset + length)
    data, buf = buf[offset : offset + length], buf[offset + length :]
    return json.loads(data) if data.startswith(b"{") else {}, buf


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cdp", default="http://127.0.0.1:9222")
    parser.add_argument("--runtime-dir", required=True)
    parser.add_argument("--unit", required=True)
    parser.add_argument("--interval", type=float, default=60.0)
    parser.add_argument("--window-ms", type=int, default=3000)
    parser.add_argument("--strikes", type=int, default=3)
    parser.add_argument("--cooldown", type=float, default=900.0)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)

    strikes, last_restart = 0, None
    while True:
        frames: int | None = None
        reason: str | None = None
        try:
            ipc = sway_socket(args.runtime_dir)
            reason = skip_reason(
                sway_call(ipc, GET_TREE, args.timeout),
                sway_call(ipc, GET_OUTPUTS, args.timeout),
            )
            if reason is None:
                frames = count_frames(
                    page_target(args.cdp, args.timeout), args.window_ms, args.timeout
                )
                if frames < 0:
                    reason = "page is hidden"
        except (OSError, RuntimeError, ValueError) as exc:
            reason = f"probe unavailable: {exc}"
        now = time.monotonic()
        strikes, restart = assess(
            frames, reason, strikes, args.strikes, last_restart, now, args.cooldown
        )
        if frames == 0:
            print(
                f"no frames in {args.window_ms} ms ({strikes or args.strikes}/{args.strikes})",
                flush=True,
            )
        if restart:
            print(
                f"display frozen; restarting {args.unit}", file=sys.stderr, flush=True
            )
            subprocess.run(["systemctl", "restart", args.unit], check=False)
            last_restart = now
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
