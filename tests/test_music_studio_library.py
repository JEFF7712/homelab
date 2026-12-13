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
