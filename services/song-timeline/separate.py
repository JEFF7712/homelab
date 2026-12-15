"""The event streams' finer separations, on the vendored architectures (uvr/):

- BS-RoFormer SW (jarredou): bass, drums, other, vocals, guitar, piano from
  the mix, cleaner than htdemucs_6s.
- MDX23C DrumSep (aufr33, jarredou): kick, snare, toms, hh, ride, crash from
  the drums stem.

Weights and configs are baked by fetch_weights.py under MODELS. Inference
follows python-audio-separator 0.49.1 (mdxc_separator.demix): RoFormer chunks
overlap-add under a Hamming window, MDX23C chunks average.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import torch
import yaml
from scipy.signal import windows
from uvr.bs_roformer import BSRoformer
from uvr.tfc_tdf_v3 import TFC_TDF_net

MODELS = Path(os.environ.get("SEPARATION_WEIGHTS", "/models/separation"))
ROFORMER = ("BS-Roformer-SW.ckpt", "BS-Roformer-SW.yaml")
DRUMSEP = ("MDX23C-DrumSep-aufr33-jarredou.ckpt", "config_drumsep_mdx23c.yaml")
SAMPLE_RATE = 44100


class _Loader(yaml.SafeLoader):
    """Safe loading plus the !!python/tuple tags the configs use."""


_Loader.add_constructor(
    "tag:yaml.org,2002:python/tuple",
    lambda loader, node: tuple(loader.construct_sequence(node)),
)


def config(name: str) -> dict[str, Any]:
    return yaml.load((MODELS / name).read_text(), Loader=_Loader)  # noqa: S506


def _attrs(value: Any) -> Any:
    if isinstance(value, dict):
        return SimpleNamespace(**{k: _attrs(v) for k, v in value.items()})
    return value


def _load(model: torch.nn.Module, weights: str, device: str) -> torch.nn.Module:
    """Move the model first and load its checkpoint onto the device: the
    worker's 6 GiB limit has no room for two CPU copies of 0.7 GB weights."""
    model = model.to(device)
    model.load_state_dict(
        torch.load(MODELS / weights, map_location=device, weights_only=True)
    )
    return model


class Separator:
    """One loaded model and its stem names."""

    def __init__(
        self,
        model: torch.nn.Module,
        cfg: dict[str, Any],
        device: str,
        overlap: int | None = None,
    ):
        self.model = model.to(device).eval()
        self.cfg = cfg
        self.device = device
        self.stems: list[str] = list(cfg["training"]["instruments"])
        self.overlap = overlap or int(cfg["inference"]["num_overlap"])

    @classmethod
    def roformer(cls, device: str) -> Separator:
        weights, name = ROFORMER
        cfg = config(name)
        model = _load(BSRoformer(**cfg["model"]), weights, device)
        return cls(model, cfg, device)

    @classmethod
    def drumsep(cls, device: str, overlap: int | None = None) -> Separator:
        weights, name = DRUMSEP
        cfg = config(name)
        model = _load(TFC_TDF_net(_attrs(cfg), device=device), weights, device)
        return cls(model, cfg, device, overlap)

    def __call__(
        self, mix: np.ndarray, keep: tuple[str, ...] | None = None
    ) -> dict[str, np.ndarray]:
        """Stereo (2, samples) at SAMPLE_RATE to {stem: (2, samples)}, only
        the stems in keep (RoFormer accumulates just those)."""
        audio = torch.tensor(np.ascontiguousarray(mix, dtype=np.float32))
        names = list(keep) if keep else self.stems
        # Full precision: on the T600 fp16 autocast ran RoFormer three times
        # slower and DrumSep produced non-finite samples (lab, 2026-12-14).
        with torch.no_grad():
            if isinstance(self.model, BSRoformer):
                out = self._roformer(audio, [self.stems.index(n) for n in names])
            else:
                out = self._mdxc(audio)[[self.stems.index(n) for n in names]]
        return dict(zip(names, out.numpy(), strict=True))

    def _roformer(self, mix: torch.Tensor, keep: list[int]) -> torch.Tensor:
        hop = int(self.cfg["model"]["stft_hop_length"])
        chunk = hop * (int(self.cfg["inference"]["dim_t"]) - 1)
        step = chunk // self.overlap
        length = mix.shape[-1]
        starts = []
        for offset in range(0, length, step):
            if offset + chunk >= length:
                tail = max(length - chunk, 0)
                if not starts or starts[-1] != tail:
                    starts.append(tail)
                break
            starts.append(offset)
        window = torch.tensor(windows.hamming(chunk), dtype=torch.float32)
        result = torch.zeros((len(keep), *mix.shape))
        # One weight per sample: the window is the same for every stem and
        # channel, so a full-size counter would only double the memory.
        counter = torch.zeros(length)
        for start in starts:
            part = mix[:, start : start + chunk]
            x = self.model(part.unsqueeze(0).to(self.device))[0][keep].float().cpu()
            n = min(part.shape[-1], x.shape[-1], chunk)
            result[..., start : start + n] += x[..., :n] * window[:n]
            counter[start : start + n] += window[:n]
        return result / counter.clamp(min=1e-10)

    def _mdxc(self, mix: torch.Tensor) -> torch.Tensor:
        chunk = int(self.cfg["audio"]["hop_length"]) * (
            int(self.cfg["inference"]["dim_t"]) - 1
        )
        overlap = self.overlap
        hop = chunk // overlap
        length = mix.shape[-1]
        pad = hop - (length - chunk) % hop
        padded = torch.cat(
            [
                torch.zeros(2, chunk - hop),
                mix,
                torch.zeros(2, pad + chunk - hop),
            ],
            1,
        )
        chunks = padded.unfold(1, chunk, hop).transpose(0, 1)
        out = torch.zeros((len(self.stems), *padded.shape))
        for i, part in enumerate(chunks):
            x = self.model(part.unsqueeze(0).to(self.device))[0].float().cpu()
            out[..., i * hop : i * hop + chunk] += x
        out /= overlap
        return out[..., chunk - hop : -(pad + chunk - hop)]
