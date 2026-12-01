"""Render Spotify playback with low-latency Spotify API polling and HA fallback."""

from __future__ import annotations

import argparse
import json
import os
import signal
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from fireworks_audio import FireworksAudio
from ha_publish import (
    ACTIVE_MODE_ENTITY,
    LAPTOP_PLAYBACK_ENTITY,
    StatePublisher,
    active_mode_state,
    laptop_playback_state,
)
from ha_source import (
    ArtworkCache,
    HomeAssistantSource,
    HybridPlaybackSource,
    parse_push_message,
)
from modes import (
    BlankRenderer,
    ClockWeatherRenderer,
    FireworksRenderer,
    HomelabRenderer,
    LedFxReceiver,
    LedFxRenderer,
    LifeRenderer,
    MultiplayerArcadeRenderer,
    PhysicsRenderer,
    PrintProgressRenderer,
    PrometheusSource,
    RetroArcadeRenderer,
    SpotifyVinylRenderer,
    VisualizerRenderer,
)
from modes.base import HAState, PlaybackState, RenderContext
from spotify_matrix_streamer import (
    SpotifyClient,
    TCPMatrixStreamer,
    write_private_file,
)
from web_controller import MultiplayerHub, start_background_server

SPOTIFY_VINYL_BRIGHTNESS = 0.7
FRAME_TIME_WINDOW_S = 60.0


class RecentMax:
    """Maximum of the samples recorded within a trailing time window."""

    def __init__(self, window: float) -> None:
        self.window = window
        self._samples: deque[tuple[float, float]] = deque()

    def add(self, at: float, value: float) -> None:
        while self._samples and self._samples[-1][1] <= value:
            self._samples.pop()
        self._samples.append((at, value))

    def value(self, now: float) -> float:
        while self._samples and self._samples[0][0] < now - self.window:
            self._samples.popleft()
        return self._samples[0][1] if self._samples else 0.0


def effective_brightness(mode: str, configured_brightness: float) -> float:
    if mode == "Off" or mode == "Laptop":
        return 0.0
    if mode == "Spotify":
        return SPOTIFY_VINYL_BRIGHTNESS
    return configured_brightness


def select_active_mode(
    ha_state: HAState, spotify_state: PlaybackState, now: float
) -> str:
    """Resolve the HA mode selection, including Auto, to a renderer name."""
    if not ha_state.power or ha_state.mode == "Off":
        return "Off"
    if ha_state.mode != "Auto":
        return ha_state.mode
    if ha_state.music_mode:
        return "LedFx"
    if ha_state.printer.showing(now):
        return "3D Print"
    if spotify_state.available and spotify_state.playing:
        return "Spotify"
    return "Clock & Weather"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ha-url", default=os.getenv("HASS_URL", "http://10.0.40.13:8123")
    )
    parser.add_argument(
        "--ha-token-file",
        default=os.getenv("HASS_TOKEN_FILE"),
        type=Path,
        required=not bool(os.getenv("HASS_TOKEN_FILE")),
    )
    parser.add_argument(
        "--entity",
        default=os.getenv(
            "SPOTIFY_ENTITY", "media_player.spotify_rupan,media_player.bedroom_speaker"
        ),
    )
    parser.add_argument(
        "--power-entity",
        default=os.getenv("POWER_ENTITY", "input_boolean.bedroom_matrix_power"),
    )
    parser.add_argument(
        "--mode-entity",
        default=os.getenv("MODE_ENTITY", "input_select.bedroom_matrix_mode"),
    )
    parser.add_argument(
        "--brightness-entity",
        default=os.getenv("BRIGHTNESS_ENTITY") or None,
    )
    parser.add_argument(
        "--weather-entity",
        default=os.getenv("WEATHER_ENTITY", "weather.forecast_home"),
    )
    parser.add_argument(
        "--music-mode-entity",
        default=os.getenv("MUSIC_MODE_ENTITY", "input_boolean.bedroom_music_mode"),
    )
    parser.add_argument(
        "--cycle-entity",
        default=os.getenv("CYCLE_ENTITY", "input_boolean.bedroom_matrix_cycle"),
    )
    parser.add_argument(
        "--fireworks-audio-host", default=os.getenv("FIREWORKS_AUDIO_HOST")
    )
    parser.add_argument(
        "--printer-prefix",
        default=os.getenv("PRINTER_PREFIX", "a1_03900d642327265"),
        help="Bambu Lab sensor object-id prefix; empty disables print tracking",
    )
    parser.add_argument(
        "--ledfx-port",
        type=int,
        default=int(os.getenv("LEDFX_PORT", "4048")),
    )
    parser.add_argument("--spotify-client-id", default=os.getenv("SPOTIFY_CLIENT_ID"))
    parser.add_argument(
        "--spotify-client-secret", default=os.getenv("SPOTIFY_CLIENT_SECRET")
    )
    parser.add_argument(
        "--spotify-refresh-token", default=os.getenv("SPOTIFY_REFRESH_TOKEN")
    )
    parser.add_argument(
        "--spotify-poll-interval",
        type=float,
        default=float(os.getenv("SPOTIFY_POLL_INTERVAL", "3.0")),
    )
    parser.add_argument(
        "--spotify-poll-interval-paused",
        type=float,
        default=float(os.getenv("SPOTIFY_POLL_INTERVAL_PAUSED", "15.0")) or None,
    )
    parser.add_argument(
        "--spotify-poll-interval-idle",
        type=float,
        default=float(os.getenv("SPOTIFY_POLL_INTERVAL_IDLE", "30.0")),
    )
    parser.add_argument(
        "--spotify-token-cache",
        type=Path,
        default=Path(
            os.getenv(
                "SPOTIFY_TOKEN_CACHE",
                str(Path.home() / ".cache" / "spotify_matrix_token.json"),
            )
        ),
    )
    parser.add_argument("--pico-ip", default="10.0.20.136")
    parser.add_argument(
        "--prometheus-url",
        default=os.getenv(
            "PROMETHEUS_URL",
            "http://kube-prometheus-stack-prometheus.observability.svc.cluster.local:9090",
        ),
    )
    parser.add_argument("--port", type=int, default=9999)
    parser.add_argument(
        "--web-port",
        type=int,
        default=int(os.getenv("WEB_PORT", "8000")),
        help="Port for the mobile web controller HTTP & WebSocket server",
    )
    parser.add_argument("--fps", type=float, default=20)

    parser.add_argument("--rotation-speed", type=float, default=45)
    parser.add_argument("--brightness", type=float, default=0.7)
    parser.add_argument("--stale-after", type=float, default=120)
    parser.add_argument("--duration", type=float)
    parser.add_argument("--stats-file", type=Path)
    parser.add_argument("--health-file", type=Path)
    args = parser.parse_args()
    if (
        not 1 <= args.fps <= 60
        or not 0 <= args.brightness <= 1
        or args.stale_after <= 0
        or (args.duration is not None and args.duration <= 0)
        or args.spotify_poll_interval <= 0
        or (
            args.spotify_poll_interval_paused is not None
            and args.spotify_poll_interval_paused <= 0
        )
        or args.spotify_poll_interval_idle <= 0
    ):
        parser.error(
            "Invalid FPS, brightness, stale timeout, poll interval, or duration"
        )
    try:
        token = args.ha_token_file.read_text().strip()
        ha_source = HomeAssistantSource(
            base_url=args.ha_url,
            token=token,
            entity=args.entity,
            power_entity=args.power_entity,
            mode_entity=args.mode_entity,
            brightness_entity=args.brightness_entity,
            weather_entity=args.weather_entity,
            music_mode_entity=args.music_mode_entity,
            cycle_entity=args.cycle_entity,
            fireworks_audio_entity="input_boolean.bedroom_matrix_fireworks_audio",
            fireworks_volume_entity="input_number.bedroom_matrix_fireworks_volume",
            fireworks_delay_entity="input_number.bedroom_matrix_fireworks_delay",
            printer_prefix=args.printer_prefix or None,
            stale_after=args.stale_after,
        )
    except (OSError, ValueError) as error:
        parser.error(f"Cannot configure HA source ({type(error).__name__})")

    if args.spotify_client_id and args.spotify_client_secret:
        spotify_client = SpotifyClient(
            client_id=args.spotify_client_id,
            client_secret=args.spotify_client_secret,
            redirect_uri="http://127.0.0.1:8888/callback",
            token_cache=args.spotify_token_cache,
            refresh_token=args.spotify_refresh_token,
        )
        source: HomeAssistantSource | HybridPlaybackSource = HybridPlaybackSource(
            ha_source=ha_source,
            spotify_client=spotify_client,
            poll_interval_playing=args.spotify_poll_interval,
            poll_interval_paused=args.spotify_poll_interval_paused,
            poll_interval_idle=args.spotify_poll_interval_idle,
        )
        paused_info = (
            f"; paused: {args.spotify_poll_interval_paused:g}s"
            if args.spotify_poll_interval_paused
            else ""
        )
        print(
            f"Playback source: Hybrid (Spotify API primary at {args.spotify_poll_interval:g}s{paused_info} + HA fallback)",
            flush=True,
        )
    else:
        source = ha_source
        print(
            f"Playback source: Home Assistant events only ({args.entity})",
            flush=True,
        )

    # The active mode and the laptop's player, back to Home Assistant.
    publisher = StatePublisher(args.ha_url, token)
    publisher.set(LAPTOP_PLAYBACK_ENTITY, *laptop_playback_state(None))
    publisher.start()

    multiplayer_hub = MultiplayerHub()
    if isinstance(source, HybridPlaybackSource):
        hybrid = source

        def on_playback(data: dict[str, Any] | None) -> None:
            hybrid.apply_push(None if data is None else parse_push_message(data))
            publisher.set(LAPTOP_PLAYBACK_ENTITY, *laptop_playback_state(data))

        multiplayer_hub.on_playback = on_playback
    ledfx_receiver = LedFxReceiver(port=args.ledfx_port)
    ledfx_receiver.start()
    visualizer = VisualizerRenderer(audio_source=ledfx_receiver.get_latest_audio)
    ledfx_mode = LedFxRenderer(receiver=ledfx_receiver, fallback_renderer=visualizer)
    prometheus = PrometheusSource(args.prometheus_url)

    retro_arcade_renderer = RetroArcadeRenderer()
    multiplayer_renderer = MultiplayerArcadeRenderer(multiplayer_hub)

    fireworks_renderer = FireworksRenderer()
    renderers = {
        "Off": BlankRenderer(),
        "Spotify": SpotifyVinylRenderer(),
        "Clock & Weather": ClockWeatherRenderer(),
        "AI Arcade": retro_arcade_renderer,
        "Retro Arcade": retro_arcade_renderer,
        "Game of Life": LifeRenderer(),
        "Arcade": multiplayer_renderer,
        "2-Player Arcade": multiplayer_renderer,
        "Visualizer": ledfx_mode,
        "LedFx": ledfx_mode,
        "Physics": PhysicsRenderer(),
        "Fireworks": fireworks_renderer,
        "Homelab Dashboards": HomelabRenderer(prometheus),
        "3D Print": PrintProgressRenderer(),
    }

    fireworks_audio = FireworksAudio(args.fireworks_audio_host)
    cache = ArtworkCache(source)
    streamer = TCPMatrixStreamer(
        args.pico_ip,
        args.port,
        max_in_flight=4,
        keepalive_interval=None if args.duration else 4.0,
    )
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    start_background_server(
        multiplayer_hub, host="0.0.0.0", port=args.web_port, stop_event=stop
    )

    frame_interval = 1.0 / args.fps
    started = last_tick = next_frame_at = time.monotonic()
    last_ack = last_health = 0.0
    max_frame_ms = 0.0
    recent_frame_ms = RecentMax(FRAME_TIME_WINDOW_S)
    last_title = ""
    last_playing: bool | None = None
    last_mode: str | None = None
    last_power: bool | None = None
    last_published_mode: tuple[str, str] | None = None
    print(
        f"Target Pico: {args.pico_ip}:{args.port}; {args.fps:g} FPS",
        flush=True,
    )
    source.start()
    prometheus.start()
    try:
        while not stop.is_set():
            tick = time.monotonic()
            dt = tick - last_tick
            if args.duration and tick - started >= args.duration:
                break

            spotify_state = source.snapshot()
            ha_state = source.hub_state()

            art = cache.get(
                spotify_state.artwork_url if spotify_state.available else ""
            )
            upcoming = getattr(source, "upcoming_artwork", None)
            if upcoming is not None:
                cache.prefetch(upcoming())

            active_mode = select_active_mode(ha_state, spotify_state, time.time())
            if (active_mode, ha_state.mode) != last_published_mode:
                last_published_mode = (active_mode, ha_state.mode)
                publisher.set(
                    ACTIVE_MODE_ENTITY, *active_mode_state(active_mode, ha_state.mode)
                )

            if ha_state.power != last_power:
                power_str = "ON" if ha_state.power else "OFF"
                print(f"[Hub] Power: {power_str}", flush=True)
                last_power = ha_state.power

            if active_mode != last_mode:
                print(f"[Hub] Mode: {active_mode} (HA: {ha_state.mode})", flush=True)
                last_mode = active_mode
                target_renderer = renderers.get(active_mode)
                if target_renderer and hasattr(target_renderer, "reset"):
                    try:
                        target_renderer.reset()
                    except Exception:
                        pass
                if target_renderer and hasattr(target_renderer, "reset_rotation"):
                    try:
                        target_renderer.reset_rotation()
                    except Exception:
                        pass

            audio_active = (
                active_mode == "Fireworks"
                and ha_state.connected
                and ha_state.fireworks_audio
                and not ha_state.music_mode
            )
            fireworks_audio.update(audio_active, ha_state.fireworks_volume, [], tick)

            if active_mode == "Laptop":
                if streamer.sock is not None:
                    print(
                        "[Matrix] Mode is Laptop: yielding TCP port 9999 to direct client",
                        flush=True,
                    )
                    streamer.close()
                if args.health_file and tick - last_health >= 2:
                    write_private_file(
                        args.health_file,
                        json.dumps(
                            {
                                "updated_at": time.time(),
                                "ready": source.connected,
                                "mode": active_mode,
                                "fireworks_audio": {
                                    "active": fireworks_audio.active,
                                    "sent": fireworks_audio.sent,
                                    "errors": fireworks_audio.errors,
                                },
                                "power": ha_state.power,
                                "brightness": 0.0,
                                "metadata_available": spotify_state.available,
                                "artwork_ready": False,
                                "frames": streamer.frames,
                                "skipped_frames": streamer.skipped_frames,
                                "dropped_frames": streamer.dropped_frames,
                                "receiver": streamer.receiver_stats,
                                "protocol": streamer.protocol,
                                "failures": streamer.failures,
                                "max_frame_ms": round(recent_frame_ms.value(tick), 2),
                                "provider": getattr(
                                    source, "active_provider", "home_assistant"
                                ),
                            }
                        ),
                    )
                    last_health = tick
                last_tick = tick
                next_frame_at += frame_interval
                after = time.monotonic()
                if next_frame_at < after:
                    next_frame_at = after
                else:
                    stop.wait(next_frame_at - after)
                continue

            if active_mode == "Spotify":
                if spotify_state.title != last_title:
                    provider = getattr(source, "active_provider", "ha").upper()
                    print(
                        f"[{provider}] Track: {spotify_state.title} | {spotify_state.artist}",
                        flush=True,
                    )
                    last_title = spotify_state.title
                if spotify_state.playing != last_playing and spotify_state.available:
                    status_str = "Playing" if spotify_state.playing else "Paused"
                    provider = getattr(source, "active_provider", "ha").upper()
                    print(f"[{provider}] Playback: {status_str}", flush=True)
                    last_playing = spotify_state.playing

            renderer = renderers.get(active_mode, renderers["Clock & Weather"])
            configured_brightness = (
                ha_state.brightness
                if ha_state.brightness is not None
                else args.brightness
            )
            brightness = effective_brightness(active_mode, configured_brightness)
            ctx = RenderContext(
                tick=tick,
                dt=dt,
                ha_state=ha_state,
                spotify_state=spotify_state,
                spotify_art=art,
                brightness=brightness,
                rotation_speed=args.rotation_speed,
            )
            frame = renderer.render(ctx, size=64)

            if active_mode == "Fireworks":
                events = list(fireworks_renderer.show.sounds)
                fireworks_renderer.show.sounds.clear()
                fireworks_audio.update(
                    audio_active, ha_state.fireworks_volume, events, tick
                )
                frame = fireworks_audio.delay(frame, tick, ha_state.fireworks_delay)
            streamer.send_frame(frame, brightness=brightness)
            last_ack = streamer.last_ack
            frame_ms = (time.monotonic() - tick) * 1000
            max_frame_ms = max(max_frame_ms, frame_ms)
            recent_frame_ms.add(tick, frame_ms)

            if args.health_file and tick - last_health >= 2:
                write_private_file(
                    args.health_file,
                    json.dumps(
                        {
                            "updated_at": time.time(),
                            "ready": source.connected
                            and (last_ack > tick - 10 or active_mode == "Laptop"),
                            "mode": active_mode,
                            "fireworks_audio": {
                                "active": fireworks_audio.active,
                                "sent": fireworks_audio.sent,
                                "errors": fireworks_audio.errors,
                            },
                            "power": ha_state.power,
                            "brightness": brightness,
                            "metadata_available": spotify_state.available,
                            "artwork_ready": art is not None,
                            "frames": streamer.frames,
                            "skipped_frames": streamer.skipped_frames,
                            "dropped_frames": streamer.dropped_frames,
                            "receiver": streamer.receiver_stats,
                            "protocol": streamer.protocol,
                            "failures": streamer.failures,
                            "max_frame_ms": round(recent_frame_ms.value(tick), 2),
                            "provider": getattr(
                                source, "active_provider", "home_assistant"
                            ),
                        }
                    ),
                )
                last_health = tick
            last_tick = tick
            next_frame_at += frame_interval
            after = time.monotonic()
            if next_frame_at < after:
                next_frame_at = after
            else:
                stop.wait(next_frame_at - after)
    finally:
        elapsed = time.monotonic() - started
        spotify_state = source.snapshot()
        ha_state = source.hub_state()
        source_connected = source.connected
        fireworks_audio.close()
        streamer.close()
        ledfx_receiver.stop()
        prometheus.close()
        publisher.close()
        source.close()
        cache.close()
        stats = {
            "source": getattr(source, "active_provider", "home_assistant"),
            "seconds": elapsed,
            "acknowledged_frames": streamer.frames,
            "skipped_frames": streamer.skipped_frames,
            "dropped_frames": streamer.dropped_frames,
            "receiver": streamer.receiver_stats,
            "protocol": streamer.protocol,
            "failures": streamer.failures,
            "displayed_fps": streamer.frames / elapsed if elapsed > 0 else 0,
            "max_frame_ms": max_frame_ms,
            "entity_available": spotify_state.available,
            "connected": source_connected,
            "mode": last_mode,
            "power": ha_state.power,
            "brightness": ha_state.brightness,
        }
        if args.stats_file:
            write_private_file(args.stats_file, json.dumps(stats, indent=2) + "\n")
        print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    main()
