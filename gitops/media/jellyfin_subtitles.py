"""Prepare recent English subtitles while idle and report slow Web tracks."""

import json
import logging
import os
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.request import Request, urlopen

Track = tuple[str, str, int]
logger = logging.getLogger(__name__)


def api(path: str, body: dict[str, Any] | None = None) -> Any:
    request = Request(
        "http://jellyfin.media.svc/" + path,
        data=json.dumps(body).encode() if body else None,
        headers={
            "X-Emby-Token": os.environ["JELLYFIN_TOKEN"],
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=1900 if path.endswith(".vtt") else 8) as response:
        if body:
            return None
        if path.endswith(".vtt"):
            return b"-->" in response.read(65536)
        return json.load(response)


def prepare(track: Track) -> bool:
    item, source, index = track
    return bool(api(f"Videos/{item}/{source}/Subtitles/{index}/0/Stream.vtt"))


def embedded(stream: dict[str, Any]) -> bool:
    return bool(
        stream.get("Type") == "Subtitle"
        and stream.get("IsTextSubtitleStream")
        and stream.get("SupportsExternalStream")
        and not stream.get("IsExternal")
    )


def recent() -> list[Track]:
    tracks = []
    for kind in ("Movie", "Episode"):
        result = api(
            f"Items?Recursive=true&IncludeItemTypes={kind}&SortBy=DateCreated"
            "&SortOrder=Descending&Fields=MediaSources&Limit=100"
        )
        for item in result["Items"]:
            for source in item.get("MediaSources", []):
                for stream in source.get("MediaStreams", []):
                    if embedded(stream) and stream.get("Language") == "eng":
                        tracks.append((item["Id"], source["Id"], stream["Index"]))
                        # Jellyfin extracts the embedded tracks together.
                        break
    return tracks


def selected(session: dict[str, Any]) -> Track | None:
    item = session.get("NowPlayingItem") or {}
    state = session.get("PlayState") or {}
    if session.get("Client") != "Jellyfin Web" or "DisplayMessage" not in session.get(
        "SupportedCommands", []
    ):
        return None
    for stream in item.get("MediaStreams", []):
        if embedded(stream) and stream["Index"] == state.get("SubtitleStreamIndex"):
            return item["Id"], state.get("MediaSourceId") or item["Id"], stream["Index"]
    return None


@dataclass
class Watch:
    track: Track
    result: Future[bool]
    started: float
    last_notice: int = -1
    finished: bool = False

    def notice(self, now: float) -> str | None:
        if self.finished:
            return None
        if self.result.done():
            self.finished = True
            if self.result.exception() or not self.result.result():
                return "Could not load subtitles. Try another track."
            if self.last_notice >= 0:
                return "Subtitles ready. If missing, turn them off and select the track again."
        else:
            seconds = int(now - self.started)
            if seconds >= 5 and seconds // 120 > self.last_notice:
                self.last_notice = seconds // 120
                return f"Loading subtitles ({seconds // 60}:{seconds % 60:02d} elapsed). Large files can take several minutes."
        return None


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    pool = ThreadPoolExecutor(max_workers=4)
    watches: dict[str, Watch] = {}
    pending: list[Track] = []
    warmed: set[Track] = set()
    background: tuple[Track, Future[bool]] | None = None
    refresh = 0.0
    logger.info("Watching Jellyfin Web subtitle requests")
    while True:
        try:
            sessions = api("Sessions")
            now = time.monotonic()
            active = {s["Id"]: s for s in sessions if s.get("NowPlayingItem")}
            watching = {sid: t for sid, s in active.items() if (t := selected(s))}
            watches = {
                sid: w for sid, w in watches.items() if watching.get(sid) == w.track
            }
            for sid, track in watching.items():
                if sid not in watches:
                    watches[sid] = Watch(track, pool.submit(prepare, track), now)
                    logger.info("Checking selected track %s", track)
                if message := watches[sid].notice(now):
                    api(
                        f"Sessions/{sid}/Message",
                        {"Header": "Subtitles", "Text": message, "TimeoutMs": 8000},
                    )
            if background and background[1].done():
                current, result = background
                if not result.exception() and result.result():
                    warmed.add(current)
                    logger.info("Prepared %s", current)
                else:
                    logger.warning("Preparation failed for %s", current)
                background = None
            if not active and background is None:
                if now >= refresh:
                    pending = [t for t in recent() if t not in warmed]
                    refresh = now + 900
                    logger.info("%d recent tracks pending", len(pending))
                elif pending:
                    current = pending.pop(0)
                    background = current, pool.submit(prepare, current)
        except (OSError, ValueError, KeyError, TypeError):
            logger.exception("Jellyfin request failed")
            time.sleep(20)
        time.sleep(5)


if __name__ == "__main__":
    main()
