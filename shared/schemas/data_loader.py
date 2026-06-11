"""
shared/schemas/data_loader.py

Cached JSON dataset loader.  Datasets live under <project_root>/data/.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from shared.logging import get_logger

logger = get_logger(__name__)

_REGISTRY: dict[str, str] = {
    "venues":    "venues.json",
    "food":      "food.json",
    "schedules": "schedules.json",
}

# Resolves to <project_root>/data regardless of cwd
_DATA_DIR = Path(__file__).parent.parent.parent / "data"


@lru_cache(maxsize=None)
def _load_cached(name: str) -> Any:
    if name not in _REGISTRY:
        raise KeyError(
            f"Unknown dataset '{name}'. Available: {list(_REGISTRY)}"
        )
    path = _DATA_DIR / _REGISTRY[name]
    if not path.exists():
        raise RuntimeError(f"Data file missing: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Malformed JSON in {path}: {exc}") from exc
    logger.info("Loaded dataset '%s' (%d records)", name, len(data))
    return data


def load_data(name: str) -> Any:
    """Return the cached dataset for *name*."""
    return _load_cached(name)