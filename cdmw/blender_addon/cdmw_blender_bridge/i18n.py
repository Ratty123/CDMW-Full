"""Interface text for the CDMW Bridge add-on.

`tr()` looks a source string up in `strings/<catalog>.json` and falls back to the English
source. The catalogs carry the CDMW app's names (`de`, `es-419`, `es-ES`, `fr`, `it`, `ja`,
`ko`, `pl`, `pt-BR`, `tr`, `zh-Hans`, `zh-Hant`); `catalog_for` maps Blender's language
preference onto them. Blender's own list has one Spanish (`es`), so it maps to `es-ES`; a
Latin American region from the effective locale (for example `es_MX`) maps to `es-419`.
English needs no file.
"""

from __future__ import annotations

import json
from pathlib import Path

#: Marks text that is translated already. Without it Blender takes the German "Links" for the English word
#: and translates it once more.
TEXT_CONTEXT = "CDMW"

_catalog: dict[str, str] | None = None

_DIRECT = frozenset({"de", "fr", "it", "ja", "ko", "pl", "tr"})
_TRADITIONAL_REGIONS = frozenset({"tw", "hk", "mo"})
_IBERIAN_SPANISH = frozenset({"", "es"})


def catalog_for(code: str) -> str | None:
    """Return the catalog name for a Blender language code, or None for English."""
    parts = str(code or "").replace("-", "_").lower().split("_")
    language = parts[0]
    rest = parts[1:]
    if language in _DIRECT:
        return language
    if language == "pt":
        return "pt-BR"
    if language == "es":
        return "es-ES" if (rest[0] if rest else "") in _IBERIAN_SPANISH else "es-419"
    if language == "zh":
        return "zh-Hant" if ("hant" in rest or any(part in _TRADITIONAL_REGIONS for part in rest)) else "zh-Hans"
    return None


def _language() -> str:
    try:
        import bpy

        view = bpy.context.preferences.view
        if not getattr(view, "use_translate_interface", True):
            return ""
        code = str(view.language or "")
        if code.upper() in {"", "DEFAULT"}:
            code = str(bpy.app.translations.locale or "")
        return code
    except Exception:  # noqa: BLE001 - outside Blender, or before preferences exist
        return ""


def _load() -> dict[str, str]:
    global _catalog
    if _catalog is None:
        _catalog = {}
        name = catalog_for(_language())
        if name:
            path = Path(__file__).with_name("strings") / f"{name}.json"
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    _catalog = {str(k): str(v) for k, v in payload.items()}
            except (OSError, ValueError):
                _catalog = {}
    return _catalog


def tr(text: str, **values: object) -> str:
    result = _load().get(text, text)
    return result.format(**values) if values else result
