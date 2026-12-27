"""Wyoming gateway: backend circuit breaker, half-open trials and readiness."""

from __future__ import annotations

import asyncio
import importlib.util
import socket
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "voice_gateway", ROOT / "gitops/voice/gateway/gateway.py"
)
assert spec and spec.loader
gateway = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = gateway
spec.loader.exec_module(gateway)


class ClientWriter:
    def __init__(self) -> None:
        self.closed = False

    def write(self, _data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def is_closing(self) -> bool:
        return self.closed

    async def wait_closed(self) -> None:
        pass


class ResettingWriter(ClientWriter):
    async def drain(self) -> None:
        raise ConnectionResetError


def client_reader() -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    for event in ({"type": "transcribe"}, {"type": "audio-stop"}):
        reader.feed_data(gateway.encode_event(event))
    reader.feed_eof()
    return reader


def trial_gateway(response_timeout: float = 5.0) -> gateway.Gateway:
    backends = [gateway.Backend("a", "127.0.0.1", 1, failures=2, healthy=True)]
    return gateway.Gateway(
        "stt",
        backends,
        gateway.Metrics("stt"),
        response_timeout=response_timeout,
    )


class HalfOpenTrialTest(unittest.IsolatedAsyncioTestCase):
    async def test_write_error_during_trial_releases_the_backend(self) -> None:
        gw = trial_gateway()
        backend = gw.backends[0]
        opened = (asyncio.StreamReader(), ResettingWriter())
        with mock.patch.object(
            gateway.asyncio, "open_connection", return_value=opened
        ):
            await gw.handle_stt(client_reader(), ClientWriter())
        self.assertFalse(backend.half_open_in_flight)
        self.assertEqual(backend.failures, 2)

    async def test_cancelled_trial_releases_the_backend(self) -> None:
        gw = trial_gateway()
        backend = gw.backends[0]
        opened = (asyncio.StreamReader(), ClientWriter())
        with mock.patch.object(
            gateway.asyncio, "open_connection", return_value=opened
        ):
            task = asyncio.create_task(gw.handle_stt(client_reader(), ClientWriter()))
            while not backend.half_open_in_flight:
                await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(backend.half_open_in_flight)
        self.assertEqual(backend.failures, 2)

    async def test_cancelled_connect_releases_the_backend(self) -> None:
        gw = trial_gateway()
        backend = gw.backends[0]

        async def hang(*_args: object) -> None:
            await asyncio.sleep(60)

        with mock.patch.object(gateway.asyncio, "open_connection", hang):
            task = asyncio.create_task(gw.connect_backend())
            while not backend.half_open_in_flight:
                await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(backend.half_open_in_flight)


class FallbackTimeoutTest(unittest.IsolatedAsyncioTestCase):
    async def test_silent_fallback_is_recorded_as_failure_and_closed(self) -> None:
        fallback_closed = asyncio.Event()

        async def primary(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            writer.close()

        async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            while await reader.read(4096):
                pass
            fallback_closed.set()
            writer.close()

        servers = [
            await asyncio.start_server(handler, "127.0.0.1", 0)
            for handler in (primary, silent)
        ]
        try:
            backends = [
                gateway.Backend(name, "127.0.0.1", s.sockets[0].getsockname()[1])
                for name, s in zip(("primary", "fallback"), servers)
            ]
            gw = gateway.Gateway(
                "stt", backends, gateway.Metrics("stt"), response_timeout=0.2
            )
            await gw.handle_stt(client_reader(), ClientWriter())
            self.assertEqual(backends[1].failures, 1)
            await asyncio.wait_for(fallback_closed.wait(), 2)
        finally:
            for server in servers:
                server.close()


class ReadinessTest(unittest.TestCase):
    def test_readyz_agrees_with_connect_backend_about_cooldown(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        backend = gateway.Backend(
            "a",
            "127.0.0.1",
            1,
            failures=2,
            open_until=time.monotonic() + 60,
            healthy=True,
        )
        threading.Thread(
            target=gateway.serve_metrics,
            args=(gateway.Metrics("stt"), [backend], port),
            daemon=True,
        ).start()
        url = f"http://127.0.0.1:{port}/readyz"
        for _ in range(50):
            try:
                urllib.request.urlopen(url)
            except urllib.error.HTTPError as error:
                self.assertEqual(error.code, 503)
                return
            except OSError:
                time.sleep(0.1)
                continue
            self.fail("readyz reported ready during an active cooldown")
        self.fail("metrics server did not start")


if __name__ == "__main__":
    unittest.main()
