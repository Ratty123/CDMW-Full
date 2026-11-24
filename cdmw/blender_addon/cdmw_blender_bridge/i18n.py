"""Interface text for the CDMW Bridge add-on, wrapped for later translation.

`tr()` looks a source string up in `strings/<language>.json` when that
catalog exists and falls back to the English source. Catalogs ship with the
post-Phase-2 localization pass; until then every string is English.
"""

from __future__ import annotations

import json
from pathlib import Path

_catalog: dict[str, str] | None = None


def _language() -> str:
    try:
        import bpy

        return str(bpy.context.preferences.view.language or "en_US").split("_")[0].lower()
    except Exception:  # noqa: BLE001 - outside Blender, or before preferences exist
        return "en"


def _load() -> dict[str, str]:
    global _catalog
    if _catalog is None:
        path = Path(__file__).with_name("strings") / f"{_language()}.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            _catalog = {str(k): str(v) for k, v in payload.items()} if isinstance(payload, dict) else {}
        except (OSError, ValueError):
            _catalog = {}
    return _catalog


def tr(text: str, **values: object) -> str:
    result = _load().get(text, text)
    return result.format(**values) if values else result
