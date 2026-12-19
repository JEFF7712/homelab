#!/usr/bin/env python3
"""Soundbar EQ: drive the PipeWire filter-chain EQ from Home Assistant over MQTT.

The filter-chain process (soundbar-eq-filter.service) owns the `soundbar_eq`
sink and its biquad bands. This daemon owns the band gains: it keeps them in a
state file, publishes them to Home Assistant through MQTT discovery (a preset
select, one slider per band, an on/off switch and a response sensor), and
writes them into the running filter with `pw-cli set-param`. When the filter
restarts it comes back flat, so the daemon re-applies whenever the node id
changes.
"""

from __future__ import annotations

import argparse
import cmath
import json
import logging
import math
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import paho.mqtt.client as mqtt
except ImportError:
    mqtt = None  # type: ignore[assignment]

logger = logging.getLogger("soundbar_eq")

NODE_NAME = "soundbar_eq"
SAMPLE_RATE = 48000.0
GAIN_MIN = -12.0
GAIN_MAX = 12.0
GAIN_STEP = 0.5
CUSTOM = "Custom"
TOPIC = "homeassistant/soundbar_eq"
DISCOVERY = "homeassistant/{component}/soundbar_eq/{key}/config"


@dataclass(frozen=True)
class Band:
    key: str
    label: str
    kind: str  # lowshelf, peaking or highshelf, as PipeWire's bq_* labels
    freq: float
    q: float
    icon: str


# Must match the filter graph in soundbar-eq.nix (node names and frequencies).
BANDS: tuple[Band, ...] = (
    Band("bass", "Bass", "lowshelf", 80.0, 0.707, "mdi:speaker"),
    Band("low_mid", "Low mids", "peaking", 250.0, 1.0, "mdi:waveform"),
    Band("mid", "Mids", "peaking", 1000.0, 1.0, "mdi:account-voice"),
    Band("presence", "Presence", "peaking", 3500.0, 1.0, "mdi:microphone"),
    Band("treble", "Treble", "highshelf", 10000.0, 0.707, "mdi:music-clef-treble"),
)
BAND_KEYS = tuple(band.key for band in BANDS)

PRESETS: dict[str, dict[str, float]] = {
    "Flat": {"bass": 0, "low_mid": 0, "mid": 0, "presence": 0, "treble": 0},
    "Less bass": {"bass": -4, "low_mid": -1, "mid": 0, "presence": 0, "treble": 0},
    "Dialogue": {"bass": -3, "low_mid": -1.5, "mid": 1.5, "presence": 3, "treble": 1},
    "Night": {"bass": -7, "low_mid": -2.5, "mid": 0, "presence": 2, "treble": 0},
    "Music": {"bass": 1.5, "low_mid": -1, "mid": -0.5, "presence": 1, "treble": 2},
    "Bass boost": {"bass": 5, "low_mid": 1.5, "mid": 0, "presence": 0, "treble": 0},
}
DEFAULT_PRESET = "Less bass"
PRESET_OPTIONS = (*PRESETS, CUSTOM)

# Log-spaced points for the response curve shown on the dashboard.
CURVE_FREQS: tuple[float, ...] = tuple(
    round(20.0 * (1000.0 ** (i / 47)), 1) for i in range(48)
)


@dataclass
class EqState:
    enabled: bool = True
    preset: str = DEFAULT_PRESET
    gains: dict[str, float] = field(
        default_factory=lambda: dict(PRESETS[DEFAULT_PRESET])
    )


# --- Pure EQ logic -----------------------------------------------------------


def clamp_gain(value: float) -> float:
    """Clamp to the slider range and snap to its step."""
    value = min(GAIN_MAX, max(GAIN_MIN, float(value)))
    return round(round(value / GAIN_STEP) * GAIN_STEP, 2)


def matching_preset(gains: dict[str, float]) -> str:
    for name, preset in PRESETS.items():
        if all(abs(gains[key] - preset[key]) < 1e-6 for key in BAND_KEYS):
            return name
    return CUSTOM


def apply_preset(state: EqState, name: str) -> EqState:
    if name not in PRESETS:
        return state
    return EqState(enabled=state.enabled, preset=name, gains=dict(PRESETS[name]))


def set_band(state: EqState, key: str, value: float) -> EqState:
    if key not in BAND_KEYS:
        return state
    gains = dict(state.gains)
    gains[key] = clamp_gain(value)
    return EqState(enabled=state.enabled, preset=matching_preset(gains), gains=gains)


def set_enabled(state: EqState, enabled: bool) -> EqState:
    return EqState(enabled=enabled, preset=state.preset, gains=dict(state.gains))


def _coefficients(band: Band, gain_db: float) -> tuple[float, ...]:
    """RBJ audio-EQ-cookbook biquad, the same family as PipeWire's bq_* filters."""
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * band.freq / SAMPLE_RATE
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * band.q)
    if band.kind == "peaking":
        return (
            1 + alpha * a,
            -2 * cos_w0,
            1 - alpha * a,
            1 + alpha / a,
            -2 * cos_w0,
            1 - alpha / a,
        )
    root = 2.0 * math.sqrt(a) * alpha
    if band.kind == "lowshelf":
        return (
            a * ((a + 1) - (a - 1) * cos_w0 + root),
            2 * a * ((a - 1) - (a + 1) * cos_w0),
            a * ((a + 1) - (a - 1) * cos_w0 - root),
            (a + 1) + (a - 1) * cos_w0 + root,
            -2 * ((a - 1) + (a + 1) * cos_w0),
            (a + 1) + (a - 1) * cos_w0 - root,
        )
    return (
        a * ((a + 1) + (a - 1) * cos_w0 + root),
        -2 * a * ((a - 1) + (a + 1) * cos_w0),
        a * ((a + 1) + (a - 1) * cos_w0 - root),
        (a + 1) - (a - 1) * cos_w0 + root,
        2 * ((a - 1) - (a + 1) * cos_w0),
        (a + 1) - (a - 1) * cos_w0 - root,
    )


def band_response_db(band: Band, gain_db: float, freq: float) -> float:
    if gain_db == 0:
        return 0.0
    b0, b1, b2, a0, a1, a2 = _coefficients(band, gain_db)
    z = cmath.exp(-1j * 2.0 * math.pi * freq / SAMPLE_RATE)
    h = (b0 + b1 * z + b2 * z * z) / (a0 + a1 * z + a2 * z * z)
    return 20.0 * math.log10(abs(h))


def response_db(gains: dict[str, float], freqs: tuple[float, ...]) -> list[float]:
    """Combined band response in dB (before the preamp) at each frequency."""
    return [
        sum(band_response_db(band, gains[band.key], freq) for band in BANDS)
        for freq in freqs
    ]


def preamp_db(gains: dict[str, float]) -> float:
    """Negative gain that keeps the loudest boosted frequency from clipping."""
    fine = tuple(20.0 * (1000.0 ** (i / 199)) for i in range(200))
    peak = max(response_db(gains, fine))
    return round(-peak, 2) if peak > 0 else 0.0


def filter_params(state: EqState) -> dict[str, float]:
    """Control values for the filter graph; disabled means every gain at 0 dB."""
    gains = state.gains if state.enabled else {key: 0.0 for key in BAND_KEYS}
    params = {f"{key}:Gain": float(gains[key]) for key in BAND_KEYS}
    params["preamp:Gain"] = preamp_db(gains)
    return params


def spa_props(params: dict[str, float]) -> str:
    flat = " ".join(f'"{name}" {value:.2f}' for name, value in sorted(params.items()))
    return "{ params = [ " + flat + " ] }"


def state_payload(state: EqState) -> dict[str, Any]:
    effective = state.gains if state.enabled else {key: 0.0 for key in BAND_KEYS}
    return {
        "enabled": "ON" if state.enabled else "OFF",
        "preset": state.preset,
        **{key: state.gains[key] for key in BAND_KEYS},
        "preamp": preamp_db(effective),
        "frequencies": list(CURVE_FREQS),
        "response": [round(value, 2) for value in response_db(effective, CURVE_FREQS)],
    }


def load_state(path: Path) -> EqState:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return EqState()
    state = EqState(enabled=bool(raw.get("enabled", True)))
    gains = raw.get("gains", {})
    for key in BAND_KEYS:
        try:
            state.gains[key] = clamp_gain(gains.get(key, state.gains[key]))
        except (TypeError, ValueError):
            pass
    state.preset = matching_preset(state.gains)
    return state


def save_state(path: Path, state: EqState) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"enabled": state.enabled, "gains": state.gains}))
    tmp.replace(path)


def discovery_messages() -> dict[str, dict[str, Any]]:
    device = {
        "identifiers": ["soundbar_eq_homelab_05"],
        "name": "Soundbar EQ",
        "manufacturer": "homelab",
        "model": "PipeWire filter-chain",
        "suggested_area": "Living Room",
    }
    common = {
        "availability_topic": f"{TOPIC}/availability",
        "state_topic": f"{TOPIC}/state",
        "device": device,
    }
    messages: dict[str, dict[str, Any]] = {
        DISCOVERY.format(component="select", key="preset"): {
            **common,
            "name": "Preset",
            "unique_id": "soundbar_eq_preset",
            "default_entity_id": "select.soundbar_eq_preset",
            "icon": "mdi:tune-variant",
            "options": list(PRESET_OPTIONS),
            "command_topic": f"{TOPIC}/preset/set",
            "value_template": "{{ value_json.preset }}",
        },
        DISCOVERY.format(component="switch", key="enabled"): {
            **common,
            "name": "Enabled",
            "unique_id": "soundbar_eq_enabled",
            "default_entity_id": "switch.soundbar_eq_enabled",
            "icon": "mdi:equalizer",
            "command_topic": f"{TOPIC}/enabled/set",
            "value_template": "{{ value_json.enabled }}",
        },
        DISCOVERY.format(component="sensor", key="response"): {
            **common,
            "name": "Response",
            "unique_id": "soundbar_eq_response",
            "default_entity_id": "sensor.soundbar_eq_response",
            "icon": "mdi:sine-wave",
            "unit_of_measurement": "dB",
            "entity_category": "diagnostic",
            "value_template": "{{ value_json.preamp }}",
            "json_attributes_topic": f"{TOPIC}/state",
            "json_attributes_template": (
                "{{ {'frequencies': value_json.frequencies,"
                " 'response': value_json.response} | tojson }}"
            ),
        },
    }
    for band in BANDS:
        label = (
            f"{band.freq / 1000:g} kHz" if band.freq >= 1000 else f"{band.freq:g} Hz"
        )
        messages[DISCOVERY.format(component="number", key=band.key)] = {
            **common,
            "name": f"{band.label} ({label})",
            "unique_id": f"soundbar_eq_{band.key}",
            "default_entity_id": f"number.soundbar_eq_{band.key}",
            "icon": band.icon,
            "min": GAIN_MIN,
            "max": GAIN_MAX,
            "step": GAIN_STEP,
            "mode": "slider",
            "unit_of_measurement": "dB",
            "command_topic": f"{TOPIC}/{band.key}/set",
            "value_template": f"{{{{ value_json.{band.key} }}}}",
        }
    return messages


def handle_command(state: EqState, topic: str, payload: str) -> EqState:
    """Pure: the new state for one MQTT command (unknown commands change nothing)."""
    if not topic.startswith(f"{TOPIC}/") or not topic.endswith("/set"):
        return state
    key = topic[len(TOPIC) + 1 : -len("/set")]
    payload = payload.strip()
    if key == "preset":
        return apply_preset(state, payload)
    if key == "enabled":
        if payload.upper() in ("ON", "OFF"):
            return set_enabled(state, payload.upper() == "ON")
        return state
    try:
        return set_band(state, key, float(payload))
    except ValueError:
        return state


# --- PipeWire I/O ------------------------------------------------------------


def find_node_id(dump: list[dict[str, Any]], name: str = NODE_NAME) -> int | None:
    for obj in dump:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("node.name") == name:
            return int(obj["id"])
    return None


def _run(args: list[str]) -> str:
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=10
    ).stdout


class PipeWire:
    def __init__(self) -> None:
        self.node_id: int | None = None

    def current_node(self) -> int | None:
        try:
            return find_node_id(json.loads(_run(["pw-dump"]) or "[]"))
        except (subprocess.SubprocessError, OSError, ValueError) as error:
            logger.warning("pw-dump failed: %s", error)
            return None

    def apply(self, node_id: int, state: EqState) -> None:
        _run(
            [
                "pw-cli",
                "set-param",
                str(node_id),
                "Props",
                spa_props(filter_params(state)),
            ]
        )

    def adopt(self, node_id: int) -> None:
        """New filter node: make it the default output at unity gain."""
        _run(["wpctl", "set-default", str(node_id)])
        _run(["wpctl", "set-volume", str(node_id), "1.0"])
        _run(["wpctl", "set-mute", str(node_id), "0"])


# --- Daemon ------------------------------------------------------------------


class Daemon:
    def __init__(self, args: argparse.Namespace) -> None:
        self.state_file = Path(args.state_file)
        self.state = load_state(self.state_file)
        self.pipewire = PipeWire()
        self.lock = threading.Lock()
        self.client: Any = None
        self.args = args

    def publish_state(self) -> None:
        if self.client is not None:
            self.client.publish(
                f"{TOPIC}/state", json.dumps(state_payload(self.state)), retain=True
            )

    def push_filter(self) -> None:
        node_id = self.pipewire.node_id
        if node_id is None:
            return
        try:
            self.pipewire.apply(node_id, self.state)
        except (subprocess.SubprocessError, OSError) as error:
            logger.warning("Applying EQ to node %s failed: %s", node_id, error)
            self.pipewire.node_id = None  # retry on the next poll

    def on_connect(
        self, client: Any, _userdata: Any, _flags: Any, reason: Any, _props: Any = None
    ) -> None:
        if getattr(reason, "is_failure", False):
            logger.error("MQTT connect failed: %s", reason)
            return
        for topic, config in discovery_messages().items():
            client.publish(topic, json.dumps(config), retain=True)
        client.publish(f"{TOPIC}/availability", "online", retain=True)
        client.subscribe(f"{TOPIC}/+/set")
        with self.lock:
            self.publish_state()
        logger.info("Connected to MQTT and published discovery")

    def on_message(self, _client: Any, _userdata: Any, msg: Any) -> None:
        payload = msg.payload.decode("utf-8", "replace")
        with self.lock:
            new_state = handle_command(self.state, msg.topic, payload)
            if new_state == self.state:
                self.publish_state()  # resync a slider HA moved optimistically
                return
            self.state = new_state
            save_state(self.state_file, self.state)
            self.push_filter()
            self.publish_state()
        logger.info("%s=%s -> preset %s", msg.topic, payload, self.state.preset)

    def poll_pipewire(self) -> None:
        node_id = self.pipewire.current_node()
        with self.lock:
            if node_id is None or node_id == self.pipewire.node_id:
                return
            try:
                self.pipewire.adopt(node_id)
            except (subprocess.SubprocessError, OSError) as error:
                logger.warning("Adopting node %s failed: %s", node_id, error)
                return
            self.pipewire.node_id = node_id
            self.push_filter()
        logger.info("Applied EQ to filter node %s", node_id)

    def run(self) -> None:
        if mqtt is None:
            raise SystemExit("paho-mqtt is required")
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id="soundbar-eq-homelab-05"
        )
        client.username_pw_set(self.args.mqtt_user, os.environ.get("MQTT_PASS"))
        client.will_set(f"{TOPIC}/availability", "offline", retain=True)
        client.on_connect = self.on_connect
        client.on_message = self.on_message
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client = client
        client.connect_async(self.args.mqtt_host, self.args.mqtt_port)
        client.loop_start()
        while True:
            self.poll_pipewire()
            time.sleep(self.args.poll_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mqtt-host", required=True)
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--mqtt-user", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--poll-seconds", type=float, default=5.0)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    Daemon(args).run()


if __name__ == "__main__":
    main()
