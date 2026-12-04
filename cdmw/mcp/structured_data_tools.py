"""Typed read/export tools for editable XML / material sidecar files (`PacXmlEditorDialog`)."""

from __future__ import annotations

from pathlib import Path

from cdmw.mcp import mod_ready_prompt
from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, REFUSED, UNAVAILABLE, ToolError
from cdmw.mcp.names import OUTPUT, READ
from cdmw.mcp.rail_actions import BOOL, PATH, TEXT, tool, ui, window
from cdmw.mcp.tools import ON_WORKER


def _normalize(path: str) -> str:
    return str(path or "").strip().replace("\\", "/").lstrip("/").casefold()


def _resolve_entry(call, raw_path: str | None = None):
    raw = str(raw_path or "").strip()
    if raw:
        index = call.context.resident_index(call.cancel_event)
        rows = tuple(index.by_path.get(_normalize(raw), ()) or ())
        if not rows:
            raise ToolError(NOT_FOUND, f"No archive file matched '{raw}'.")
        return rows[0], index

    def _selected():
        archive = getattr(window(call), "archive", None)
        if archive is None or not hasattr(archive, "_current_archive_entry"):
            raise ToolError(UNAVAILABLE, "Browse Archives is unavailable; pass 'path' instead.")
        entry = archive._current_archive_entry()
        if entry is None:
            raise ToolError(UNAVAILABLE, "Select a .pac_xml / .xml / sidecar file in Browse Archives or pass 'path'.")
        return entry

    entry = ui(call, _selected)
    index = call.context.resident_index(call.cancel_event)
    return entry, index


def _read(call) -> dict[str, object]:
    from cdmw.services.material_sidecar_document_service import load_material_sidecar_editor_document

    args = call.arguments
    entry, _index = _resolve_entry(call, args.get("path"))
    doc = load_material_sidecar_editor_document(entry, stop_event=call.cancel_event)
    needle = str(args.get("query") or "").strip().casefold()
    rows = []
    for row in doc.rows:
        if needle and needle not in f"{row.row_id} {row.group_label} {row.parameter_name} {row.value} {row.shader_name}".casefold():
            continue
        rows.append({
            "id": str(row.row_id),
            "kind": str(row.kind),
            "group": str(row.group_label),
            "name": str(row.parameter_name),
            "value": str(row.value),
            "detail": str(row.detail),
            "type": str(row.parameter_type),
            "shader": str(row.shader_name),
            "item_id": str(row.item_id),
            "index": str(row.index),
            "explicit": bool(row.explicit),
            "editable": bool(row.editable),
            "risk": str(row.risk),
        })
    return {
        "path": str(entry.path),
        "source_format": {
            "encoding": str(getattr(doc.source_format, "encoding", "utf-8")),
            "bom": bool(getattr(doc.source_format, "bom", False)),
            "newline": str(getattr(doc.source_format, "newline", "\n")),
        },
        "rows": rows,
    }


_EDIT_ITEM = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "value"],
    "properties": {"id": TEXT, "value": {"type": "string", "maxLength": 4096}},
}


def _export(call) -> dict[str, object]:
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.domain.packages.export_policy import ModPackageExportOptions
    from cdmw.models import ModPackageInfo
    from cdmw.services.material_sidecar_document_service import (
        load_material_sidecar_editor_document,
        prepare_material_sidecar_export,
    )
    from cdmw.services.material_sidecar_service import export_material_sidecar_mod_package

    args = call.arguments
    folder = Path(str(args["folder"]))
    if not folder.is_dir():
        raise ToolError(INVALID_ARGUMENTS, f"The output folder does not exist: {folder}")
    edits_list = list(args.get("edits") or ())
    if not edits_list:
        raise ToolError(INVALID_ARGUMENTS, "Give at least one edit in edits.")

    entry, index = _resolve_entry(call, args.get("path"))
    doc = load_material_sidecar_editor_document(entry, stop_event=call.cancel_event)
    by_id = {row.row_id: row for row in doc.rows}
    edited_values: dict[str, str] = {}
    for item in edits_list:
        row_id = str(item["id"])
        row = by_id.get(row_id)
        if row is None:
            raise ToolError(NOT_FOUND, f"No editable row with id '{row_id}' in {entry.path}.")
        if not row.editable:
            raise ToolError(REFUSED, f"Row '{row_id}' is read-only.")
        edited_values[row_id] = str(item["value"])

    preparation = prepare_material_sidecar_export(
        entry,
        doc.original_text,
        edited_values,
        archive_entries_by_basename=index.by_basename,
        original_payload=doc.original_payload,
        stop_event=call.cancel_event,
    )
    if not preparation.edit_result.changed_rows:
        raise ToolError(REFUSED, "The requested edits did not change any values in the file.")

    title = str(args.get("title") or "").strip() or f"{Path(entry.path).stem} Sidecar Edit"
    info = ModPackageInfo(
        title=title,
        version=str(args.get("version") or "1.0").strip() or "1.0",
        author=str(args.get("author") or "").strip(),
        description=str(args.get("description") or "").strip(),
    )
    create_no_encrypt = bool(args.get("create_no_encrypt_file", True))
    options = ModPackageExportOptions(
        create_no_encrypt_file=create_no_encrypt,
        create_zip=False,
    )
    related = [rel.entry for rel in preparation.related_files] if args.get("include_related") else ()
    result = export_material_sidecar_mod_package(
        edited_entry=entry,
        edited_text=preparation.edit_result.text,
        edited_payload=preparation.edit_result.payload or None,
        related_entries=related,
        parent_root=folder,
        package_info=info,
        export_options=options,
        create_no_encrypt_file=create_no_encrypt,
        read_entry_bytes=lambda archive_entry: read_archive_entry_data(
            archive_entry, stop_event=call.cancel_event,
        )[0],
        stop_event=call.cancel_event,
    )
    return {
        "path": str(entry.path),
        "changed_rows": int(preparation.edit_result.changed_rows),
        "package_root": str(result.package_root),
        "written_files": [str(p) for p in getattr(result, "written_files", ())],
    }


def structured_data_tools():
    return [
        tool(
            "files.structured_data_read",
            READ,
            "Read editable parameters and values from a .pac_xml, .xml or material sidecar entry "
            "(by archive path, or currently selected in Browse Archives).",
            "ui:PacXmlEditorDialog",
            _read,
            {"path": {"type": "string", "maxLength": 512}, "query": TEXT},
            runs_on=ON_WORKER,
            paged="rows",
        ),
        tool(
            "files.structured_data_export",
            OUTPUT,
            "Apply parameter value edits to a .pac_xml / material sidecar entry and export a loose mod "
            "package under folder. Game archives are never modified.",
            "ui:PacXmlEditorDialog",
            _export,
            {
                "path": {"type": "string", "maxLength": 512},
                "edits": {"type": "array", "items": _EDIT_ITEM, "minItems": 1, "maxItems": 500},
                "folder": PATH,
                "include_related": BOOL,
                "create_no_encrypt_file": BOOL,
                **mod_ready_prompt.SCHEMA,
            },
            ("edits", "folder"),
            output_folders=("folder",),
            runs_on=ON_WORKER,
        ),
    ]


__all__ = ["structured_data_tools"]
