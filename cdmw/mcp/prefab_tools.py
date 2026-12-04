"""The Prefab Inspector's path, value, placement and object edits as typed tools.

Both tools act on the ``.prefab`` selected in Browse Archives (``view_open`` selects
one). ``files.prefab_read`` lists the Inspector's objects and rows: each object's fields,
whether a path/value/placement can change, and whether the object can be duplicated or
removed. ``files.prefab_save`` applies object structure changes and path/value/placement
edits, answers the review (its warnings block unless accept_warnings is given), chooses
Loose Folder and answers the mod-ready export prompt. The game archives are never changed;
prefab edits have not been confirmed to load in game.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from cdmw.mcp import mod_ready_prompt
from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, REFUSED, UNAVAILABLE, ToolError
from cdmw.mcp.names import OUTPUT, READ
from cdmw.mcp.rail_actions import BOOL, PATH, ROW, TEXT, choices, tool, ui, window
from cdmw.mcp.tools import ON_WORKER

MAX_CHANGES = 200


def _source(call):
    from cdmw.services.archive_read_service import read_archive_entry_data

    def selected():
        archive = getattr(window(call), "archive", None)
        if archive is None or not hasattr(archive, "_show_prefab_inspector"):
            raise ToolError(UNAVAILABLE, "Browse Archives is unavailable.")
        entry = archive._current_archive_prefab_entry()
        if entry is None:
            raise ToolError(UNAVAILABLE, "Select a .prefab file in Browse Archives first (view_open selects one).")
        return archive, entry

    archive, entry = call.context.ui_call(selected)
    call.check_cancelled()
    return archive, entry, bytes(read_archive_entry_data(entry)[0])


def _rows(dialog):
    """(row id, object, child item) for every row the Inspector lists."""

    for index in range(dialog.tree.topLevelItemCount()):
        parent = dialog.tree.topLevelItem(index)
        for child_index in range(parent.childCount()):
            yield f"{index}.{child_index}", parent, parent.child(child_index)


def _row_data(row, parent, child) -> dict[str, object]:
    from cdmw.domain.archives.prefab_values import decode_value, editable_kind, read_placement
    from cdmw.ui.archive_browser.prefab_inspector_editing import EDIT_ROLE, PLACEMENT_ROLE, VALUE_ROLE

    editable = isinstance(child.data(2, EDIT_ROLE), str)
    data: dict[str, object] = {
        "row": row,
        "object": parent.text(0),
        "field": child.text(0),
        "kind": child.text(1),
        "value": child.text(2),
        "can_change": editable,
        "can_edit_value": False,
        "can_edit_placement": False,
    }
    value_stored = child.data(0, VALUE_ROLE)
    if value_stored:
        _offset, type_name, original_raw, _member_name = value_stored
        kind = editable_kind(type_name, original_raw, colors=True)
        if kind:
            data["can_edit_value"] = True
            data["value_kind"] = kind
            try:
                decoded = decode_value(type_name, original_raw)
                data["decoded_value"] = list(decoded) if isinstance(decoded, tuple) else decoded
            except Exception:
                pass
    placement_stored = child.data(0, PLACEMENT_ROLE)
    if placement_stored:
        _offset, _type_name, original_raw, member_name = placement_stored
        placement = read_placement(original_raw)
        if placement is not None:
            data["can_edit_placement"] = True
            data["placement"] = {
                "member": str(member_name),
                "scale": list(placement.scale),
                "rotation": list(placement.rotation),
                "position": list(placement.position),
                "tile": placement.tile,
            }
    return data


def _object_rows(dialog) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    can_edit = bool(dialog._can_edit())
    for index in range(dialog.tree.topLevelItemCount()):
        parent = dialog.tree.topLevelItem(index)
        site = dialog._element_site_for(parent) if hasattr(dialog, "_element_site_for") else None
        rows.append({
            "object_index": index,
            "label": parent.text(0),
            "detail": parent.text(1),
            "can_duplicate": bool(can_edit and site is not None),
            "can_remove": bool(can_edit and site is not None and site.sibling_count > 1),
        })
    return rows


def _read(call):
    from cdmw.ui.archive_browser.prefab_inspector_dialog import PrefabInspectorDialog

    _archive, entry, data = _source(call)

    def inspect():
        dialog = PrefabInspectorDialog(data)
        try:
            return {
                "path": entry.path,
                "banner": dialog.banner.text(),
                "can_edit": bool(dialog._can_edit()),
                "objects": _object_rows(dialog),
                "rows": [_row_data(row, parent, child) for row, parent, child in _rows(dialog)],
            }
        finally:
            dialog.deleteLater()

    return ui(call, inspect)


def _save(call):
    from PySide6.QtGui import QBrush
    from PySide6.QtWidgets import QDialogButtonBox, QMessageBox

    from cdmw.domain.archives.prefab_values import (
        describe_value,
        encode_value,
        read_placement,
        write_placement,
    )
    from cdmw.services.prefab_structure_service import (
        duplicate_prefab_element,
        remove_prefab_element,
    )
    from cdmw.ui.archive_browser.prefab_inspector_dialog import PrefabInspectorDialog
    from cdmw.ui.archive_browser.prefab_inspector_editing import (
        CHANGED_COLOUR,
        EDIT_ROLE,
        PLACEMENT_ROLE,
        VALUE_ROLE,
    )
    from cdmw.ui.archive_browser.prefab_inspector_review import PrefabChangeReview

    args = call.arguments
    folder = Path(str(args["folder"]))
    if not folder.is_dir():
        raise ToolError(INVALID_ARGUMENTS, f"The output folder does not exist: {folder}")
    path_changes = list(args.get("changes") or ())
    value_changes = list(args.get("value_changes") or ())
    placement_changes = list(args.get("placement_changes") or ())
    structure_ops = list(args.get("structure_ops") or ())
    total_ops = len(path_changes) + len(value_changes) + len(placement_changes) + len(structure_ops)
    if not 1 <= total_ops <= MAX_CHANGES:
        raise ToolError(
            INVALID_ARGUMENTS,
            f"Give 1 to {MAX_CHANGES} total entries across changes, value_changes, placement_changes and structure_ops.",
        )
    changes = {str(change["row"]): str(change["new"]) for change in path_changes}
    archive, entry, data = _source(call)
    report: dict[str, object] = {}

    def review(dialog):
        if dialog.acknowledge is not None:
            if not args.get("accept_warnings"):
                report["warnings"] = list(dialog._warnings)
                return dialog.DialogCode.Rejected
            dialog.acknowledge.setChecked(True)
        dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).click()
        return dialog.result()

    def _apply_structure(dialog) -> None:
        for step in structure_ops:
            if not dialog._can_edit():
                raise ToolError(REFUSED, "This prefab is not fully readable, so objects cannot be added or removed.")
            idx = int(step["object_index"])
            if not 0 <= idx < dialog.tree.topLevelItemCount():
                raise ToolError(NOT_FOUND, f"There is no object_index {idx}; files_prefab_read lists them.")
            parent = dialog.tree.topLevelItem(idx)
            site = dialog._element_site_for(parent)
            if site is None:
                raise ToolError(REFUSED, f"Object {idx} ({parent.text(0)}) cannot be duplicated or removed.")
            insert = step["op"] == "duplicate"
            if not insert and site.sibling_count <= 1:
                raise ToolError(REFUSED, f"Object {idx} ({parent.text(0)}) is the only element in its list.")
            fn = duplicate_prefab_element if insert else remove_prefab_element
            try:
                result = fn(dialog._original, site.collection_index, site.element_index)
            except Exception as exc:
                raise ToolError(REFUSED, str(exc)) from None
            verb = "Duplicated" if insert else "Removed"
            dialog._structural_changes.append(
                f"{verb} {parent.text(0)!r} in {result.member_name} ({result.count_before} -> {result.count_after} objects)"
            )
            dialog._adopt_payload(
                result.data,
                select_element=(site.collection_index, site.element_index + 1) if insert else None,
            )

    def inspect(dialog):
        if structure_ops:
            _apply_structure(dialog)
        rows = {row: child for row, _parent, child in _rows(dialog)}
        for row, new in changes.items():
            child = rows.get(row)
            if child is None:
                raise ToolError(NOT_FOUND, f"There is no row {row}; files_prefab_read lists them.")
            if not isinstance(child.data(2, EDIT_ROLE), str):
                raise ToolError(REFUSED, f"Row {row} ({child.text(0)}) cannot change.")
            child.setText(2, new)
        for item in value_changes:
            row = str(item["row"])
            child = rows.get(row)
            if child is None:
                raise ToolError(NOT_FOUND, f"There is no row {row}; files_prefab_read lists them.")
            stored = child.data(0, VALUE_ROLE)
            if not stored:
                raise ToolError(REFUSED, f"Row {row} ({child.text(0)}) has no editable inline value.")
            offset, type_name, original_raw, _member_name = stored
            pending = dialog._value_edits.get(offset)
            current = pending[1] if pending else original_raw
            try:
                new_raw = encode_value(type_name, current, item["value"])
            except Exception as exc:
                raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
            if new_raw == original_raw:
                dialog._value_edits.pop(offset, None)
            else:
                dialog._value_edits[offset] = (original_raw, new_raw)
            child.setText(2, describe_value(type_name, new_raw))
            child.setBackground(2, QBrush(CHANGED_COLOUR) if offset in dialog._value_edits else QBrush())
        for item in placement_changes:
            row = str(item["row"])
            child = rows.get(row)
            if child is None:
                raise ToolError(NOT_FOUND, f"There is no row {row}; files_prefab_read lists them.")
            stored = child.data(0, PLACEMENT_ROLE)
            if not stored:
                raise ToolError(REFUSED, f"Row {row} ({child.text(0)}) is not an editable placement transform.")
            offset, type_name, original_raw, _member_name = stored
            pending = dialog._value_edits.get(offset)
            current = pending[1] if pending else original_raw
            placement = read_placement(current)
            if placement is None:
                raise ToolError(REFUSED, f"Row {row} placement could not be decoded.")
            updates: dict[str, object] = {}
            for key, count in (("scale", 3), ("rotation", 4), ("position", 3)):
                if key in item and item[key] is not None:
                    vals = tuple(float(v) for v in item[key])
                    if len(vals) != count:
                        raise ToolError(INVALID_ARGUMENTS, f"{key} needs {count} numbers.")
                    updates[key] = vals
            if "tile" in item and item["tile"] is not None:
                updates["tile"] = int(item["tile"])
            new_placement = replace(placement, **updates)
            new_raw = write_placement(new_placement)
            if new_raw == original_raw:
                dialog._value_edits.pop(offset, None)
            else:
                dialog._value_edits[offset] = (original_raw, new_raw)
            child.setText(2, describe_value(type_name, new_raw))
            child.setBackground(2, QBrush(CHANGED_COLOUR) if offset in dialog._value_edits else QBrush())
            dialog._sync_twin_placements(child, placement, new_placement)
        dialog._refresh_pending_state()
        if not dialog.apply_button.isEnabled():
            raise ToolError(REFUSED, dialog.status.text() or dialog.banner.text())
        dialog.apply_button.click()  # Save changes..., then the review
        if dialog.result_payload is None:
            if "warnings" in report:
                raise ToolError(REFUSED, "The review lists warnings; give accept_warnings to save anyway.",
                                {"warnings": report["warnings"]})
            lines = dialog.log.toPlainText().strip().splitlines()
            raise ToolError(REFUSED, lines[-1] if lines else "Nothing was built.")
        report["summary"] = dialog.result_payload.summary
        return dialog.DialogCode.Accepted

    def export_as(box):
        loose = next((button for button in box.buttons() if button.text() == "Loose Folder..."), None)
        if loose is None:
            raise ToolError(UNAVAILABLE, "The export question has no Loose Folder choice.")
        loose.click()
        return 0

    def show():
        archive._show_prefab_inspector(entry, data, {})
        return {"path": entry.path}

    before = mod_ready_prompt.children(folder)
    dialogs = {PrefabInspectorDialog: inspect, PrefabChangeReview: review, QMessageBox: export_as,
               **mod_ready_prompt.dialogs(args)}
    outcome = ui(call, show, mod_ready_prompt.answers(args), dialogs=dialogs)
    return mod_ready_prompt.wait_for_package(call, folder, before, {**outcome, **report}, "Prefab Inspector")


_CHANGE = {"type": "object", "additionalProperties": False, "required": ["row", "new"],
           "properties": {"row": TEXT, "new": TEXT}}
_VALUE_CHANGE = {
    "type": "object", "additionalProperties": False, "required": ["row", "value"],
    "properties": {"row": TEXT, "value": {"type": ["boolean", "number", "string", "array"]}},
}
_NUM = {"type": "number"}
_VEC3 = {"type": "array", "items": _NUM, "minItems": 3, "maxItems": 3}
_VEC4 = {"type": "array", "items": _NUM, "minItems": 4, "maxItems": 4}
_PLACEMENT_CHANGE = {
    "type": "object", "additionalProperties": False, "required": ["row"],
    "properties": {"row": TEXT, "scale": _VEC3, "rotation": _VEC4, "position": _VEC3, "tile": {"type": "integer"}},
}
_STRUCTURE_OP = {
    "type": "object", "additionalProperties": False, "required": ["op", "object_index"],
    "properties": {"op": choices("duplicate", "remove"), "object_index": ROW},
}


def prefab_tools():
    return [
        tool("files.prefab_read", READ,
             "List the Prefab Inspector's objects and rows for the .prefab selected in Browse Archives: "
             "object indices (can_duplicate, can_remove), and each object's fields with their row id, kind, "
             "value, and whether a path, inline value, or placement transform can change.",
             "ui:PrefabInspectorDialog", _read, runs_on=ON_WORKER),
        tool("files.prefab_save", OUTPUT,
             "Prefab Inspector: give rows new paths (changes), inline numeric/color/boolean values "
             "(value_changes), transform placements (placement_changes), or duplicate/remove collection objects "
             "(structure_ops), build the edited prefab and save it as a loose mod package under folder, with "
             "the package details given. The review's warnings block unless accept_warnings is true. The game "
             "archives are not changed; prefab edits have not been confirmed to load in game.",
             "ui:PrefabInspectorDialog.apply_button", _save,
             {"changes": {"type": "array", "items": _CHANGE, "minItems": 1, "maxItems": MAX_CHANGES},
              "value_changes": {"type": "array", "items": _VALUE_CHANGE, "minItems": 1, "maxItems": MAX_CHANGES},
              "placement_changes": {"type": "array", "items": _PLACEMENT_CHANGE, "minItems": 1, "maxItems": MAX_CHANGES},
              "structure_ops": {"type": "array", "items": _STRUCTURE_OP, "minItems": 1, "maxItems": MAX_CHANGES},
              "accept_warnings": BOOL, "folder": PATH, **mod_ready_prompt.SCHEMA},
             ("folder",), output_folders=("folder",), runs_on=ON_WORKER),
    ]


__all__ = ["prefab_tools"]
