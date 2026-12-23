"""Parse each distinct YAML text once across tests that reload one tree."""

from __future__ import annotations

import pickle
from collections.abc import Iterator
from functools import cache
from typing import Any
from unittest import mock

import yaml

_safe_load_all = yaml.safe_load_all


@cache
def _parsed(text: str) -> bytes:
    return pickle.dumps(list(_safe_load_all(text)))


def _load(text: Any) -> Iterator[Any]:
    if not isinstance(text, str):
        return _safe_load_all(text)
    # A fresh copy per call: callers may edit what they load.
    return iter(pickle.loads(_parsed(text)))


def cached_yaml():
    """Patch `yaml.safe_load_all` with the same parser behind a cache.

    The website verifier parses every site for base and head, so its tests
    spent minutes of CI rereading identical files with PyYAML's Python parser.
    """
    return mock.patch.object(yaml, "safe_load_all", _load)
