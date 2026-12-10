"""Lecture-video captions from Kaltura, the video host behind MediaSpace.

Canvas pages link or embed Kaltura entries (MediaSpace links, KAF and
player iframes). Kaltura's public API answers an anonymous widget session
for entries the partner publishes, which is how its own embedded player
loads captions, so no Canvas token or browser login is involved: every
request is a GET to the Kaltura API host and carries only that session.

Captions are stored per entry in videos/<entry id>.json as timed cues and
refreshed once a day, since captioning services replace machine captions
with professional ones days after a lecture.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

API = "https://cdnapisec.kaltura.com/api_v3/service"
USER_AGENT = "canvas-mcp (read-only captions)"
RECHECK = dt.timedelta(days=1)
# Errors that will not change by asking again soon.
SETTLED_ERRORS = {"ENTRY_ID_NOT_FOUND", "INVALID_ENTRY_ID", "SERVICE_FORBIDDEN"}

Opener = Callable[..., Any]


class KalturaError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + f".{os.getpid()}.part")
    partial.write_text(json.dumps(value, separators=(",", ":")))
    partial.replace(path)


def caption_rank(asset: dict[str, Any]) -> tuple[int, int, int, int]:
    """Prefer English, then professional over machine captions, then accuracy."""
    label = (asset.get("label") or "").lower()
    return (
        (asset.get("languageCode") or "").startswith("en")
        or asset.get("language") == "English",
        "auto" not in label and "machine" not in label,
        int(asset.get("accuracy") or 0),
        bool(asset.get("isDefault")),
    )


class Client:
    def __init__(self, opener: Opener | None = None, timeout: float = 30) -> None:
        self.opener = opener or urllib.request.urlopen
        self.timeout = timeout
        self.sessions: dict[str, str] = {}
        self.requests = 0

    def call(self, service: str, action: str, params: dict[str, Any]) -> Any:
        url = f"{API}/{service}/action/{action}?" + urllib.parse.urlencode(
            {"format": 1, **params}
        )
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        self.requests += 1
        with self.opener(request, timeout=self.timeout) as response:
            body = json.load(response)
        if isinstance(body, dict) and body.get("objectType") == "KalturaAPIException":
            raise KalturaError(str(body.get("code")), str(body.get("message")))
        return body

    def session(self, partner: str) -> str:
        if partner not in self.sessions:
            self.sessions[partner] = self.call(
                "session", "startWidgetSession", {"widgetId": f"_{partner}"}
            )["ks"]
        return self.sessions[partner]

    def entry(self, partner: str, entry_id: str) -> dict[str, Any]:
        return self.call(
            "baseentry", "get", {"ks": self.session(partner), "entryId": entry_id}
        )

    def captions(self, partner: str, entry_id: str) -> list[dict[str, Any]]:
        listed = self.call(
            "caption_captionasset",
            "list",
            {"ks": self.session(partner), "filter:entryIdEqual": entry_id},
        )
        # status 2 is ready; others are still being produced or failed.
        return [a for a in listed.get("objects") or [] if a.get("status") == 2]

    def cues(self, partner: str, asset_id: str) -> list[list[Any]]:
        served = self.call(
            "caption_captionasset",
            "serveAsJson",
            {"ks": self.session(partner), "captionAssetId": asset_id},
        )
        out = []
        for cue in served.get("objects") or []:
            text = " ".join(
                " ".join((part.get("text") or "").split())
                for part in cue.get("content") or []
            ).strip()
            if text:
                out.append([int(cue["startTime"]), int(cue["endTime"]), text])
        return out


def _timestamp(seconds: Any) -> str | None:
    try:
        return dt.datetime.fromtimestamp(int(seconds), dt.UTC).isoformat()
    except (TypeError, ValueError):
        return None


class Captions:
    """Keeps videos/<entry>.json current for the Kaltura videos in a snapshot."""

    def __init__(
        self, data_dir: Path, client: Client, now: dt.datetime, limit: int = 200
    ) -> None:
        self.dir = data_dir / "videos"
        self.client = client
        self.now = now
        # Entries checked per sync, so a course with hundreds of videos
        # fills in over a few cycles instead of stalling one.
        self.limit = limit
        self.checked = 0
        self.fetched = 0

    def load(self, entry_id: str) -> dict[str, Any] | None:
        try:
            return json.loads((self.dir / f"{entry_id}.json").read_text())
        except (FileNotFoundError, ValueError):
            return None

    def due(self, record: dict[str, Any] | None) -> bool:
        if record is None:
            return True
        checked = dt.datetime.fromisoformat(record["checked_at"])
        if record.get("error") and record.get("error_code") not in SETTLED_ERRORS:
            return True
        return self.now - checked >= RECHECK

    def ensure(self, video: dict[str, Any]) -> dict[str, Any] | None:
        """Refresh one video's record when due; returns the stored record."""
        entry_id, partner = video.get("entry_id"), video.get("partner")
        if not entry_id or not partner:
            return None
        record = self.load(entry_id)
        if not self.due(record) or self.checked >= self.limit:
            return record
        self.checked += 1
        fresh: dict[str, Any] = {
            "entry_id": entry_id,
            "partner": partner,
            "checked_at": self.now.isoformat(),
        }
        try:
            meta = self.client.entry(partner, entry_id)
            fresh.update(
                name=meta.get("name"),
                duration=meta.get("duration"),
                created_at=_timestamp(meta.get("createdAt")),
            )
            assets = self.client.captions(partner, entry_id)
            if assets:
                best = max(assets, key=caption_rank)
                caption = {
                    "id": best["id"],
                    "label": best.get("label") or best.get("language"),
                    "language": best.get("languageCode"),
                    "accuracy": best.get("accuracy"),
                    "updated_at": _timestamp(best.get("updatedAt")),
                }
                old = (record or {}).get("caption") or {}
                if (
                    record
                    and record.get("cues")
                    and (old.get("id"), old.get("updated_at"))
                    == (caption["id"], caption["updated_at"])
                ):
                    fresh["cues"] = record["cues"]
                else:
                    fresh["cues"] = self.client.cues(partner, best["id"])
                    self.fetched += 1
                fresh["caption"] = caption
        except KalturaError as error:
            fresh.update(error=str(error)[:300], error_code=error.code)
            if record and record.get("cues"):
                # Keep what was readable before a transient failure.
                fresh.update(
                    {
                        k: record[k]
                        for k in ("name", "duration", "created_at", "caption", "cues")
                        if k in record
                    }
                )
        except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
            if record is not None:
                return record
            fresh.update(error=f"{type(error).__name__}: {error}"[:300])
        _write_json(self.dir / f"{entry_id}.json", fresh)
        return fresh
