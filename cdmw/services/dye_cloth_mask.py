"""Prepare the material companions for a single, reviewed dye-table export."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from cdmw.core.dye_cloth_mask import ClothMaskChange, adjust_cloth_shading, cloth_mask_targets
from cdmw.core.dye_material_tags import DYE_TABLE, is_tag_target
from cdmw.core.partprefab_dye_table import parse_prefab_dye_row
from cdmw.core.static_table_records import TableFieldEdit
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.conflicts.dmm_conflict_rules import material_sidecar_path
from cdmw.models import ArchiveEntry
from cdmw.services.game_table_edits import TableEditError, TableLayer


@dataclass(frozen=True, slots=True)
class ClothMaskPlan:
    entry: ArchiveEntry
    payload: bytes
    changes: tuple[ClothMaskChange, ...]


def _targets(layers: Sequence[TableLayer], edits: Sequence[TableFieldEdit], stop_event):
    """Match compose_table_edits: the last supplying layer wins, even for a filtered-out row."""
    selected = defaultdict(dict)
    for edit in edits:
        if edit.table == DYE_TABLE and is_tag_target(edit.target):
            selected[edit.key][edit.target] = edit.value

    base_keys = set()
    suppliers = {}
    for layer in sorted(layers, key=lambda item: (not item.is_base, item.stem)):
        raise_if_cancelled(stop_event)
        table = parse_pabgh_table(layer.header, payload=layer.body)
        for entry, start, end in table.row_spans(len(layer.body)):
            if entry.row_id in selected:
                if layer.is_base:
                    base_keys.add(entry.row_id)
                suppliers[entry.row_id] = (layer, table.key_layout, entry.string_key, start, end)

    targets = {}
    for key, edits_by_tag in selected.items():
        raise_if_cancelled(stop_event)
        if key not in base_keys:
            raise TableEditError("The selected dye model has changed. Reload the table.")
        layer, layout, name, start, end = suppliers[key]
        row = parse_prefab_dye_row(layer.body[start:end], name=name, key_layout=layout)
        path = material_sidecar_path(row.model_path)
        if row.key != key or path in targets:
            raise TableEditError("The selected dye model has changed. Reload the table.")
        masks = cloth_mask_targets(row, edits_by_tag)
        if masks:
            targets[path] = masks
    return targets


def prepare_cloth_shading(
    layers: Sequence[TableLayer], edits: Sequence[TableFieldEdit], files: Sequence[ArchiveEntry], *, stop_event=None,
) -> tuple[ClothMaskPlan, ...]:
    """One exact material lookup per affected model. Never fall back to a matching basename."""
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_resident_index import archive_files_with_extensions

    raise_if_cancelled(stop_event)
    targets = _targets(layers, edits, stop_event)
    if not targets:
        return ()
    matched = defaultdict(list)
    # Scan once for multi-model mods. The mapped catalogue filters to the active entries.
    contains = next(iter(targets)) if len(targets) == 1 else ""
    for entry in archive_files_with_extensions(files, (".pac_xml",), contains=contains, stop_event=stop_event):
        path = entry.path.replace("\\", "/").lower()
        if path in targets:
            matched[path].append(entry)
    plans = []
    for path, masks in targets.items():
        raise_if_cancelled(stop_event)
        if len(matched[path]) != 1:
            raise TableEditError(f"Expected one material file at {path}.")
        entry = matched[path][0]
        payload = read_archive_entry_data(entry, stop_event=stop_event)[0]
        adjusted, changes = adjust_cloth_shading(payload, masks)
        if changes:
            plans.append(ClothMaskPlan(entry, adjusted, changes))
    raise_if_cancelled(stop_event)
    return tuple(plans)
