"""Offline Music Assistant runtime adapter contracts."""

import hmac
import importlib.util
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

MODULE = (
    Path(__file__).resolve().parents[1]
    / "gitops/music-assistant/runtime/studio_library.py"
)
spec = importlib.util.spec_from_file_location("studio_library", MODULE)
assert spec and spec.loader
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)


class StudioLibraryTests(unittest.IsolatedAsyncioTestCase):
    def test_request_signature_binds_body_and_age(self) -> None:
        now = str(int(time.time()))
        for ts, valid in [(now, True), (str(int(now) - 90), False)]:
            key = b"test"
            signature = hmac.digest(key, ts.encode() + b".read", "sha256").hex()
            self.assertEqual(library.authorized(key, ts, signature, b"read"), valid)
            self.assertFalse(library.authorized(key, ts, signature, b"write"))
            self.assertFalse(library.authorized(key, ts, "", b"read"))

    async def test_playlist_only_resolves_returned_items(self) -> None:
        async def tracks(item_id: str, provider: str):
            self.assertEqual((item_id, provider), ("1", "library"))
            for i in range(55):
                yield SimpleNamespace(
                    item_id=str(i),
                    provider="spotify-a",
                    media_type="track",
                    name=f"Song {i}",
                )

        def get_provider(provider: str):
            return SimpleNamespace(
                domain="spotify" if provider == "spotify-a" else "builtin"
            )

        mass = SimpleNamespace(
            music=SimpleNamespace(playlists=SimpleNamespace(tracks=tracks)),
            get_provider=get_provider,
        )
        catalog = library.Catalog(mass)
        row = SimpleNamespace(
            item_id="1", provider="library", media_type="playlist", name="Mix"
        )
        parent = catalog.describe(row)
        row.provider = "builtin"
        self.assertIsNone(catalog.describe(row))
        with patch.dict(
            sys.modules,
            {"music_assistant_models.enums": SimpleNamespace(MediaType=str)},
        ):
            first = await catalog.browse({"id": parent["id"]})
            self.assertTrue(first["more"])
            self.assertEqual(len(first["items"]), 50)
            second = await catalog.browse({"id": parent["id"], "offset": 50})
            self.assertFalse(second["more"])
            self.assertEqual(second["items"][0]["name"], "Song 50")
            self.assertNotIn("spotify-a", str(second))
            with self.assertRaises(KeyError):
                await catalog.browse({"id": "arbitrary"})
            with self.assertRaises(ValueError):
                await catalog.browse({"q": "https://invalid.example/"})

    async def test_analysis_is_bound_to_local_audio_and_filters_private_data(
        self,
    ) -> None:
        from unittest.mock import AsyncMock, MagicMock

        path = "Artist/private & local.flac"
        mapping = SimpleNamespace(
            provider_instance="disk",
            provider_domain="filesystem_local",
            item_id=path,
            available=True,
        )
        track = SimpleNamespace(provider_mappings=[mapping])
        mass = SimpleNamespace(
            music=SimpleNamespace(
                tracks=SimpleNamespace(get_library_item=AsyncMock(return_value=track))
            ),
            get_provider=lambda name: SimpleNamespace(domain="filesystem_local"),
        )
        catalog = library.Catalog(mass)
        key = catalog.remember("track", "library", "27", 180)
        client = MagicMock()
        session = client.return_value.__aenter__.return_value
        session.get = MagicMock()
        response = session.get.return_value.__aenter__.return_value
        with patch.dict(
            sys.modules, {"aiohttp": SimpleNamespace(ClientSession=client)}
        ):
            with self.assertRaises(KeyError):
                await catalog.timeline(path)
            response.status = 202
            self.assertEqual(await catalog.timeline(key), {"status": "queued"})
            self.assertEqual(session.get.call_args.kwargs["params"], {"path": path})
            response.status = 200
            data = {
                "version": 2,
                "path": path,
                "duration": 180,
                "beats": [1, 2],
                "sections": [],
                "drops": [],
                "stems": {},
                "envelope": "private",
            }
            response.json = AsyncMock(return_value=data)
            result = await catalog.timeline(key)
            self.assertEqual(result["timeline"]["beats"], [1, 2])
            self.assertNotIn("private", str(result))
            self.assertEqual(
                catalog.items[result["audio"]], ("track", "disk", path, 180)
            )
            with self.assertRaises(ValueError):
                await catalog.timeline(result["audio"])
            data["path"] = "wrong.flac"
            with self.assertRaises(ValueError):
                await catalog.timeline(key)
            mapping.available = False
            self.assertEqual(await catalog.timeline(key), {"status": "missing"})

    async def test_timeline_carries_matching_event_streams(self) -> None:
        from unittest.mock import AsyncMock, MagicMock

        path = "Artist/song.flac"
        mapping = SimpleNamespace(
            provider_instance="disk",
            provider_domain="filesystem_local",
            item_id=path,
            available=True,
        )
        track = SimpleNamespace(provider_mappings=[mapping])
        mass = SimpleNamespace(
            music=SimpleNamespace(
                tracks=SimpleNamespace(get_library_item=AsyncMock(return_value=track))
            ),
            get_provider=lambda name: SimpleNamespace(domain="filesystem_local"),
        )
        catalog = library.Catalog(mass)
        key = catalog.remember("track", "library", "27", 180)
        timeline = {
            "version": 2,
            "path": path,
            "duration": 180.0,
            "beats": [1, 2],
            "sections": [],
            "drops": [],
            "stems": {},
        }
        events = {
            "version": 1,
            "duration": 180.2,
            "events": {"kick": [[1.0, 0.9]], "Bad Name": [[1, 1]]},
            "signals": {"fps": 100, "drums.low": "AAE=", "x.y.z": "AA=="},
            "path": "private",
        }
        replies = {"/timeline": (200, timeline), "/events": (200, events)}

        def get(url, **kwargs):
            status, body = replies["/" + url.rsplit("/", 1)[1]]
            context = MagicMock()
            response = context.__aenter__.return_value
            response.status = status
            response.json = AsyncMock(return_value=body)
            return context

        client = MagicMock()
        client.return_value.__aenter__.return_value.get = get
        with patch.dict(
            sys.modules, {"aiohttp": SimpleNamespace(ClientSession=client)}
        ):
            result = (await catalog.timeline(key))["timeline"]
            self.assertEqual(result["events"], {"kick": [[1.0, 0.9]]})
            self.assertEqual(result["signals"], {"fps": 100, "drums.low": "AAE="})
            self.assertNotIn("private", str(result))
            # Queued or mismatched event files leave the timeline as it was.
            replies["/events"] = (202, {"status": "queued"})
            self.assertNotIn("events", (await catalog.timeline(key))["timeline"])
            events["duration"] = 175
            replies["/events"] = (200, events)
            self.assertNotIn("events", (await catalog.timeline(key))["timeline"])
            # Version 2 (six stems and notes) is accepted; unknown versions are not.
            events["duration"] = 180.2
            events["version"] = 2
            events["events"]["guitar_note"] = [[2.0, 0.7]]
            replies["/events"] = (200, events)
            result = (await catalog.timeline(key))["timeline"]
            self.assertIn("guitar_note", result["events"])
            # Version 3 (drum kit, separation metadata) is accepted too; its
            # extra top-level fields are not forwarded.
            events["version"] = 3
            events["separation"] = {"six": "bs_roformer_sw"}
            events["events"]["crash"] = [[3.0, 1.0]]
            events["signals"]["drums.kick"] = "AAE="
            result = (await catalog.timeline(key))["timeline"]
            self.assertIn("crash", result["events"])
            self.assertIn("drums.kick", result["signals"])
            self.assertNotIn("separation", result)
            events["version"] = 4
            self.assertNotIn("events", (await catalog.timeline(key))["timeline"])
            replies["/events"] = (500, {})
            with self.assertRaises(RuntimeError):
                await catalog.timeline(key)
