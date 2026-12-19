import unittest
from concurrent.futures import Future
from unittest.mock import patch

from gitops.media import jellyfin_subtitles as subs

TRACK = ("movie", "source", 4)
STREAM = {
    "Type": "Subtitle",
    "Index": 4,
    "Language": "eng",
    "SupportsExternalStream": True,
    "IsTextSubtitleStream": True,
    "IsExternal": False,
}


class SubtitleTests(unittest.TestCase):
    def test_slow_track_reports_elapsed_then_ready_once(self) -> None:
        watch = subs.Watch(TRACK, Future(), 10)
        self.assertIsNone(watch.notice(14))
        self.assertIn("Loading", watch.notice(15) or "")
        self.assertIsNone(watch.notice(100))
        self.assertIn("2:01", watch.notice(131) or "")
        watch.result.set_result(True)
        self.assertIn("ready", watch.notice(145) or "")
        self.assertIsNone(watch.notice(150))

    def test_cached_is_silent_and_failures_visible(self) -> None:
        cached = subs.Watch(TRACK, Future(), 0)
        cached.result.set_result(True)
        self.assertIsNone(cached.notice(5))
        failed = subs.Watch(TRACK, Future(), 0)
        failed.result.set_exception(TimeoutError())
        self.assertIn("another track", failed.notice(5) or "")

    def test_only_selected_embedded_web_text(self) -> None:
        state = {"MediaSourceId": "source", "SubtitleStreamIndex": 4}
        session = {
            "Client": "Jellyfin Web",
            "SupportedCommands": ["DisplayMessage"],
            "PlayState": state,
            "NowPlayingItem": {"Id": "movie", "MediaStreams": [STREAM]},
        }
        self.assertEqual(subs.selected(session), TRACK)
        state["SubtitleStreamIndex"] = -1
        self.assertIsNone(subs.selected(session))
        self.assertFalse(subs.embedded(dict(STREAM, IsExternal=True)))
        self.assertFalse(subs.embedded(dict(STREAM, IsTextSubtitleStream=False)))

    def test_one_english_track_per_source(self) -> None:
        streams = [dict(STREAM, Language="ita", Index=2), STREAM, dict(STREAM, Index=5)]
        source = {"Id": "source", "MediaStreams": streams}
        movie = {"Id": "movie", "MediaSources": [source]}
        with patch.object(subs, "api", side_effect=[{"Items": [movie]}, {"Items": []}]):
            self.assertEqual(subs.recent(), [TRACK])
