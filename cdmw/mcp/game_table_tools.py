"""Browse Archives' Edit Game Table Values dialog as typed tools (MCP gap plan item 13).

``tables.editor_state`` reads the dialog: the loaded table, its rows in pages,
one row's values and the changes in this mod. ``tables.editor_edit`` opens the
dialog on a table, loads a table, and sets, restores or removes a value by
pressing the dialog's own controls, so its range checks and its DLC-only
refusal apply. ``tables.editor_write`` presses Write DMM Mod; the mod goes into
DMM's mods folder, never into the game.

The same editor sits on the legacy ``speed_prefabs`` speed panel (experimental)
with its own changes and mod name; ``where`` "speed_prefabs" points the three
tools at that panel instead of the dialog. That panel alone can multiply one
speed value on every row the filter matches (action ``scale``).

Those three read or write no table themselves: loading and writing run on the
shell's worker as the dialog's buttons start them.

Three read-only tools work with game table data directly: ``tables.relations``,
``tables.used_by`` and ``tables.cdpatch_dry_run`` read the game's tables on the
tool's worker thread through the relation service (a row's links, its Used By
rows, and a `.cdpatch` dry run with Patch Health and conflicts); none of them
writes anything.
"""

from __future__ import annotations

import os
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping
from types import SimpleNamespace
from pathlib import Path

from cdmw.core.dye_material_tags import DYE_TABLE, MATERIALS, is_tag_target
from cdmw.mcp.errors import FAILED, INVALID_ARGUMENTS, NOT_FOUND, REFUSED, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.mcp.rail_actions import BOOL, PATH, ROW, TEXT, choices, page, press, required, tool, ui, window
from cdmw.mcp.tools import ON_WORKER

PAGE = 100
#: The changes one state lists; a multiply can add thousands.
CHANGES = 500
_KEY = {"type": "integer"}
SPEED_TAB = "speed_prefabs"
#: The tables the Game Tables speed panel (``where="speed_prefabs"``) offers.
SPEED_TABLES = ("aimovespeedinfo", "gimmickinfo")
_WHERE = {"type": "string", "enum": ["dialog", SPEED_TAB], "default": "dialog",
          "description": "dialog is Browse Archives' Edit Game Table Values window; speed_prefabs is the legacy "
                         "compatibility route to the legacy speed tables panel (experimental), which holds its own changes."}


def _archive(call):
    archive = getattr(window(call), "archive", None)
    if archive is None or not hasattr(archive, "_open_game_table_editor"):
        raise ToolError(UNAVAILABLE, "Browse Archives is unavailable.")
    return archive


def _speed_tab(call):
    """The hosted speed workspace (`speed_prefabs` route), or None when the call is about the dialog."""

    if (call.arguments.get("where") or "dialog") != SPEED_TAB:
        return None
    return page(call, SPEED_TAB)


def _dialog(archive, *, needed=True, tab=None):
    if tab is not None:
        # The tab's page has the dialog's parts: editor, mod_name, write and layers.
        return tab.game_table_panel
    dialog = getattr(archive, "_game_table_dialog", None)
    if dialog is None and needed:
        raise ToolError(UNAVAILABLE, "Edit Game Table Values is not open. Open it with tables_editor_edit "
                                     "action open.")
    return dialog


def _index(editor):
    return getattr(editor, "_index", None)


def _values(editor, row) -> list[dict[str, object]]:
    from cdmw.ui.new_item.game_tables_editor import value_label

    table = editor.loaded_table()
    values = []
    for position, value in enumerate(row.values):
        owner = getattr(value, "owner", "") or ""
        label = value_label(value.target, owner) if owner or isinstance(value.target, str) else value.label
        pending = editor._edits.get((table, row.key, value.target))
        entry = {"value": position, "label": label, "current": value.value, "about": value.rule.note}
        if pending is not None:
            entry["in_this_mod"] = pending.value
        if value.rule.kind == "dye_tag":
            entry["choices"] = list(MATERIALS)
            entry["current"] = MATERIALS[value.value]
            if pending is not None:
                entry["in_this_mod"] = MATERIALS[pending.value]
        values.append(entry)
    return values


def _state(archive, arguments=None, *, tab=None) -> dict[str, object]:
    from cdmw.ui.new_item.game_tables_editor import table_names

    arguments = arguments or {}
    dialog = _dialog(archive, needed=False, tab=tab)
    tables = sorted(_editable()) if tab is None else list(SPEED_TABLES)
    if dialog is None:
        return {"open": False, "tables": tables}
    editor = dialog.editor
    index = _index(editor)
    names = table_names(include_speed=True)
    state: dict[str, object] = {
        "open": dialog.isVisible(), "table": editor.current_table(), "loaded": editor.loaded_table(),
        "loading": not editor.load.isEnabled(), "message": editor.message.text(),
        "mod_name": dialog.mod_name.text(), "can_write": dialog.write.isEnabled(),
        "tables": tables,
        "changes": [{"change": position, "table": edit.table, "table_name": names.get(edit.table, edit.table),
                     "row": edit.key, "target": str(edit.target),
                     "value": MATERIALS[edit.value] if edit.table == DYE_TABLE and is_tag_target(edit.target)
                     else edit.value}
                    for position, edit in enumerate(editor.edits()[:CHANGES])],
        "change_count": len(editor.edits()),
    }
    if tab is None and hasattr(editor, "is_experimental"):
        state["experimental"] = bool(editor.is_experimental())
    if getattr(dialog, "scale_button", None) is not None:
        state["scale"] = {"choices": [str(dialog.scale_field.itemData(position))
                                      for position in range(dialog.scale_field.count())],
                          "choice": str(dialog.scale_field.currentData() or ""),
                          "factor": float(dialog.scale_factor.value()), "button": dialog.scale_button.text(),
                          "can_add": dialog.scale_button.isEnabled()}
    if index is None:
        return state
    query = str(arguments.get("query") or "").strip().casefold()
    rows = [
        row for row in index.rows
        if not query
        or query in row.name.casefold()
        or query in str(getattr(row, "display_name", "") or "").casefold()
        or query in getattr(row, "model_path", "").casefold()
        or query == str(row.key)
    ]
    offset = int(arguments.get("offset") or 0)
    count = int(arguments.get("count") or PAGE)
    state["rows"] = [
        {
            "row": row.key,
            "name": row.name,
            **({"display_name": row.display_name} if getattr(row, "display_name", "") else {}),
            **({"model": row.model_path} if getattr(row, "model_path", "") else {}),
            "copy": "DLC" if "." in row.layer else "Base",
            "can_change": bool(row.editable),
            "values": len(row.values),
        }
        for row in rows[offset:offset + count]
    ]
    state["row_count"] = len(rows)
    state["more_rows"] = offset + count < len(rows)
    if arguments.get("row") is not None:
        row = _row(index, arguments["row"])
        state["values"] = _values(editor, row)
    return state


def _editable() -> frozenset[str]:
    from cdmw.core.static_table_records import DECODED_TABLES

    return frozenset(DECODED_TABLES)


def _row(index, key):
    row = next((row for row in index.rows if row.key == key), None)
    if row is None:
        raise ToolError(NOT_FOUND, f"The loaded {index.table} table has no row {key}.")
    return row


def _read(call):
    return ui(call, lambda: _state(_archive(call), call.arguments, tab=_speed_tab(call)))


def _show_speed_table(call, tab, args) -> None:
    """Show the tab's Game tables page on one of its two tables, as its own buttons do."""

    table = str(args.get("table") or "")
    if table not in SPEED_TABLES:
        raise ToolError(INVALID_ARGUMENTS, "The speed_prefabs route offers these tables: " + ", ".join(SPEED_TABLES)
                        + ". Other tables open in the dialog.", {"tables": list(SPEED_TABLES)})
    window(call).shell._activate_tool_key(SPEED_TAB)
    tab.open_table(table)  # before the page, whose first visit would read the other table
    tab.show_page("tables")


def _show_row(editor, key) -> None:
    """Select the row on the dialog as a user does: filter by its key, then click it."""

    editor.filter_rows_now(str(key))
    for position in range(editor.rows.rowCount()):
        if editor.rows.item(position, 0).data(_key_role()) == key:
            editor.rows.selectRow(position)
            return
    raise ToolError(NOT_FOUND, f"Row {key} is not listed in the dialog.")


def _key_role():
    from cdmw.ui.new_item import game_tables_editor

    return game_tables_editor._KEY_ROLE


def _show_value(editor, row, position) -> None:
    if not 0 <= position < len(row.values):
        raise ToolError(NOT_FOUND, f"Row {row.key} has values 0 to {len(row.values) - 1}.")
    for line in range(editor.values.rowCount()):
        if editor.values.item(line, 0).data(_key_role()) == position:
            editor.values.selectRow(line)
            return
    raise ToolError(NOT_FOUND, "That value is not listed in the dialog.")


def _open(archive, args) -> None:
    from cdmw.ui.archive_browser.game_table_actions import table_kind

    path = str(args.get("path") or "")
    if path.lower().endswith(".pac"):
        table = DYE_TABLE  # as Edit Dye Materials on that model
    else:
        table = table_kind(path) if path else str(args.get("table") or "")
    if not table:
        raise ToolError(INVALID_ARGUMENTS, "Give the table, or the archive path of a .staticinfobody or "
                                           ".staticinfoheader file, or of a .pac model for its dye materials.")
    if table not in _editable():
        raise ToolError(REFUSED, f"CDMW has no proven values to edit in the {table} table.",
                        {"tables": sorted(_editable())})
    path = path or f"gamedata/binarystaticinfo__/bin/{table}.staticinfobody"
    archive._open_game_table_editor(SimpleNamespace(path=path, basename=path.rsplit("/", 1)[-1]))


def _edit(call):
    args = call.arguments
    action = args["action"]

    def change():
        archive = _archive(call)
        tab = _speed_tab(call)
        if tab is not None and action in ("open", "load"):
            _show_speed_table(call, tab, args)
            return _state(archive, tab=tab)
        if action == "open":
            _open(archive, args)
            return _state(archive)
        dialog = _dialog(archive, tab=tab)
        editor = dialog.editor
        if action == "load":
            table = required(args, "table")
            position = editor.table.findData(table)
            if position < 0:
                raise ToolError(NOT_FOUND, f"The dialog lists no table {table}.", {"tables": sorted(_editable())})
            editor.table.setCurrentIndex(position)
            press(editor.load)
            return _state(archive)
        if action == "name":
            dialog.mod_name.setText(str(required(args, "name")).strip())
            return _state(archive, tab=tab)
        if action == "remove":
            position = required(args, "change")
            if not 0 <= position < editor.pending.rowCount():
                raise ToolError(NOT_FOUND, "There is no change with that number; tables_editor_state lists them.")
            editor.pending.selectRow(position)
            press(editor.remove)
            return _state(archive, tab=tab)
        if action == "clear":
            _clear(editor)
            return _state(archive, tab=tab)
        if action == "scale":
            _scale(dialog, args)
            return _state(archive, tab=tab)
        index = _index(editor)
        if index is None:
            raise ToolError(UNAVAILABLE, "Load a table first.")
        row = _row(index, required(args, "row"))
        _show_row(editor, row.key)
        position = required(args, "value")
        _show_value(editor, row, position)
        dye = row.values[position].rule.kind == "dye_tag"
        if dye:
            editor.shared_slot.setChecked(bool(args.get("same_slot")) and editor.shared_slot.isEnabled())
        elif args.get("same_slot"):
            raise ToolError(INVALID_ARGUMENTS, "same_slot applies to dye materials only.")
        if action == "set":
            if not row.editable:
                raise ToolError(REFUSED, "This row exists only in the DLC copy; a DMM mod cannot change it.")
            text = str(required(args, "new_value"))
            if dye:
                material = text.strip().lower()
                if material not in MATERIALS:
                    raise ToolError(INVALID_ARGUMENTS, "Choose cloth, leather or metal.")
                editor.dye_choice.setCurrentIndex(editor.dye_choice.findData(MATERIALS.index(material)))
            else:
                editor.value.setText(text)
            press(editor.set)
            if editor.message.text().startswith("Enter a value from"):
                raise ToolError(INVALID_ARGUMENTS, editor.message.text())
        else:  # restore
            press(editor.restore)
        return _state(archive, {"row": row.key}, tab=tab)

    return ui(call, change)


def _clear(editor) -> None:
    """Remove every change, with the page's own Remove button."""

    from PySide6.QtWidgets import QAbstractItemView

    if editor.pending.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection:
        editor.pending.selectAll()
        if editor.pending.rowCount():
            press(editor.remove)
        return
    while editor.pending.rowCount():  # the dialog's list takes one selected change at a time
        editor.pending.selectRow(0)
        press(editor.remove)


def _scale(panel, args) -> None:
    """Multiply one speed value on every matching row, with the Game tables page's own row."""

    if getattr(panel, "scale_button", None) is None:
        raise ToolError(REFUSED, "Multiplying a value on every matching row is offered on the Game Tables speed "
                                 "panel only; give where speed_prefabs.")
    editor = panel.editor
    if _index(editor) is None:
        raise ToolError(UNAVAILABLE, "Load a table first.")
    choice = str(required(args, "choice"))
    factor = float(required(args, "factor"))
    editor.search.setText(str(args.get("query") or ""))
    position = panel.scale_field.findData(choice)
    if position < 0:
        offered = [str(panel.scale_field.itemData(number)) for number in range(panel.scale_field.count())]
        raise ToolError(INVALID_ARGUMENTS, f"The loaded {editor.loaded_table()} table offers: "
                        + (", ".join(offered) or "no value to multiply") + ".")
    panel.scale_field.setCurrentIndex(position)
    panel.scale_factor.setValue(factor)
    if not panel.scale_button.isEnabled():
        raise ToolError(NOT_FOUND, "No row matches that text.")
    asked = []
    previous = panel.confirm_bulk
    panel.confirm_bulk = lambda count: asked.append(count) or bool(args.get("confirm"))
    try:
        done = panel.add_scaled_rows()
    finally:
        panel.confirm_bulk = previous
    if not done and asked:
        raise ToolError(REFUSED, f"That adds {asked[0]:,} changes; writing them can take minutes. Give confirm "
                                 "to add them.")
    if not done:
        raise ToolError(INVALID_ARGUMENTS, editor.message.text() or "The values could not be multiplied.")


def _write(call):
    from cdmw.domain.output_paths import OutputPathRefused, check_output_path

    args = call.arguments
    answers = {"confirm": "yes" if args.get("replace") else "no"}
    if args.get("dmm_folder"):
        answers["folder"] = args["dmm_folder"]
    mods = _mods_folder(call, args.get("dmm_folder"))
    if mods is not None:
        try:
            check_output_path(str(mods), game_folder=call.context.game_folder(), allow_existing=True)
        except (OutputPathRefused, ValueError) as refused:
            raise ToolError(REFUSED, str(refused)) from None

    def write():
        archive = _archive(call)
        tab = _speed_tab(call)
        dialog = _dialog(archive, tab=tab)
        if args.get("name"):
            dialog.mod_name.setText(str(args["name"]).strip())
        if not dialog.write.isEnabled():
            press(dialog.write)  # refuses with the button's own reason, before anything is remembered
        # On the UI thread, after the folder and the dialog are checked: the dialog reads it to write there.
        _remember_dmm_folder(args.get("dmm_folder"))
        press(dialog.write)
        return {**_state(archive, tab=tab), "dmm_mods_folder": str(mods) if mods is not None else ""}

    return ui(call, write, answers)


def _mods_folder(call, given):
    """DMM's mods folder the dialog will write into.

    A given dmm_folder is the only folder checked. Without one, the dialog's own lookup applies: the remembered
    folder, then DMM's usual places. Nothing is remembered here: this runs on the tool's call thread, before the
    output path and the page are checked; `_remember_dmm_folder` does that on the UI thread.
    """

    from PySide6.QtCore import QSettings

    from cdmw.services.settings_service import resolve_settings_file_path
    from cdmw.ui.new_item import dmm_send_ui

    # The same settings file the dialog's own chooser reads.
    settings = QSettings(str(resolve_settings_file_path()), QSettings.Format.IniFormat)
    if given:
        install = Path(str(given))
        if not (install / "DMM.exe").is_file():
            raise ToolError(NOT_FOUND, f"{given} is not DMM's folder (the one that contains DMM.exe).")
    else:
        install = dmm_send_ui.find_dmm(str(settings.value(dmm_send_ui.DMM_FOLDER_SETTING, "") or ""))
        if install is None:
            raise ToolError(INVALID_ARGUMENTS, "CDMW does not know DMM's folder yet. Give dmm_folder: the folder "
                                               "that contains DMM.exe.")
    try:
        mods = dmm_send_ui.dmm_mods_folder(install)
    except ValueError as exc:
        raise ToolError(NOT_FOUND, str(exc)) from None
    return mods


def _remember_dmm_folder(given, settings=None):
    """Remember a given DMM folder as DMM's, as the dialog's own chooser does when the user picks one.

    UI thread only: the settings flush is a timer parented to the application. Called once the output path and
    the page have been checked, so a refused call leaves the remembered folder as it was.
    """

    if not given:
        return
    from PySide6.QtCore import QSettings

    from cdmw.services.dmm_send import DMM_FOLDER_SETTING
    from cdmw.services.settings_service import resolve_settings_file_path
    from cdmw.ui.widgets import request_settings_sync

    if settings is None:
        settings = QSettings(str(resolve_settings_file_path()), QSettings.Format.IniFormat)
    settings.setValue(DMM_FOLDER_SETTING, str(Path(str(given))))
    request_settings_sync(settings)


# ----- Game Tables: relations, Used By, recipe dry runs and the page (read-only) ----------
#
# These read the game's tables themselves, on the tool's worker thread, through the same relation
# service the Game Tables page uses: one service per game folder and language, kept while the
# game's build files are unchanged, so a Used By index built once answers later calls quickly.

_RELATION_SERVICES: "OrderedDict[tuple, object]" = OrderedDict()
_LOADED_TABLES: "OrderedDict[tuple, object]" = OrderedDict()
_CACHE_LOCK = threading.Lock()
_TABLE_LOCKS: "dict[tuple, threading.Lock]" = {}
#: Loaded tables kept between calls (questinfo alone is tens of megabytes decoded).
LOADED_KEPT = 6
#: Linked tables read for names in one relations call.
NAMED_TARGETS = 4
#: Recipes one dry run takes.
DRY_RUN_RECIPES = 16
#: Changes and differences a result lists; the counts are always complete.
LISTED = 200
_LANGUAGE = {"type": "string", "maxLength": 16, "default": "eng",
             "description": "The string table language of the names, as the game names its folders (eng, kor ...)."}
_LANGUAGE_NAME = re.compile(r"[a-z]{2,4}(-[a-z]{2,4})?")
_TABLE = {"type": "string", "minLength": 1, "maxLength": 64}
_RECIPE = {"type": "object", "description": "A cdmw_cdpatch_v1 recipe document."}


def _stamp(root: Path) -> tuple:
    """What changes when the game is patched: the build files' sizes and times."""

    stamp = []
    for name in ("meta/0.paver", "meta/0.papgt"):
        try:
            info = (root / name).stat()
            stamp.append((name, info.st_size, info.st_mtime_ns))
        except OSError:
            stamp.append((name, None, None))
    return tuple(stamp)


def _relation_service(call):
    from cdmw.mcp.read_tools import _game_root
    from cdmw.services.game_table_relation_service import for_game

    root = _game_root(call)
    language = str(call.arguments.get("language") or "eng").strip().casefold()
    if not _LANGUAGE_NAME.fullmatch(language):
        raise ToolError(INVALID_ARGUMENTS, f"{language!r} is not a language folder name such as eng or kor.")
    key = (str(root).casefold(), language)
    stamp = _stamp(root)
    with _CACHE_LOCK:
        cached = _RELATION_SERVICES.get(key)
        if cached is not None and cached[0] == stamp:
            _RELATION_SERVICES.move_to_end(key)
            return cached[1]
    try:
        entries = call.context.resident_index(call.cancel_event)
    except ToolError:
        entries = None  # no archives loaded in Browse Archives: the service reads the folder itself
    try:
        service = for_game(root, entries=entries, language=language)
    except ValueError as exc:
        raise ToolError(UNAVAILABLE, str(exc)) from None
    with _CACHE_LOCK:
        for stale in [k for k in _LOADED_TABLES if k[:2] == key]:
            del _LOADED_TABLES[stale]
        _RELATION_SERVICES[key] = (stamp, service)
        while len(_RELATION_SERVICES) > 2:
            _RELATION_SERVICES.popitem(last=False)
    return service


def _loaded(call, service, table: str):
    from cdmw.core.static_table_records import DECODED_TABLES

    if table not in DECODED_TABLES:
        raise ToolError(INVALID_ARGUMENTS, f"CDMW does not decode {table}.", {"tables": sorted(DECODED_TABLES)})
    key = (str(service.game_root).casefold(), service.language, table)

    def kept():
        with _CACHE_LOCK:
            found = _LOADED_TABLES.get(key)
            if found is not None:
                _LOADED_TABLES.move_to_end(key)
            return found

    found = kept()
    if found is not None:
        return found
    with _CACHE_LOCK:
        loading = _TABLE_LOCKS.setdefault(key, threading.Lock())
    # A large table takes many seconds to read, so a second call for it waits for the first.
    while not loading.acquire(timeout=0.2):
        call.check_cancelled()
    try:
        found = kept()
        if found is not None:
            return found
        call.check_cancelled()
        try:
            loaded = service.load(table, stop_event=call.cancel_event)
        except ValueError as exc:
            raise ToolError(NOT_FOUND, str(exc)) from None
        with _CACHE_LOCK:
            _LOADED_TABLES[key] = loaded
            while len(_LOADED_TABLES) > LOADED_KEPT:
                _LOADED_TABLES.popitem(last=False)
        return loaded
    finally:
        loading.release()


def _game_row(loaded, key: int):
    row = loaded.row(key)
    if row is None:
        if key in loaded.view.refused:
            raise ToolError(FAILED, f"{loaded.table} row {key} is there, but CDMW cannot decode the copy the game "
                                    "reads.")
        raise ToolError(NOT_FOUND, f"{loaded.table} has no row {key}.")
    return row


def _plain(value):
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value)


def _relations(call):
    from cdmw.services.game_table_relation_service import BADGE_OVERRIDE, badge

    args = call.arguments
    table, key = str(args["table"]).strip().casefold(), int(args["key"])
    service = _relation_service(call)
    loaded = _loaded(call, service, table)
    row = _game_row(loaded, key)
    names = service.display_names(loaded, stop_event=call.cancel_event)
    references = service.references(loaded, key)
    listed, targets, unnamed = [], {}, set()
    for reference in references:
        relation = reference.relation
        entry = {"value": relation.label, "path": _plain(reference.path), "table": relation.target,
                 "key": reference.value}
        if args.get("names", True) and relation.target not in unnamed:
            if relation.target not in targets and len(targets) >= NAMED_TARGETS:
                unnamed.add(relation.target)
            else:
                if relation.target not in targets:
                    try:
                        linked = _loaded(call, service, relation.target)
                        targets[relation.target] = (linked, service.display_names(linked,
                                                                                   stop_event=call.cancel_event))
                    except ToolError:
                        targets[relation.target] = None
                found = targets[relation.target]
                if found is not None:
                    linked_row = found[0].row(reference.value)
                    entry["found"] = linked_row is not None
                    if linked_row is not None:
                        entry["name"] = found[1].get(reference.value, linked_row.string_key)
        listed.append(entry)
    result: dict[str, object] = {
        "table": table, "key": key, "name": names.get(key, row.string_key), "string_key": row.string_key,
        "copy": badge(row), "references": listed,
    }
    if unnamed:
        result["names_not_read"] = sorted(unnamed)
    if badge(row) == BADGE_OVERRIDE:
        versions = service.layer_versions(loaded, key)
        if len(versions) >= 2:
            base, dlc = versions[0].values, versions[-1].values
            differs = [{"value": name, "base": _plain(base.get(name)), "dlc_01": _plain(dlc.get(name))}
                       for name in sorted(set(base) | set(dlc)) if base.get(name) != dlc.get(name)]
            result["dlc_differences"] = differs[:LISTED]
            result["dlc_difference_count"] = len(differs)
    return result


def _used_by(call):
    args = call.arguments
    table, key = str(args["table"]).strip().casefold(), int(args["key"])
    service = _relation_service(call)
    _game_row(_loaded(call, service, table), key)
    ready = service.used_by_ready(table)

    def progress(done, total, current):
        call.progress(done, total, f"Reading {current}" if current else "")

    found = service.used_by(table, key, stop_event=call.cancel_event, progress=progress)
    return {"table": table, "key": key, "index_was_built": not ready,
            "used_by": [{"table": item.source, "key": item.key, "string_key": item.string_key, "value": item.field}
                        for item in found]}


def _dry_run_recipes(call):
    from cdmw.domain.game_tables.cdpatch_schema import CdpatchError, parse_recipe
    from cdmw.core.static_table_records import DECODED_TABLES
    from cdmw.services.cdpatch_integration import OwnedRecipe, read_installed_mod
    from cdmw.services.cdpatch_service import CdpatchServiceError, read_recipe

    args = call.arguments
    given = [name for name in ("recipe", "recipes", "recipe_path", "mod_folders") if args.get(name)]
    if len(given) != 1:
        raise ToolError(INVALID_ARGUMENTS, "Give one of recipe, recipes, recipe_path or mod_folders.")
    owned = []
    try:
        if args.get("recipe") or args.get("recipes"):
            documents = [args["recipe"]] if args.get("recipe") else list(args["recipes"])
            for position, document in enumerate(documents, 1):
                try:
                    owned.append(OwnedRecipe(f"recipe {position}", parse_recipe(document, tables=DECODED_TABLES)))
                except CdpatchError as exc:
                    raise ToolError(INVALID_ARGUMENTS, f"Recipe {position} is not valid: {exc}") from None
        elif args.get("recipe_path"):
            owned.append(OwnedRecipe(Path(args["recipe_path"]).name, read_recipe(_absolute(args["recipe_path"]))))
        else:
            for folder in args["mod_folders"]:
                mod = read_installed_mod(_absolute(folder, folder=True))
                if mod.error:
                    raise ToolError(INVALID_ARGUMENTS, f"{mod.name}: {mod.error}")
                owned.extend(OwnedRecipe(mod.name, recipe) for recipe in mod.recipes)
            if not owned:
                raise ToolError(NOT_FOUND, "None of these mods carries recipes.")
    except CdpatchServiceError as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    if len(owned) > DRY_RUN_RECIPES:
        raise ToolError(INVALID_ARGUMENTS, f"A dry run takes at most {DRY_RUN_RECIPES} recipes.")
    return owned


def _absolute(text, *, folder=False) -> Path:
    path = Path(str(text))
    if not path.is_absolute() or (os.name == "nt" and not path.drive):
        raise ToolError(INVALID_ARGUMENTS, "The path must be absolute.")
    if not (path.is_dir() if folder else path.is_file()):
        raise ToolError(NOT_FOUND, f"No {'folder' if folder else 'file'} exists at {path}.")
    return path


def _dry_run(call):
    from cdmw.services.cdpatch_integration import TIER_LABELS, build_combined, tier_of
    from cdmw.services.cdpatch_service import CdpatchServiceError

    args = call.arguments
    owned = _dry_run_recipes(call)
    service = _relation_service(call)
    tables = sorted(set().union(*(item.recipe.tables() for item in owned)))
    layers = {}
    for table in tables:
        call.check_cancelled()
        try:
            layers[table] = service.table_layers(table, stop_event=call.cancel_event)
        except ValueError:
            continue  # the recipe's rules on it compile as incompatible
    try:
        merged = build_combined(owned, layers, stack_relative=bool(args.get("stack_relative")),
                                  priority_owners=[str(owner) for owner in args.get("priority") or ()],
                                  stop_event=call.cancel_event)
    except CdpatchServiceError as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    build, combined = merged.build, merged.combined
    recipes = []
    for item in build.compiled:
        recipes.append({
            "owner": combined.owners.get(item.recipe.id, ""),
            "id": combined.recipe_ids.get(item.recipe.id, item.recipe.id),
            "health": TIER_LABELS[tier_of(item.health)],
            "rules": [{"id": report.rule_id, "table": report.table, "health": TIER_LABELS[tier_of(report.health)],
                       "rows_matched": report.matched_rows, "values_changed": report.changed,
                       "values_unchanged": report.unchanged, "values_clamped": report.clamped,
                       "skipped": dict(report.skipped), "messages": list(report.messages)}
                      for report in item.reports]})
    changes = [{"table": value.table, "key": value.key, "string_key": value.string_key,
                "value": value.target if isinstance(value.target, str) else "/".join(map(str, value.target)),
                "copy": "DLC_01" if "." in value.layer else "Base", "before": _plain(value.vanilla),
                "after": _plain(value.after), "by": [combined.owners.get(recipe_id, recipe_id)
                                                     for recipe_id, _rule in value.contributors],
                "stacked": value.stacked}
               for value in build.merge.values]
    return {"health": TIER_LABELS[tier_of(build.health)], "blocked": build.blocked, "recipes": recipes,
            "changes": changes, "change_count": len(changes),
            "conflicts": [conflict.explanation() for conflict in merged.conflicts],
            "problems": list(merged.problems()),
            "kept_once": [{"owner": owner, "recipe": recipe_id, "used_from": kept}
                          for owner, recipe_id, kept in combined.kept_once],
            "note": "A dry run reads the game's tables and writes nothing. Its numbers are not proof of how "
                    "the game plays."}


def game_table_tools():
    return [
        tool("tables.relations", READ,
             "One row of a game table with the rows it links to in other tables (a value that holds another "
             "table's key), their names, which copy the game reads (Base, DLC_01 Override or DLC_01 Only) and, "
             "for a DLC override, the values that differ from the base copy. Reads the game's tables; the "
             "first call on a table takes seconds.",
             "service:GameTableRelationService.references", _relations,
             {"table": _TABLE, "key": _KEY, "language": _LANGUAGE,
              "names": {"type": "boolean", "default": True,
                        "description": "Read the linked tables for the linked rows' names (slower)."}},
             ("table", "key"), runs_on=ON_WORKER, paged="references"),
        tool("tables.used_by", READ,
             "Every row of any game table that refers to this row (Used By). The first call for a table builds "
             "its index, which can take half a minute; later calls answer from it until the game is patched.",
             "service:GameTableRelationService.used_by", _used_by,
             {"table": _TABLE, "key": _KEY}, ("table", "key"), runs_on=ON_WORKER, paged="used_by"),
        tool("tables.cdpatch_dry_run", READ,
             "Dry-run .cdpatch recipes (cdmw_cdpatch_v1) against the installed game: give one recipe, several, "
             "a .cdpatch file, or installed mod folders whose manifest.json carries cdpatch_recipes. Says what "
             "each rule matches and changes (before and after), the Patch Health of each recipe, and the values "
             "two recipes or mods change differently. priority (owners, lowest first) settles those, the last "
             "winning; stack_relative stacks relative rules instead. Nothing is written.",
             "service:cdpatch_integration.build_combined", _dry_run,
             {"recipe": _RECIPE, "recipes": {"type": "array", "items": _RECIPE, "minItems": 1,
                                             "maxItems": DRY_RUN_RECIPES},
              "recipe_path": PATH, "mod_folders": {"type": "array", "items": PATH, "minItems": 1, "maxItems": 32},
              "priority": {"type": "array", "items": TEXT, "maxItems": 64}, "stack_relative": BOOL,
              "language": _LANGUAGE},
             runs_on=ON_WORKER, paged="changes"),
        tool("tables.editor_state", READ,
             "Read Browse Archives' Edit Game Table Values dialog: the loaded table, its rows in pages (query "
             "filters by name, key or, for dye materials, model path), one row's values with row, and the "
             "changes in this mod. Dye materials (experimental) are the partprefabdyeslotinfo table. where "
             "speed_prefabs reads the legacy speed tables panel instead (legacy compatibility route, experimental).",
             "ui:GameTableEditDialog", _read,
             {"query": TEXT, "offset": ROW, "count": {"type": "integer", "minimum": 1, "maximum": 500},
              "row": _KEY, "where": _WHERE}),
        tool("tables.editor_edit", EDIT,
             "Work Edit Game Table Values: open it on a table (table, or path of a .staticinfobody file), load "
             "another table, set a value (row, value, new_value) or restore it, remove a change, or name the "
             "mod; clear removes every change. The dialog's own range checks apply; DLC-only rows cannot "
             "change. Dye materials are experimental. The highlighted preview can differ from gameplay. "
             "Open a .pac model to see its dye channels. Use cloth, leather or metal for new_value. "
             "The same_slot option sets or restores every tag of that "
             "slot for the same model and property. where speed_prefabs works the legacy speed tables panel instead (legacy compatibility route, "
             "experimental): open and load show the panel on aimovespeedinfo or gimmickinfo, and scale "
             "multiplies one speed value (choice: move, turn or push) by factor on every row that query "
             "matches, adding the changes to the mod; the game's value is multiplied, so 1 takes them back, "
             "values that would leave their range are left and counted in message, and more than 5,000 changes "
             "need confirm.",
             "ui:GameTableEditDialog.editor", _edit,
             {"action": choices("open", "load", "set", "restore", "remove", "clear", "scale", "name"),
              "table": TEXT, "path": PATH,
              "row": _KEY, "value": ROW, "new_value": {"type": ["string", "number"]}, "change": ROW,
              "same_slot": BOOL, "name": TEXT, "query": TEXT, "choice": {"type": "string", "enum": ["move", "turn", "push"]},
              "factor": {"type": "number", "minimum": 0.01, "maximum": 100}, "confirm": BOOL, "where": _WHERE},
             ("action",)),
        tool("tables.editor_write", OUTPUT,
             "Press Write DMM Mod: write the changed tables as a new mod in DMM's mods folder. The game's "
             "archives are not changed. replace writes over a mod of the same name CDMW wrote earlier. where "
             "speed_prefabs presses it on the legacy speed tables panel (legacy compatibility route, experimental).",
             "ui:GameTableEditDialog.write", _write,
             {"name": TEXT, "dmm_folder": PATH, "replace": BOOL, "where": _WHERE}, output_folders=("dmm_folder",)),
    ]


__all__ = ["game_table_tools"]
