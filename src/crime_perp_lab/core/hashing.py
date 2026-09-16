"""Deterministic config hashing utilities."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def config_hash(config: dict[str, Any]) -> str:
    """Deterministic 12-char hex hash of a strategy config dict.

    Floats are rounded to 8 decimal places. Keys are sorted.
    """
    def _normalize(v: Any) -> Any:
        if isinstance(v, float):
            return round(v, 8)
        if isinstance(v, dict):
            return {k: _normalize(val) for k, val in v.items()}
        if isinstance(v, (list, tuple)):
            return [_normalize(item) for item in v]
        return v

    normalized = _normalize(config)
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]
