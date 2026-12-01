"""Matrix state published back to Home Assistant."""

from __future__ import annotations

import unittest
from typing import Any

import requests

from ha_publish import (
    ACTIVE_MODE_ENTITY,
    LAPTOP_PLAYBACK_ENTITY,
    StatePublisher,
    active_mode_state,
    laptop_playback_state,
)


class Response:
    def __init__(self, status: int) -> None:
        self.status = status

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise requests.HTTPError(str(self.status))


class Session:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def post(self, url: str, **kwargs: Any) -> Response:
        self.posts.append((url, kwargs))
        return Response(self.status)


class LaptopPlaybackTests(unittest.TestCase):
    def test_playing_push_reads_like_a_media_player(self) -> None:
        state, attributes = laptop_playback_state(
            {
                "type": "playback",
                "status": "Playing",
                "title": "Ivy",
                "artist": "Frank Ocean",
                "album": "Blonde",
                "art_url": "https://open.spotify.com/image/abc",
                "length": 249.4,
            }
        )
        self.assertEqual(state, "playing")
        self.assertEqual(attributes["media_title"], "Ivy")
        self.assertEqual(attributes["media_artist"], "Frank Ocean")
        self.assertEqual(attributes["media_album_name"], "Blonde")
        self.assertEqual(attributes["entity_picture"], "https://i.scdn.co/image/abc")
        self.assertEqual(attributes["media_duration"], 249)

    def test_paused_and_stopped(self) -> None:
        self.assertEqual(
            laptop_playback_state({"status": "Paused", "title": "x"})[0], "paused"
        )
        for data in ({"status": "Stopped"}, None):
            with self.subTest(data=data):
                state, attributes = laptop_playback_state(data)
                self.assertEqual(state, "idle")
                self.assertNotIn("media_title", attributes)

    def test_older_laptop_without_album_still_works(self) -> None:
        state, attributes = laptop_playback_state(
            {"status": "Playing", "title": "Ivy", "artist": "Frank Ocean"}
        )
        self.assertEqual(state, "playing")
        self.assertEqual(attributes["media_album_name"], "")
        self.assertIsNone(attributes["entity_picture"])
        self.assertNotIn("media_duration", attributes)


class PublisherTests(unittest.TestCase):
    def test_posts_only_changes_until_asked_for_everything(self) -> None:
        session = Session()
        publisher = StatePublisher("http://ha:8123/", "token", session=session)
        publisher.set(ACTIVE_MODE_ENTITY, *active_mode_state("Spotify", "Auto"))
        publisher.set(LAPTOP_PLAYBACK_ENTITY, *laptop_playback_state(None))
        self.assertEqual(publisher.flush(), 2)
        url, kwargs = session.posts[0]
        # A service call: the matrix's user may not set states (401).
        self.assertEqual(url, "http://ha:8123/api/services/script/matrix_publish")
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer token"})
        self.assertEqual(kwargs["json"]["kind"], "active_mode")
        self.assertEqual(session.posts[1][1]["json"]["kind"], "laptop_playback")
        self.assertEqual(kwargs["json"]["state"], "Spotify")
        self.assertEqual(kwargs["json"]["attributes"]["selected"], "Auto")
        # Nothing changed: nothing sent, until a refresh resends everything.
        self.assertEqual(publisher.flush(), 0)
        self.assertEqual(publisher.flush(everything=True), 2)
        publisher.set(ACTIVE_MODE_ENTITY, *active_mode_state("Clock & Weather", "Auto"))
        self.assertEqual(publisher.flush(), 1)

    def test_failed_post_is_retried(self) -> None:
        session = Session(status=503)
        publisher = StatePublisher("http://ha:8123", "token", session=session)
        publisher.set(ACTIVE_MODE_ENTITY, *active_mode_state("Fireworks", "Fireworks"))
        self.assertEqual(publisher.flush(), 0)
        session.status = 200
        self.assertEqual(publisher.flush(), 1)


if __name__ == "__main__":
    unittest.main()
