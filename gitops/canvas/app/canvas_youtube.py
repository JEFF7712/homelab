"""Lecture-video captions from YouTube.

Canvas pages link or embed YouTube videos (iframes or links). YouTube's
player API returns available caption tracks and timed-text XML for videos
that allow captions, with no Canvas token or browser login involved.

Captions are stored per video in videos/youtube-<id>.json as timed cues
and refreshed once a day.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

PLAYER_URL = "https://www.youtube.com/youtubei/v1/player?prettyPrint=false"
CLIENT_CONTEXT = {"clientName": "ANDROID", "clientVersion": "20.10.38"}
USER_AGENT = "com.google.android.youtube/20.10.38 (Linux; U; Android 14)"
RECHECK = dt.timedelta(days=1)

Opener = Callable[..., Any]


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + f".{os.getpid()}.part")
    partial.write_text(json.dumps(value, separators=(",", ":")))
    partial.replace(path)


def caption_rank(track: dict[str, Any]) -> tuple[int, int, int]:
    """Prefer English, then manual over auto-generated captions."""
    lang = (track.get("languageCode") or "").lower()
    return (
        int(lang.startswith("en")),
        int(track.get("kind") != "asr"),
        int(bool(track.get("isTranslatable"))),
    )


def _track_label(track: dict[str, Any]) -> str:
    name = (track.get("name") or {}).get("simpleText")
    if name:
        return str(name)
    lang = track.get("languageCode") or "unknown"
    return f"{lang} (auto-generated)" if track.get("kind") == "asr" else str(lang)


def parse_timedtext(raw: bytes | str) -> list[list[Any]]:
    """Parse YouTube timedtext format=3 XML into [start_ms, end_ms, text] cues."""
    root = ET.fromstring(raw)
    out: list[list[Any]] = []
    for elem in root.findall(".//p"):
        text = " ".join("".join(elem.itertext()).split())
        if not text:
            continue
        start = int(elem.attrib.get("t", 0))
        dur = int(elem.attrib.get("d", 1000))
        out.append([start, start + max(dur, 0), text])
    return out


class Client:
    def __init__(self, opener: Opener | None = None, timeout: float = 30) -> None:
        self.opener = opener or urllib.request.urlopen
        self.timeout = timeout
        self.requests = 0

    def player(self, youtube_id: str) -> dict[str, Any]:
        payload = json.dumps(
            {"context": {"client": CLIENT_CONTEXT}, "videoId": youtube_id}
        ).encode()
        request = urllib.request.Request(
            PLAYER_URL,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        self.requests += 1
        with self.opener(request, timeout=self.timeout) as response:
            return json.load(response)

    def cues(self, base_url: str) -> list[list[Any]]:
        request = urllib.request.Request(base_url, headers={"User-Agent": USER_AGENT})
        self.requests += 1
        with self.opener(request, timeout=self.timeout) as response:
            raw = response.read()
        return parse_timedtext(raw) if raw else []


class Captions:
    """Keeps videos/youtube-<id>.json current for YouTube videos in a snapshot."""

    def __init__(
        self, data_dir: Path, client: Client, now: dt.datetime, limit: int = 200
    ) -> None:
        self.dir = data_dir / "videos"
        self.client = client
        self.now = now
        self.limit = limit
        self.checked = 0
        self.fetched = 0

    def load(self, video_id: str) -> dict[str, Any] | None:
        try:
            return json.loads((self.dir / f"{video_id}.json").read_text())
        except (FileNotFoundError, ValueError):
            return None

    def due(self, record: dict[str, Any] | None) -> bool:
        if record is None:
            return True
        if record.get("error"):
            return True
        checked = dt.datetime.fromisoformat(record["checked_at"])
        return self.now - checked >= RECHECK

    def ensure(self, video: dict[str, Any]) -> dict[str, Any] | None:
        """Refresh one YouTube video's record when due; returns the stored record."""
        video_id = video.get("video_id") or ""
        if video.get("provider") != "youtube" or not video_id.startswith("youtube-"):
            return None
        youtube_id = video_id.removeprefix("youtube-")
        record = self.load(video_id)
        if not self.due(record) or self.checked >= self.limit:
            return record
        self.checked += 1
        fresh: dict[str, Any] = {
            "video_id": video_id,
            "checked_at": self.now.isoformat(),
        }
        try:
            body = self.client.player(youtube_id)
            details = body.get("videoDetails") or {}
            if details.get("title"):
                fresh["name"] = details["title"]
            if details.get("lengthSeconds"):
                try:
                    fresh["duration"] = int(details["lengthSeconds"])
                except (TypeError, ValueError):
                    pass
            tracks = (body.get("captions") or {}).get(
                "playerCaptionsTracklistRenderer", {}
            ).get("captionTracks") or []
            if tracks:
                best = max(tracks, key=caption_rank)
                base_url = best.get("baseUrl")
                if base_url:
                    cues = self.client.cues(base_url)
                    if cues:
                        fresh["cues"] = cues
                        fresh["caption"] = {
                            "id": best.get("vssId") or best.get("languageCode"),
                            "label": _track_label(best),
                            "language": best.get("languageCode"),
                            "kind": best.get("kind"),
                        }
                        self.fetched += 1
        except (
            urllib.error.URLError,
            OSError,
            ValueError,
            KeyError,
            ET.ParseError,
        ) as error:
            fresh["error"] = f"{type(error).__name__}: {error}"[:300]
        if record and record.get("cues") and not fresh.get("cues"):
            return record  # keep the captions we have; still due, so retried
        _write_json(self.dir / f"{video_id}.json", fresh)
        return fresh
