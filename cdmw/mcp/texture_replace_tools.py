"""Textures > Replace as typed tools (MCP gap plan item 11, the Replace mode).

``textures.replace_state`` reads the queue: each edited file, the original it matched
and its status. ``textures.replace`` works the page's own buttons: add files or a
folder, reload, choose where originals come from, Auto-Match, pick a local original
for one row, remove rows or clear. ``textures.replace_build`` presses Build Package
into a folder the user allows. The page's own checks and messages apply throughout.
"""

from __future__ import annotations

import time
from pathlib import Path

from cdmw.mcp.errors import FAILED, INVALID_ARGUMENTS, NOT_FOUND, REFUSED, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.rail_actions import PATH, ROW, ROWS, TEXT, choices, choose, page, press, required, tool, ui
from cdmw.mcp.tools import ON_WORKER

PAGE = "replace_assistant"
WAIT_S = 30 * 60


def _row(index: int, item) -> dict[str, object]:
    matched = item.matched_original
    original = ""
    if matched is not None:
        original = str(getattr(matched, "original_dds_path", None) or getattr(matched, "archive_relative_path", "")
                       or "")
    return {"row": index, "source": str(item.source_path), "kind": item.source_kind, "status": item.status,
            "detail": item.status_detail, "warning": item.warning, "matched": matched is not None,
            "original": original}


def _items(tab):
    workspace = getattr(tab, "workspace", None)
    return list(workspace.replacement_build_items(tab)) if workspace is not None else list(tab.items)


def _review_items(tab) -> list[dict[str, object]]:
    items = (
        getattr(tab, "pending_review_items", None)
        or getattr(getattr(tab, "review_dialog", None), "review_items", None)
        or ()
    )
    return [
        {
            "source_path": str(getattr(item, "source_path", "") or ""),
            "relative_path": str(getattr(item, "relative_path", "") or ""),
            "output_dds_path": str(getattr(item, "output_dds_path", "") or ""),
            "original_dds_path": str(getattr(item, "original_dds_path", "") or ""),
            "build_mode": str(getattr(item, "build_mode", "") or ""),
            "size_mode": str(getattr(item, "size_mode", "") or ""),
        }
        for item in items
    ]


def _state(tab, args=None) -> dict[str, object]:
    args = args or {}
    items = _items(tab)
    start = args.get("offset", 0)
    end = start + args.get("count", 200)
    return {"total": len(items), "items": [_row(i, item) for i, item in enumerate(items[start:end], start)],
            "review_items": _review_items(tab),
            "busy": tab.is_busy(), "status": tab.status_label.text(),
            "match_source": tab.match_source_combo.currentData(),
            "originals_folder": tab.originals_folder_edit.text(),
            "output_folder": tab.package_output_root_edit.text()}


def _read(call):
    return ui(call, lambda: _state(page(call, PAGE), call.arguments))


def _select(tab, rows) -> None:
    from PySide6.QtCore import Qt

    wanted = set(rows)
    found = set()
    # Selecting a row starts its preview, which makes the page busy; a tool's pick does not need it.
    tab.preview_refresh_suspended = True
    tab.queue_tree.clearSelection()
    for index in range(tab.queue_tree.topLevelItemCount()):
        row = tab.queue_tree.topLevelItem(index)
        raw = row.data(0, Qt.ItemDataRole.UserRole)
        if raw in wanted:
            row.setSelected(True)
            tab.queue_tree.setCurrentItem(row)
            found.add(raw)
    missing = wanted - found
    if missing:
        raise ToolError(NOT_FOUND, f"There is no queue row {min(missing)}.")
    tab._update_controls()  # the buttons follow the selection as a click would leave them


def _change(call):
    args = call.arguments
    action = args["action"]
    answers = {}
    if action == "add_files":
        paths = [Path(str(p)) for p in args.get("paths") or ()]
        if not paths or not all(p.is_file() and p.suffix.lower() in (".png", ".dds") for p in paths):
            raise ToolError(INVALID_ARGUMENTS, "add_files takes existing .png or .dds files in paths.")
    elif action in ("add_folder", "originals_folder"):
        folder = Path(str(required(args, "folder")))
        if not folder.is_dir():
            raise ToolError(INVALID_ARGUMENTS, f"The folder does not exist: {folder}")
        answers = {"folder": str(folder)}
    archive_entry = None
    if action == "choose_local":
        original = Path(str(required(args, "file")))
        if not original.is_file():
            raise ToolError(INVALID_ARGUMENTS, f"There is no file {original}.")
        answers = {"file": str(original)}
    elif action == "choose_archive":
        archive_path = str(required(args, "archive_path")).strip().replace("\\", "/").lstrip("/").casefold()
        required(args, "row")
        try:
            resident = call.context.resident_index(call.cancel_event)
        except Exception:
            resident = None
        if resident is not None:
            rows = tuple(resident.by_path.get(archive_path, ()) or ())
            if not rows:
                raise ToolError(NOT_FOUND, f"No archive DDS matched {args['archive_path']!r}.")
            archive_entry = rows[0]

    def change():
        from cdmw.core.replace_assistant import match_replace_assistant_item_to_archive_entry

        tab = page(call, PAGE)
        if tab.is_busy() and action != "cancel_import":
            raise ToolError(UNAVAILABLE, "Textures > Replace is busy; read textures_replace_state until it is not.")
        if action == "add_files":
            tab.import_external_sources([str(p) for p in args["paths"]])
        elif action == "add_folder":
            press(tab.add_folder_button)
        elif action == "reload":
            press(tab.reload_folder_button)
        elif action == "cancel_import":
            press(tab.cancel_import_button)
        elif action == "match_source":
            choose(tab.match_source_combo, required(args, "source"))
        elif action == "originals_folder":
            choose(tab.match_source_combo, "local")
            press(tab.originals_folder_button)
        elif action == "auto_match":
            press(tab.auto_match_button)
        elif action == "choose_archive":
            row_idx = int(required(args, "row"))
            items = _items(tab)
            if not 0 <= row_idx < len(items):
                raise ToolError(NOT_FOUND, f"There is no queue row {row_idx}.")
            entry = archive_entry
            if entry is None:
                wanted = str(args["archive_path"]).strip().replace("\\", "/").lstrip("/").casefold()
                pool = getattr(tab, "archive_entries", None) or tab.get_archive_entries()
                entry = next(
                    (
                        cand for cand in pool
                        if str(getattr(cand, "path", "") or "").strip().replace("\\", "/").lstrip("/").casefold() == wanted
                    ),
                    None,
                )
            if entry is None:
                raise ToolError(NOT_FOUND, f"No archive DDS matched {args['archive_path']!r}.")
            choose(tab.match_source_combo, "archive")
            suspended = tab.preview_refresh_suspended
            try:
                _select(tab, [row_idx])
                match_replace_assistant_item_to_archive_entry(items[row_idx], entry, match_reason="manual archive original")
                if getattr(tab, "workspace", None) is not None:
                    tab.workspace.synchronize_replacement_matches(tab)
                tab._refresh_queue_tree()
                tab._update_controls()
            finally:
                tab.preview_refresh_suspended = suspended
        elif action in ("choose_local", "remove"):
            suspended = tab.preview_refresh_suspended
            try:
                _select(tab, [required(args, "row")] if action == "choose_local" else list(required(args, "rows")))
                press(tab.choose_local_original_button if action == "choose_local" else tab.remove_selected_button)
            finally:
                tab.preview_refresh_suspended = suspended
        else:  # clear
            press(tab.clear_all_button)
        return _state(tab)

    return ui(call, change, answers)


def _build(call):
    from cdmw.mcp.rail_actions import output

    folder = output(call, call.arguments["folder"], folder=True)

    def start():
        tab = page(call, PAGE)
        if tab.is_busy():
            raise ToolError(UNAVAILABLE, "Textures > Replace is busy; read textures_replace_state until it is not.")
        tab.package_output_root_edit.setText(str(folder))
        press(tab.build_package_button)
        return {"started": tab.is_busy(), **_state(tab)}

    outcome = ui(call, start)
    if any(row.get("kind") in ("warning", "information") for row in outcome.get("asked") or ()):
        # The page refused before building: no files, or rows still without an original.
        raise ToolError(UNAVAILABLE, "; ".join(str(row.get("text") or row.get("title")) for row in outcome["asked"]),
                        outcome)
    deadline = time.monotonic() + WAIT_S
    while call.context.ui_call(lambda: page(call, PAGE).is_busy()):
        call.check_cancelled()
        if time.monotonic() > deadline:
            raise ToolError(FAILED, "Build Package did not finish in time.", outcome)
        time.sleep(0.1)
    state = call.context.ui_call(lambda: _state(page(call, PAGE)))
    built = call.context.ui_call(lambda: str(getattr(page(call, PAGE), "last_built_output_root", "") or ""))
    return {**outcome, **state, "folder": str(folder), "built": built}


def _independent_package(call):
    from cdmw.services.archive_read_service import read_archive_entry_data
    from cdmw.services.texture_workflow_service import (
        find_existing_texture_targets,
        load_texture_package_update,
        prepare_texture_package,
        write_texture_package,
    )

    args = call.arguments
    target_path = str(args["target_path"]).strip()
    replacement_path = Path(str(args["replacement_path"]))
    destination = Path(str(args["destination"]))
    if not replacement_path.is_file():
        raise ToolError(INVALID_ARGUMENTS, f"Replacement DDS does not exist: {replacement_path}")
    if not destination.parent.is_dir():
        raise ToolError(INVALID_ARGUMENTS, f"Destination parent folder does not exist: {destination.parent}")
    game_root = str(args.get("game_root") or "").strip()
    if not game_root:
        try:
            game_root = str(call.context.game_folder() or "").strip()
        except Exception:
            game_root = ""
    if not game_root:
        raise ToolError(UNAVAILABLE, "Load the game archives or pass 'game_root' first.")

    def _service():
        services = call.context.services() if callable(getattr(call.context, "services", None)) else None
        return getattr(services, "archive_catalogue", None) if services is not None else None

    service = call.context.ui_call(_service)
    read_entry = (
        (lambda entry: read_archive_entry_data(entry, stop_event=call.cancel_event)[0])
        if service is not None
        else None
    )
    update = None
    if args.get("update_package"):
        upd_path = Path(str(args["update_package"]))
        if not upd_path.is_file():
            raise ToolError(INVALID_ARGUMENTS, f"Update package does not exist: {upd_path}")
        update = load_texture_package_update(upd_path, stop_event=call.cancel_event)

    catalogue = find_existing_texture_targets(
        game_root,
        str(args.get("query") or target_path),
        service=service,
        read_entry=read_entry,
        stop_event=call.cancel_event,
    )
    try:
        plan = prepare_texture_package(
            catalogue,
            target_path,
            replacement_path,
            title=str(args.get("title") or "Texture replacements").strip() or "Texture replacements",
            release=str(args.get("release") or "1").strip() or "1",
            update=update,
            stop_event=call.cancel_event,
        )
    except ValueError as exc:
        raise ToolError(REFUSED, str(exc)) from None
    result = write_texture_package(plan, destination, stop_event=call.cancel_event)
    return {
        "path": str(result.path),
        "target_path": target_path,
        "title": plan.title,
        "release": plan.release,
        "lines": list(plan.lines),
    }


def texture_replace_tools():
    return [
        tool("textures.replace_state", READ, "Read Textures > Replace's queue: each edited file, the original it "
             "matched, its status, review items, and where originals come from.", "ui:ReplaceAssistantTab.queue_tree", _read,
             {"offset": ROW, "count": {"type": "integer", "minimum": 1, "maximum": 500}}),
        tool("textures.replace", EDIT, "Work Textures > Replace: add_files (paths), add_folder (folder), reload, "
             "cancel_import, match_source (archive or local), originals_folder (folder of original DDS files), "
             "auto_match, choose_local (row and the original .dds file), choose_archive (row and archive_path), "
             "remove (rows) or clear.",
             "ui:ReplaceAssistantTab", _change,
             {"action": choices("add_files", "add_folder", "reload", "cancel_import", "match_source",
                                "originals_folder", "auto_match", "choose_local", "choose_archive", "remove", "clear"),
              "paths": {"type": "array", "items": PATH, "minItems": 1, "maxItems": 512}, "folder": PATH,
              "file": PATH, "archive_path": {"type": "string", "minLength": 1, "maxLength": 512},
              "source": choices("archive", "local"), "row": ROW, "rows": ROWS}, ("action",)),
        tool("textures.replace_build", OUTPUT, "Press Build Package: write the replacement mod package for the "
             "queue into folder, an existing folder outside the game. Every row needs its original first.",
             "ui:ReplaceAssistantTab.build_package_button", _build, {"folder": PATH}, ("folder",),
             output_folders=("folder",), runs_on=ON_WORKER),
        tool("textures.independent_package", OUTPUT,
             "Write a single-texture .cdmw package replacing an existing registered game texture with a prepared DDS "
             "that preserves its layout.",
             "ui:IndependentTexturePackageDialog", _independent_package,
             {"target_path": {"type": "string", "minLength": 1, "maxLength": 512},
              "replacement_path": PATH,
              "destination": PATH,
              "game_root": PATH,
              "query": TEXT,
              "title": TEXT,
              "release": TEXT,
              "update_package": PATH},
             ("target_path", "replacement_path", "destination"),
             output_paths=("destination",), runs_on=ON_WORKER),
    ]


__all__ = ["texture_replace_tools"]
