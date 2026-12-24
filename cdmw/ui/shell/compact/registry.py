"""Stable compact labels layered over the shell's existing tool keys."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CompactToolSpec:
    key: str
    label: str
    category: str
    icon: str


COMPACT_CATEGORY_ORDER = ("Find", "Make", "My mods", "Look things up")

COMPACT_TOOL_SPECS = (
    CompactToolSpec("archive_browser", "Browse Archives", "Find", "folder"),
    CompactToolSpec("model_library", "Model Library", "Find", "model"),
    CompactToolSpec("new_item_studio", "Create New Item", "Make", "add"),
    CompactToolSpec("mesh_editor", "Mesh Editor", "Make", "mesh"),
    CompactToolSpec("textures", "Textures", "Make", "brush"),
    CompactToolSpec("item_icons", "Item Icons", "Make", "image"),
    # Speed & Prefabs was dissolved into Motion & Combat (Moves & Speed);
    # `speed_prefabs` still resolves for the AI tools (`speed_prefabs/hosting.py`).
    CompactToolSpec("placement_studio", "Motion & Combat", "Make", "person"),
    CompactToolSpec("audio_studio", "Audio & Voiceover", "Make", "audio"),
    CompactToolSpec("translation_studio", "Edit Translations", "Make", "globe"),
    CompactToolSpec("saved_work", "Drafts & Mods", "My mods", "layers"),
    CompactToolSpec("mod_management", "Mod Management", "My mods", "package"),
    CompactToolSpec("research", "Asset Research", "Look things up", "book"),
    CompactToolSpec("text_search", "Search File Text", "Look things up", "search"),
    CompactToolSpec("format_explorer", "Inspect File Formats", "Look things up", "document"),
)

_COMPACT_TOOL_SPECS_BY_KEY = {spec.key: spec for spec in COMPACT_TOOL_SPECS}
if len(_COMPACT_TOOL_SPECS_BY_KEY) != len(COMPACT_TOOL_SPECS):
    raise RuntimeError("Compact tool keys must be unique.")
if {spec.category for spec in COMPACT_TOOL_SPECS} != set(COMPACT_CATEGORY_ORDER):
    raise RuntimeError("Compact tool categories must match the stable category order.")


_AUXILIARY_TOOL_LABELS = {
    "settings": "Settings",
}


def compact_tool_spec(key: str) -> CompactToolSpec | None:
    return _COMPACT_TOOL_SPECS_BY_KEY.get(str(key or ""))


def compact_tool_label(key: str, fallback: str = "") -> str:
    spec = compact_tool_spec(key)
    if spec is not None:
        return spec.label
    auxiliary = _AUXILIARY_TOOL_LABELS.get(str(key or ""))
    if auxiliary is not None:
        return auxiliary
    return str(fallback or key)


def compact_specs_for_category(category: str) -> tuple[CompactToolSpec, ...]:
    return tuple(spec for spec in COMPACT_TOOL_SPECS if spec.category == category)


__all__ = [
    "COMPACT_CATEGORY_ORDER",
    "COMPACT_TOOL_SPECS",
    "CompactToolSpec",
    "compact_specs_for_category",
    "compact_tool_label",
    "compact_tool_spec",
]
