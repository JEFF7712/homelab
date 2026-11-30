"""The NATTEN names allin1 1.1.0 imports, on NATTEN 0.17.

allin1 calls natten1dqkrpb/natten1dav (and the 2D pair), which NATTEN
renamed to na1d_qk/na1d_av with the bias as a keyword. Both take
(batch, heads, length, dim) tensors and run the same libnatten kernels, so
these are the wrappers NATTEN 0.15-0.16 shipped before dropping them.
Import this module before allin1.
"""

from __future__ import annotations

from typing import Any

import natten.functional as functional


def natten1dqkrpb(
    query: Any, key: Any, rpb: Any, kernel_size: int, dilation: int
) -> Any:
    return functional.na1d_qk(query, key, kernel_size, dilation, rpb=rpb)


def natten1dav(attn: Any, value: Any, kernel_size: int, dilation: int) -> Any:
    return functional.na1d_av(attn, value, kernel_size, dilation)


def natten2dqkrpb(
    query: Any, key: Any, rpb: Any, kernel_size: int, dilation: int
) -> Any:
    return functional.na2d_qk(query, key, kernel_size, dilation, rpb=rpb)


def natten2dav(attn: Any, value: Any, kernel_size: int, dilation: int) -> Any:
    return functional.na2d_av(attn, value, kernel_size, dilation)


for _function in (natten1dqkrpb, natten1dav, natten2dqkrpb, natten2dav):
    if not hasattr(functional, _function.__name__):
        setattr(functional, _function.__name__, _function)
