"""The part list a resident preview package carries from the package it was made from.

The resident preview's own manifest has geometry and no part file names. Those are in the
canonical package, which its cache may remove at any time: Create New Item fills that cache
with its own previews, and the model Browse Archives still showed then lost its part list.
"""

from __future__ import annotations

from typing import Mapping

_BATCH_KEYS = ("index", "material_name")
_IDENTITY_KEYS = (
    "source_submesh_index", "source_local_submesh_index", "source_model_path",
    "part_name", "part_label", "context_component",
)
_MEMBER_KEYS = ("group", "role", "path", "display_name")


def _picked(value: Mapping[str, object], keys: tuple[str, ...]) -> dict[str, object]:
    return {key: value[key] for key in keys if key in value}


def preview_part_list(manifest: object) -> dict[str, object] | None:
    """What the Scene panel reads of a canonical ``manifest``; None when it lists no parts."""

    batches = manifest.get("batches") if isinstance(manifest, Mapping) else None
    if not isinstance(batches, list) or not batches:
        return None
    parts: list[dict[str, object]] = []
    for batch in batches:
        if not isinstance(batch, Mapping):
            return None  # its place in the list is what the resident geometry goes by
        part = _picked(batch, _BATCH_KEYS)
        identity = batch.get("editor_identity")
        if isinstance(identity, Mapping):
            part["editor_identity"] = _picked(identity, _IDENTITY_KEYS)
        parts.append(part)
    result: dict[str, object] = {"batches": parts}
    family = manifest.get("asset_family")
    rows = family.get("member_rows") if isinstance(family, Mapping) else None
    if isinstance(rows, list):
        result["asset_family"] = {"member_rows": [
            _picked(row, _MEMBER_KEYS) for row in rows
            if isinstance(row, Mapping) and str(row.get("group") or "").strip() == "Prefab / Components"
        ]}
    return result


__all__ = ["preview_part_list"]
