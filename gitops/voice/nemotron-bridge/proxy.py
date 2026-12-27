"""Speaker identification and transcript guards for the Nemotron bridge.

Identifies the speaker using sherpa-onnx speaker embeddings and prepends
speaker <Name> to transcripts for speaker-dependent commands.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path

try:
    import numpy as np
    import sherpa_onnx
except ImportError:
    np = None  # type: ignore[assignment]
    sherpa_onnx = None  # type: ignore[assignment]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [voice-id] %(message)s",
)
logger = logging.getLogger("voice-id")


def pad_or_tile(
    samples: np.ndarray, target_sec: float = 3.5, rate: int = 16000
) -> np.ndarray:
    """Pad or tile audio samples to target duration to ensure sufficient temporal receptive field."""
    target_samples = int(target_sec * rate)
    if len(samples) >= target_samples:
        return samples
    repeats = int(np.ceil(target_samples / len(samples)))
    return np.tile(samples, repeats)[:target_samples]


class VoiceIdClassifier:
    def __init__(
        self,
        model_path: str | Path,
        profiles_path: str | Path,
        model_url: str | None = None,
    ) -> None:
        self.model_path = Path(model_path)
        self.profiles_path = Path(profiles_path)
        self.model_url = model_url

        self._ensure_model()
        self.config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(self.model_path),
            num_threads=2,
            debug=False,
        )
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(self.config)
        self.profiles: dict[str, np.ndarray] = {}
        self.threshold = 0.35
        self.min_margin = 0.10
        self._load_profiles()

    def _ensure_model(self) -> None:
        if self.model_path.exists():
            return
        if not self.model_url:
            raise FileNotFoundError(
                f"Model not found at {self.model_path} and no model_url provided"
            )
        logger.info(
            f"Model not found at {self.model_path}. Downloading from {self.model_url}..."
        )
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.model_path.with_suffix(".tmp")
        urllib.request.urlretrieve(self.model_url, tmp_path)
        tmp_path.rename(self.model_path)
        logger.info(f"Model downloaded successfully to {self.model_path}")

    def _load_profiles(self) -> None:
        if not self.profiles_path.exists():
            logger.warning(
                f"Profiles file not found at {self.profiles_path}; running with empty profiles."
            )
            return
        with self.profiles_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        self.threshold = float(data.get("threshold", 0.35))
        self.min_margin = float(data.get("min_margin", 0.10))
        self.profiles = {
            name: np.array(vec, dtype=np.float32)
            for name, vec in data.get("speakers", {}).items()
        }
        logger.info(
            f"Loaded {len(self.profiles)} speaker profiles: {list(self.profiles.keys())} "
            f"(threshold: {self.threshold}, min_margin: {self.min_margin})"
        )

    def identify_pcm(
        self, pcm_bytes: bytes, rate: int = 16000
    ) -> tuple[str | None, dict[str, float]]:
        """Identify speaker from 16kHz 16-bit mono PCM bytes."""
        min_samples = int(0.6 * rate)  # minimum 0.6s
        if not self.profiles or len(pcm_bytes) < min_samples * 2:
            return None, {}

        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        # Check energy
        rms = float(np.sqrt(np.mean(samples**2)))
        if rms < 0.003:
            logger.debug(f"Audio energy too low (rms={rms:.5f}); skipping speaker ID")
            return None, {}

        # Pad / tile to 3.5s to ensure full context for the neural network
        processed = pad_or_tile(samples, target_sec=3.5, rate=rate)

        stream = self.extractor.create_stream()
        stream.accept_waveform(rate, processed)
        stream.input_finished()
        vec = np.array(self.extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm < 1e-6:
            return None, {}
        vec /= norm

        scores = {
            name: float(np.dot(vec, centroid))
            for name, centroid in self.profiles.items()
        }
        sorted_scores = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        top_speaker, top_score = sorted_scores[0]
        runner_up_score = sorted_scores[1][1] if len(sorted_scores) > 1 else -1.0
        margin = top_score - runner_up_score

        if top_score >= self.threshold and margin >= self.min_margin:
            logger.info(
                f"Identified speaker: {top_speaker} (score={top_score:.3f}, margin={margin:.3f})"
            )
            return top_speaker, scores

        logger.info(
            f"Ambiguous or unknown speaker: top={top_speaker} ({top_score:.3f}), "
            f"runner_up=({runner_up_score:.3f}, margin={margin:.3f}, thresh={self.threshold})"
        )
        return None, scores


def normalize_transcript(text: str) -> str:
    """Lowercase, drop sentence punctuation, collapse whitespace."""
    clean = text.strip().lower()
    for punct in ".!?,;:":
        clean = clean.replace(punct, "")
    return " ".join(clean.split())


# Exact normalized transcripts that are observed Whisper hallucinations, never
# legitimate commands. Keep this tight: short real commands ("Stop.") must
# keep working, and bare wake-word echoes stay untouched so a lone
# "Hey Jarvis" still gets its normal acknowledgement.
_GARBAGE_DENYLIST = frozenset(
    {
        "stu",
        "control",
        "further",
        "chew away",
        "say something",
        "today whoever",
        "you wait hey jarvis who am i",
        "govee",
        "govee v",
    }
)


def is_garbage_transcript(text: str) -> bool:
    """Detect non-speech Whisper hallucinations that must not reach HA.

    A garbage turn still runs the full pipeline and speaks a confabulated
    reply, which the mic picks up again (self-talk loop). Dropping here is
    safe: HA treats the resulting empty transcript as an abandoned turn and
    stays silent.
    """
    clean = normalize_transcript(text)
    if not clean:
        return True
    tokens = [tok.strip(",.") for tok in clean.split()]
    tokens = [tok for tok in tokens if tok]
    if len(tokens) >= 3 and len(set(tokens)) == 1:
        return True
    return clean in _GARBAGE_DENYLIST


def format_transcript_with_speaker(transcript: str, speaker: str | None) -> str:
    """Format transcript with speaker context when relevant.

    For speaker-dependent commands (identity queries and music playback),
    prepends 'speaker <Name>' so Home Assistant's conversation triggers
    and HassIL sentences match and extract the speaker slot cleanly.
    For standard home control commands (e.g. lights, climate, sensors),
    leaves the transcript unaltered so Home Assistant's built-in local intent
    engine matches deterministically without waking the LLM.
    """
    if not speaker:
        return transcript

    clean = transcript.strip().rstrip(".!?").lower()

    # Music requests: "play ...", "put on ...", "put some ... on",
    # "listen to ...". Each prefix mirrors a sentence in
    # home-assistant/automations/jarvis_voice_music_playback.yaml; keep them
    # in sync (see test_speaker_prefix_covers_automation_commands).
    music_prefixes = ("play ", "put on ", "put some ", "listen to ")
    is_music = any(clean.startswith(p) for p in music_prefixes)

    # Identity requests: "who am i", "who is speaking", etc. Each phrase
    # mirrors a command in
    # home-assistant/automations/jarvis_voice_identity.yaml; keep them in
    # sync (see test_speaker_prefix_covers_automation_commands).
    identity_phrases = (
        "who am i",
        "who is speaking",
        "who is this",
        "what is my name",
        "what's my name",
        "who's speaking",
        "do you know who i am",
        "do you know who this is",
        "can you tell who i am",
        "are you able to tell who is speaking",
        "who do you think i am",
        "who are you speaking to",
        "who is talking",
    )
    is_identity = any(phrase in clean for phrase in identity_phrases)

    if is_music or is_identity:
        body = transcript.strip().rstrip(".!?")
        return f"speaker {speaker} {body}"

    return transcript
