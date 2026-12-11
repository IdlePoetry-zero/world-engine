"""Author values."""

from __future__ import annotations

import hashlib
import json
from . import _canonical_component_compatibility

def author_value_hash(value: object | None, *, component_name: str | None = None) -> str:
    """Hash one canonical author-managed component value for compare-and-swap edits."""
    canonical_value = _canonical_component_compatibility(component_name, value)
    encoded = json.dumps(
        canonical_value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
