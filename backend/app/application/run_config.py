"""Canonical JSON encoding for persisted generation inputs."""

import json
from collections.abc import Mapping


def canonical_run_config(value: Mapping[str, object]) -> str:
    if not isinstance(value, Mapping):
        raise ValueError("config must be a JSON object")
    return json.dumps(
        dict(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    )
