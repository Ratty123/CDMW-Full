"""Stable compact labels layered over the shell's existing tool keys."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CompactToolSpec:
    key: str
    label: str
    category: str
    icon: str


COMPACT_CATEGORY_ORDER = ("Assets", "Authoring", "Utilities")

COMPACT_TOOL_SPECS = (
    CompactToolSpec("archive_browser", "Browse Archives", "Assets", "folder"),
    CompactToolSpec("new_item_studio", "Create New Item", "Assets", "add"),
    CompactToolSpec("model_library", "Model Library", "Assets", "model"),
    CompactToolSpec("item_icons", "Item Icons", "Assets", "image"),
    CompactToolSpec("mesh_editor", "Mesh Editor", "Authoring", "mesh"),
    CompactToolSpec("saved_work", "Drafts & Mods", "Authoring", "layers"),
    # Speed & Prefabs was dissolved into Motion & Combat (Moves & Speed), Prefabs & World and
    # Game Tables; `speed_prefabs` still resolves for the AI tools (`speed_prefabs/hosting.py`).
    CompactToolSpec("placement_studio", "Motion & Combat", "Authoring", "person"),
    CompactToolSpec("game_tables", "Game Tables", "Authoring", "table"),
    CompactToolSpec("prefabs_world", "Prefabs & World", "Authoring", "droplet"),
    CompactToolSpec("audio_studio", "Audio & Voiceover", "Authoring", "audio"),
    CompactToolSpec("textures", "Textures", "Authoring", "brush"),
    CompactToolSpec("ui_hud_studio", "UI & HUD Studio", "Authoring", "image"),
    CompactToolSpec("mod_management", "Mod Management", "Utilities", "package"),
    CompactToolSpec("format_explorer", "Inspect File Formats", "Utilities", "document"),
    CompactToolSpec("translation_studio", "Edit Translations", "Utilities", "globe"),
    CompactToolSpec("research", "Asset Research", "Utilities", "book"),
    CompactToolSpec("text_search", "Search File Text", "Utilities", "search"),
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
