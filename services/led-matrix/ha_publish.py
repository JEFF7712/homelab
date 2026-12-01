"""Publish matrix state back to Home Assistant.

Home Assistant automations follow what the matrix shows (the bedroom LED
strip's themes), and music_director follows the laptop's Spotify player,
which pushes to the matrix rather than to Home Assistant. The matrix's token
belongs to a user that may call services but not set states (POST
/api/states needs an administrator and answered 401), so each state goes
through script.matrix_publish, which fires the event two trigger-based
template sensors read. The publisher sends each state when it changes and
again every `refresh` seconds.
"""

from __future__ import annotations

import threading
from typing import Any

import requests

from ha_source import push_artwork_url

ACTIVE_MODE_ENTITY = "sensor.bedroom_matrix_active_mode"
LAPTOP_PLAYBACK_ENTITY = "sensor.laptop_playback"
# script.matrix_publish's kind for each sensor.
KINDS = {ACTIVE_MODE_ENTITY: "active_mode", LAPTOP_PLAYBACK_ENTITY: "laptop_playback"}
SCRIPT_PATH = "/api/services/script/matrix_publish"
POST_TIMEOUT = 5.0


def laptop_playback_state(
    data: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    """A laptop MPRIS push as a media-player-like state: playing, paused or
    idle, with the attributes music_director reads."""
    attributes: dict[str, Any] = {
        "friendly_name": "Laptop Playback",
        "icon": "mdi:laptop",
    }
    status = (data or {}).get("status")
    if status not in ("Playing", "Paused"):
        return "idle", attributes
    assert data is not None
    attributes.update(
        media_title=str(data.get("title") or ""),
        media_artist=str(data.get("artist") or ""),
        media_album_name=str(data.get("album") or ""),
        entity_picture=push_artwork_url(str(data.get("art_url") or "")) or None,
    )
    length = data.get("length")
    if isinstance(length, (int, float)) and length > 0:
        attributes["media_duration"] = round(float(length))
    return ("playing" if status == "Playing" else "paused"), attributes


def active_mode_state(active: str, selected: str) -> tuple[str, dict[str, Any]]:
    return active, {
        "friendly_name": "Bedroom Matrix Active Mode",
        "icon": "mdi:view-dashboard-outline",
        # What input_select.bedroom_matrix_mode asks for (Auto picks the rest).
        "selected": selected,
    }


class StatePublisher:
    """Send the latest state of each entity, from one background thread."""

    def __init__(
        self,
        base_url: str,
        token: str,
        refresh: float = 300.0,
        session: Any = requests,
    ) -> None:
        self._url = base_url.rstrip("/") + SCRIPT_PATH
        self._headers = {"Authorization": f"Bearer {token}"}
        self._refresh = refresh
        self._session = session
        self._lock = threading.Lock()
        self._wanted: dict[str, tuple[str, dict[str, Any]]] = {}
        self._sent: dict[str, tuple[str, dict[str, Any]]] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def set(self, entity_id: str, state: str, attributes: dict[str, Any]) -> None:
        with self._lock:
            self._wanted[entity_id] = (state, attributes)
        self._wake.set()

    def flush(self, *, everything: bool = False) -> int:
        """Post what changed (or everything); returns how many were sent."""
        with self._lock:
            pending = {
                entity: value
                for entity, value in self._wanted.items()
                if everything or self._sent.get(entity) != value
            }
        sent = 0
        for entity, (state, attributes) in pending.items():
            try:
                response = self._session.post(
                    self._url,
                    headers=self._headers,
                    json={
                        "kind": KINDS[entity],
                        "state": state,
                        "attributes": attributes,
                    },
                    timeout=POST_TIMEOUT,
                )
                response.raise_for_status()
            except requests.RequestException as error:
                print(f"[Publish] {entity} failed: {type(error).__name__}", flush=True)
                continue
            with self._lock:
                self._sent[entity] = (state, attributes)
            sent += 1
        return sent

    def _run(self) -> None:
        while not self._stop.is_set():
            woke = self._wake.wait(self._refresh)
            self._wake.clear()
            if self._stop.is_set():
                return
            # A timeout means nothing changed for a while: send everything
            # again, in case Home Assistant restarted and forgot it.
            self.flush(everything=not woke)

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="ha-publish", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
