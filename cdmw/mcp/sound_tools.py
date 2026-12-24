"""Sound banks and replacement audio as typed tools (MCP gap plan item 14, sound part).

All three act on the file selected in Browse Archives, as its right-click entries do
(``view_open`` selects one). ``files.sound_bank_read`` lists what Edit Sound Bank can
change in a ``.bnk``. ``files.sound_bank_write`` fills the editor's own table, Add
Property and Remove Selected Property controls, presses Write Loose Mod, and answers the
mod-ready export prompt. ``files.audio_import`` is Import WAV as Loose Mod. Both write a
mod package under ``folder``; the game archives are never changed. Adding or removing
sounds in a random container stays on the generic controls (``app_ui_act``) for now.

The ``audio.`` tools are Audio & Voiceover's read-only side (plan #1, M3). They read the
archives Browse Archives scanned, on a worker: ``audio.names`` resolves Wwise ids and names
through the shared ``WwiseNameIndex`` (``.pasound``), ``audio.events`` and ``audio.banks``
list what it names, ``audio.buses`` reads the runtime init bank's buses, ``audio.voice_lines``
searches voice lines by speaker, language, base/DLC and subtitle text, and ``audio.state``
reports what the Audio & Voiceover tool shows. None of them writes anything; reading one
sound's versions and replacing sounds are in ``audio_sound_tools``.
"""

from __future__ import annotations

import threading
from pathlib import Path

from cdmw.mcp import mod_ready_prompt
from cdmw.mcp.audio_sound_tools import audio_sound_tools
from cdmw.mcp.errors import (
    CANCELLED,
    INVALID_ARGUMENTS,
    NOT_FOUND,
    UNAVAILABLE,
    ToolError,
)
from cdmw.mcp.names import OUTPUT, READ
from cdmw.mcp.rail_actions import PATH, ROW, TEXT, page, tool, ui, window
from cdmw.mcp.tools import ON_WORKER

_MAX_CHANGES = 500


def _selected(call, extensions: tuple[str, ...], what: str):
    def pick():
        archive = getattr(window(call), "archive", None)
        if archive is None or not hasattr(archive, "_edit_sound_bank_model"):
            raise ToolError(UNAVAILABLE, "Browse Archives is unavailable.")
        entry = archive._current_archive_entry()
        if entry is None or str(entry.extension).lower() not in extensions:
            raise ToolError(UNAVAILABLE, f"Select {what} in Browse Archives first (view_open selects one).")
        return archive, entry

    return call.context.ui_call(pick)


def _model(call):
    from cdmw.core.archive_audio import read_sound_bank_editor_model

    archive, entry = _selected(call, (".bnk",), "a .bnk sound bank")
    call.check_cancelled()
    return archive, entry, read_sound_bank_editor_model(entry)


def _read(call):
    args = call.arguments
    _archive, entry, model = _model(call)
    needle = str(args.get("query") or "").strip().lower()
    rows = [row for row in model.rows if not needle or needle in f"{row.object_id} {row.target}".lower()]
    offset, count = int(args.get("offset") or 0), int(args.get("count") or 100)
    return {
        "path": entry.path, "notes": list(model.notes), "total": len(rows), "offset": offset,
        "values": [{"object": row.object_id, "type": row.kind_name, "value": row.target, "stored": row.value,
                    "whole_number": row.integer, "unit": row.unit} for row in rows[offset:offset + count]],
        "objects": [{"object": obj.object_id, "random_container": obj.kind == 5,
                     "can_add": list(obj.addable_properties), "can_add_range": list(obj.addable_ranges),
                     "sounds": list(obj.children)} for obj in model.objects],
    }


def _number(text: object, label: str) -> str:
    try:
        float(str(text))
    except ValueError:
        raise ToolError(INVALID_ARGUMENTS, f"{label} is not a number: {text}") from None
    return str(text)


def _fill(model, args):
    """Fill Edit Sound Bank with the changes, then press Write Loose Mod (UI thread, inside its exec)."""

    from PySide6.QtWidgets import QPushButton

    values = list(args.get("values") or ())
    adds = list(args.get("add") or ())
    removes = list(args.get("remove") or ())
    if not values and not adds and not removes:
        raise ToolError(INVALID_ARGUMENTS, "Give values, add or remove: nothing would change.")
    if len(values) + len(adds) + len(removes) > _MAX_CHANGES:
        raise ToolError(INVALID_ARGUMENTS, f"Give at most {_MAX_CHANGES} changes in one write.")
    rows = {(row.object_id, row.target): index for index, row in enumerate(model.rows)}
    for change in values:
        if (int(change["object"]), str(change["value"])) not in rows:
            raise ToolError(NOT_FOUND, f"Object {change['object']} has no value {change['value']}; "
                                       "files_sound_bank_read lists them.")
        _number(change["new"], change["value"])
    objects = {obj.object_id: obj for obj in model.objects}
    for change in adds:
        obj = objects.get(int(change["object"]))
        name = str(change["property"])
        kind = "range" if name.endswith(" range") else "property"
        bare = name[:-len(" range")] if kind == "range" else name
        offered = obj.addable_ranges if obj is not None and kind == "range" else (
            obj.addable_properties if obj is not None else ())
        if bare not in offered:
            raise ToolError(NOT_FOUND, f"Object {change['object']} cannot take {name}; files_sound_bank_read "
                                       "lists what each object can add.")
    for change in removes:
        target = str(change["value"])
        if (int(change["object"]), target) not in rows or not target.startswith(("property:", "range:")):
            raise ToolError(NOT_FOUND, f"Object {change['object']} has no added property {target} to remove.")

    def fill(dialog):
        for change in values:
            dialog.table.item(rows[(int(change["object"]), str(change["value"]))], 4).setText(str(change["new"]))
        add_button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Add Property")
        for change in adds:
            name = str(change["property"])
            data = f"range:{name[:-len(' range')]}" if name.endswith(" range") else f"property:{name}"
            dialog.object_combo.setCurrentIndex(dialog.object_combo.findData(int(change["object"])))
            dialog.property_combo.setCurrentIndex(dialog.property_combo.findData(data))
            dialog.value_edit.setText(str(change["new"]))
            add_button.click()
        if removes:
            remove_button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Remove Selected Property")
            dialog.table.clearSelection()
            for change in removes:
                dialog.table.selectRow(rows[(int(change["object"]), str(change["value"]))])
                remove_button.click()
                dialog.table.clearSelection()
        dialog.write_button.click()  # the editor's own check, then the mod-ready prompt
        return dialog.result()

    return fill


def _write(call):
    from cdmw.ui.archive_browser.sound_bank_editor import SoundBankEditorDialog

    args = call.arguments
    folder = Path(str(args["folder"]))
    if not folder.is_dir():
        raise ToolError(INVALID_ARGUMENTS, f"The output folder does not exist: {folder}")
    archive, entry, model = _model(call)
    if not model.rows and not model.objects:
        raise ToolError(UNAVAILABLE, " ".join(model.notes) or "This bank stores nothing the editor can change.")
    dialogs = {SoundBankEditorDialog: _fill(model, args), **mod_ready_prompt.dialogs(args)}
    before = mod_ready_prompt.children(folder)

    def show():
        archive._edit_sound_bank_model(entry, model)
        return {"path": entry.path}

    outcome = ui(call, show, mod_ready_prompt.answers(args), dialogs=dialogs)
    return mod_ready_prompt.wait_for_package(call, folder, before, outcome, "Edit Sound Bank")


def _import(call):
    from cdmw.domain.archives.constants import ARCHIVE_AUDIO_PATCH_EXTENSIONS

    args = call.arguments
    folder = Path(str(args["folder"]))
    source = Path(str(args["source"]))
    if not folder.is_dir():
        raise ToolError(INVALID_ARGUMENTS, f"The output folder does not exist: {folder}")
    if not source.is_file():
        raise ToolError(NOT_FOUND, f"There is no audio file {source}.")
    archive, entry = _selected(call, tuple(ARCHIVE_AUDIO_PATCH_EXTENSIONS), "a sound file (.wem)")
    before = mod_ready_prompt.children(folder)

    def start():
        archive._start_archive_audio_patch(entry)
        return {"path": entry.path}

    outcome = ui(call, start, {**mod_ready_prompt.answers(args), "file": str(source)},
                 dialogs=mod_ready_prompt.dialogs(args))
    return mod_ready_prompt.wait_for_package(call, folder, before, outcome, "Import WAV as Loose Mod")


# --------------------------------------------------------------------------- audio. (read-only)

AUDIO_TAB = "audio_studio"
#: Most rows one search returns before it says it was cut short.
_MAX_ROWS = 5_000
_ROOTS = ("", "sound", "soundcommon")
_CATALOG_LOCK = threading.Lock()
_CATALOG: dict[str, object] = {}


def _archives(call):
    """Browse Archives' scanned listing (or Audio Studio / game-root targeted audio scan):
    (path mapping, flat entries, name lookup)."""

    from cdmw.core.archive_wwise_pasound import entry_lookup_from_mapping
    from cdmw.services.audio_studio_service import scan_audio_archive_entries

    def snapshot():
        archive = getattr(window(call), "archive", None)
        mapping = getattr(archive, "archive_entries_by_normalized_path", None) or {}
        entries = getattr(archive, "archive_entries", None) or ()
        if not mapping:
            workspace = getattr(archive, "_audio_studio_workspace", None)
            if workspace is not None and hasattr(workspace, "current_entries_mapping"):
                mapping = workspace.current_entries_mapping() or {}
                entries = workspace.current_archive_entries() or ()
        edit = getattr(archive, "archive_package_root_edit", None)
        game_root = str(edit.text() or "").strip() if edit is not None and hasattr(edit, "text") else ""
        return mapping, entries, game_root

    mapping, entries, game_root = call.context.ui_call(snapshot)
    if not mapping and game_root:
        call.check_cancelled()
        mapping, entries = scan_audio_archive_entries(game_root)
    if not mapping:
        raise ToolError(UNAVAILABLE, "Set the Crimson Desert game folder in Browse Archives first; the audio tools read it.")
    return mapping, entries, entry_lookup_from_mapping(mapping)


def _names(call, names_lookup):
    from cdmw.core.archive_wwise_pasound import (
        SHARED_WWISE_NAME_INDEX,
        wwise_name_index_for_archives,
    )

    call.check_cancelled()
    names = wwise_name_index_for_archives(names_lookup)
    if names is None:
        error = SHARED_WWISE_NAME_INDEX.error
        raise ToolError(UNAVAILABLE, "The archives hold no .pasound that decodes" + (f": {error}" if error else "."))
    return names


def _root(args) -> str:
    root = str(args.get("root") or "").casefold()
    if root not in _ROOTS:
        raise ToolError(INVALID_ARGUMENTS, f"root is sound or soundcommon, not {root}.")
    return root


def _event_row(names, root: str, event) -> dict:
    bank = names.event_bank(event.short_id, root=root)
    return {"name": event.name, "id": event.short_id, "root": root,
            "bank": bank.name if bank is not None else "", "bank_id": bank.short_id if bank is not None else None,
            "radius_m": round(float(event.radius), 3) if event.attenuated else None,
            "duration_ms": None if event.endless else event.duration_ms, "endless": event.endless}


def _bank_paths(names, mapping) -> dict:
    from cdmw.services.audio_studio_service import (
        bank_choices,
        lookup_from_browser_mapping,
    )

    return {(choice.root, choice.bank.short_id): choice.path
            for choice in bank_choices(names, lookup_from_browser_mapping(mapping))}


def _bank_row(root: str, bank, paths: dict) -> dict:
    return {"name": bank.name, "id": bank.short_id, "root": root, "localized": bank.localized,
            "file": bank.file_name, "path": paths.get((root, bank.short_id), ""), "events": len(bank.event_keys)}


def _audio_names(call):
    from cdmw.core.archive_wwise_pasound import COMMON_BUS_WORDS, wwise_short_id

    args = call.arguments
    root = _root(args)
    wanted = [(int(value), "") for value in args.get("ids") or ()]
    wanted += [(wwise_short_id(str(text)), str(text)) for text in args.get("names") or ()]
    if not wanted:
        raise ToolError(INVALID_ARGUMENTS, "Give ids (Wwise ShortIDs) or names to resolve.")
    mapping, _entries, names_lookup = _archives(call)
    names = _names(call, names_lookup)
    paths = None
    rows = []
    for short_id, asked in wanted:
        call.check_cancelled()
        matches = names.names_for_id(short_id, root=root)
        row = {"id": short_id, "names": [{"name": item.name, "kind": item.kind, "root": item.root} for item in matches],
               "source": "pasound" if matches else ""}
        if asked:
            row["asked"] = asked
        for item in matches:
            if item.kind == "event" and "event" not in row:
                row["event"] = _event_row(names, item.root, names.event(short_id, root=item.root))
            elif item.kind == "bank" and "bank" not in row:
                paths = paths if paths is not None else _bank_paths(names, mapping)
                row["bank"] = _bank_row(item.root, names.bank(short_id, root=item.root), paths)
        rows.append(row)
    unresolved = [row["id"] for row in rows if not row["names"]]
    if unresolved and args.get("guess", True):
        guesses = names.hash_matched_names(unresolved, COMMON_BUS_WORDS)
        for row in rows:
            if row["id"] in guesses:
                row.update(guess=guesses[row["id"]], source="hash_matched")
    notes = ["A hash_matched name is a guess: .pasound does not store it, and FNV-1 32 can collide."] if any(
        row["source"] == "hash_matched" for row in rows) else []
    return {"language": names.language, "roots": list(names.roots), "ids": rows, "notes": notes}


def _audio_events(call):
    args = call.arguments
    root = _root(args)
    needle = str(args.get("query") or "").strip().casefold()
    bank_text = str(args.get("bank") or "").strip()
    _mapping, _entries, names_lookup = _archives(call)
    names = _names(call, names_lookup)
    bank_keys = None
    if bank_text:
        from cdmw.core.archive_wwise_pasound import wwise_short_id

        short_id = int(bank_text) if bank_text.isdigit() else wwise_short_id(bank_text)
        found = [(item_root, bank) for item_root, bank in names.banks(root=root) if bank.short_id == short_id]
        if not found:
            raise ToolError(NOT_FOUND, f"No bank {bank_text} is named in .pasound; audio_banks lists them.")
        bank_keys = {(item_root, key) for item_root, bank in found for key in bank.event_keys}
    rows, matching = [], 0
    for index, (item_root, event) in enumerate(names.events(root=root)):
        if index % 20_000 == 0:
            call.check_cancelled()
        if needle and needle not in event.name.casefold():
            continue
        if bank_keys is not None and (item_root, event.key) not in bank_keys:
            continue
        matching += 1
        if len(rows) < _MAX_ROWS:
            rows.append(_event_row(names, item_root, event))
    return {"events": rows, "matching": matching, "truncated": matching > len(rows)}


def _audio_banks(call):
    args = call.arguments
    root = _root(args)
    needle = str(args.get("query") or "").strip().casefold()
    mapping, _entries, names_lookup = _archives(call)
    names = _names(call, names_lookup)
    paths = _bank_paths(names, mapping)
    rows = [_bank_row(item_root, bank, paths) for item_root, bank in names.banks(root=root)
            if not needle or needle in bank.name.casefold()]
    if args.get("in_archives_only"):
        rows = [row for row in rows if row["path"]]
    rows.sort(key=lambda row: (row["name"].casefold(), row["root"]))
    return {"banks": rows}


def _audio_buses(call):
    from cdmw.services.audio_studio_service import (
        AudioStudioError,
        load_mixer_view,
        lookup_from_browser_mapping,
    )

    mapping, _entries, names_lookup = _archives(call)
    names = _names(call, names_lookup)
    try:
        view = load_mixer_view(lookup_from_browser_mapping(mapping), names, stop_event=call.cancel_event)
    except AudioStudioError as exc:
        raise ToolError(UNAVAILABLE, str(exc)) from None
    buses = [{"id": row.object_id, "kind": row.kind, "name": row.name, "source": row.name_source,
              "parent": row.parent_id, "depth": row.depth, "values": dict(row.values), "can_add": list(row.addable)}
             for row in view.rows]
    named = {}
    for root in names.roots:
        source = names.source(root)
        named[root] = {"aux_buses": [{"name": item.name, "id": item.short_id} for item in source.aux_buses],
                       "audio_devices": [{"name": item.name, "id": item.short_id} for item in source.devices]}
    return {"path": view.path, "buses": buses, "named": named, "notes": list(view.notes)}


def _studio(call):
    """The Audio & Voiceover widget if it was built (UI thread), else None."""

    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    shell = getattr(window(call), "shell", None)
    widgets = getattr(shell, "_tool_widgets_by_key", None) or {}
    return created_tool_widget(widgets.get(AUDIO_TAB))


def _voice_catalog(call, entries, mapping, language: str):
    """The studio's catalog when it holds this subtitle language, else one built here and kept per listing."""

    from cdmw.services.audio_studio_service import lookup_from_browser_mapping
    from cdmw.services.voiceover_service import attach_speakers, build_voice_catalog

    def from_studio():
        studio = _studio(call)
        page = getattr(studio, "voiceover_page", None)
        catalog, subtitles = getattr(page, "catalog", None), getattr(page, "subtitles", None)
        if catalog is not None and subtitles is not None and subtitles.language == language:
            return catalog.lines, subtitles
        return None

    shown = call.context.ui_call(from_studio)
    if shown is not None:
        return shown
    key = (id(entries), len(entries), language)
    with _CATALOG_LOCK:
        if _CATALOG.get("key") == key and _CATALOG.get("entries") is entries:
            return _CATALOG["lines"], _CATALOG["subtitles"]
    catalog = build_voice_catalog(entries, lookup_from_browser_mapping(mapping), language,
                                  stop_event=call.cancel_event)
    lines = attach_speakers(catalog.lines, catalog.subtitles)
    with _CATALOG_LOCK:
        _CATALOG.clear()
        _CATALOG.update(key=key, entries=entries, lines=lines, subtitles=catalog.subtitles)
    return lines, catalog.subtitles


def _audio_voice_lines(call):
    from cdmw.domain.audio.voiceover_matching import (
        SOURCE_ALL,
        VoiceFilter,
        filter_voice_lines,
    )
    from cdmw.domain.cancellation import RunCancelled

    args = call.arguments
    language = str(args.get("subtitle_language") or "eng")
    mapping, entries, _names_lookup = _archives(call)
    if not entries:
        raise ToolError(UNAVAILABLE, "Scan the game's archives in Browse Archives first; voice lines are listed from it.")
    try:
        lines, subtitles = _voice_catalog(call, entries, mapping, language)
    except RunCancelled:
        raise ToolError(CANCELLED, "Listing voice lines was cancelled.") from None
    wanted = VoiceFilter(str(args.get("speaker") or ""), str(args.get("language") or ""),
                         str(args.get("source") or SOURCE_ALL), str(args.get("text") or ""),
                         bool(args.get("named_only")))
    key = str(args.get("string_key") or "").strip().casefold()
    found = filter_voice_lines(lines, wanted, subtitles, stopped=call.cancelled)
    call.check_cancelled()
    if key:
        found = [line for line in found if line.string_key == key]
    rows = []
    for line in found[:_MAX_ROWS]:
        subtitle = subtitles.get(line.string_key) if line.string_key else None
        rows.append({"path": line.path, "speaker": line.speaker, "language": line.language, "source": line.source,
                     "numeric": line.numeric, "string_key": line.string_key,
                     "subtitle_table": subtitle.table if subtitle else "", "subtitle": subtitle.text if subtitle else ""})
    return {"subtitle_language": subtitles.language, "lines_listed": len(lines), "matching": len(found),
            "truncated": len(found) > len(rows), "lines": rows}


def _audio_state(call):
    def read():
        studio = _studio(call)
        if studio is None and call.arguments.get("open"):
            studio = page(call, AUDIO_TAB)
        if call.arguments.get("open"):
            window(call).shell._activate_tool_key(AUDIO_TAB)
        if studio is None:
            return {"built": False, "note": "Audio & Voiceover has not been opened; open true opens it."}
        names = studio.names
        hirc, mixer, voice = studio.hirc_page, studio.mixer_page, studio.voiceover_page
        tray = getattr(studio, "replacements", None)
        bank_view = getattr(hirc, "view", None)
        mixer_view = getattr(mixer, "view", None)
        catalog = getattr(voice, "catalog", None)
        subtitles = getattr(voice, "subtitles", None)
        current = voice.current_filter() if hasattr(voice, "current_filter") else None
        return {
            "built": True,
            "page": studio.tabs.tabText(studio.tabs.currentIndex()).replace("&&", "&"),
            "status": studio.status_label.text(),
            "names": None if names is None else {"language": names.language, "counts": names.counts()},
            "banks_listed": len(studio.bank_choices),
            "open_bank": None if bank_view is None else {
                "path": bank_view.path, "name": bank_view.bank_name, "root": bank_view.root,
                "events": len(bank_view.tree.events), "objects": bank_view.object_count,
                "decoded": bank_view.decoded_count, "embedded_media": len(bank_view.embedded_media)},
            "mixer": None if mixer_view is None else {"path": mixer_view.path, "buses": len(mixer_view.rows)},
            "voiceover": {
                "lines_listed": len(catalog.lines) if catalog is not None else 0,
                "subtitle_language": subtitles.language if subtitles is not None else "",
                "filter": None if current is None else {"speaker": current.speaker, "language": current.language,
                                                        "source": current.source, "text": current.text,
                                                        "named_only": current.named_only},
                "matching": len(getattr(voice, "matching", ()) or ()),
            },
            "batch": {"targets": list(getattr(tray, "targets", ()) or ()),
                      "with_replacement": len(getattr(tray, "sources", {}) or {}),
                      "volume_changes": mixer.change_count() if hasattr(mixer, "change_count") else 0,
                      "status": tray.status_label.text() if tray is not None else ""},
        }

    return call.context.ui_call(read)


_VALUE = {"type": "object", "additionalProperties": False, "required": ["object", "value", "new"],
          "properties": {"object": ROW, "value": TEXT, "new": {"type": ["number", "string"]}}}
_ADD = {"type": "object", "additionalProperties": False, "required": ["object", "property", "new"],
        "properties": {"object": ROW, "property": TEXT, "new": {"type": ["number", "string"]}}}
_REMOVE = {"type": "object", "additionalProperties": False, "required": ["object", "value"],
           "properties": {"object": ROW, "value": TEXT}}
_PACKAGE = {"folder": PATH, **mod_ready_prompt.SCHEMA}


def sound_tools():
    return [
        tool("files.sound_bank_read", READ,
             "List what Edit Sound Bank can change in the .bnk selected in Browse Archives: its stored values "
             "(object, value name, stored value, unit) in pages, filtered by query, and each object's addable "
             "properties and the sounds in its random container.",
             "ui:SoundBankEditorDialog", _read,
             {"query": TEXT, "offset": ROW, "count": {"type": "integer", "minimum": 1, "maximum": 500}},
             runs_on=ON_WORKER),
        tool("files.sound_bank_write", OUTPUT,
             "Edit Sound Bank as Loose Mod: give values new numbers (object, value, new), add properties "
             "(object, property, new; a range takes \"min, max\") or remove added ones (object, value), then "
             "write the edited bank as a mod package under folder, with the package title, version, author and "
             "description given. The editor checks every value; the game archives are not changed. Test the "
             "mod in game.",
             "ui:SoundBankEditorDialog.write_button", _write,
             {"values": {"type": "array", "items": _VALUE, "maxItems": _MAX_CHANGES},
              "add": {"type": "array", "items": _ADD, "maxItems": _MAX_CHANGES},
              "remove": {"type": "array", "items": _REMOVE, "maxItems": _MAX_CHANGES}, **_PACKAGE},
             ("folder",), output_folders=("folder",), runs_on=ON_WORKER),
        tool("files.audio_import", OUTPUT,
             "Import WAV as Loose Mod: replace the sound file selected in Browse Archives with source (.wav, "
             ".ogg, .mp3 or .wem) and write it, with the banks that play it, as a mod package under folder. "
             "The game archives are not changed. Test the mod in game.",
             "ui:archive.import_wav_loose_mod", _import,
             {"source": PATH, **_PACKAGE}, ("source", "folder"), output_folders=("folder",), runs_on=ON_WORKER),
        *audio_tools(),
        *audio_sound_tools(),
    ]


def audio_tools():
    from cdmw.domain.audio.voiceover_matching import (
        SOURCE_ALL,
        SOURCE_BASE,
        SOURCE_DLC,
        VOICE_LANGUAGES,
    )

    root = {"type": "string", "enum": list(_ROOTS), "description": "sound or soundcommon; empty for both."}
    ids = {"type": "array", "maxItems": 256, "items": {"type": "integer", "minimum": 0, "maximum": 0xFFFFFFFF}}
    texts = {"type": "array", "maxItems": 256, "items": {**TEXT, "minLength": 1}}
    keywords = ("audio", "sound", "wwise", "voiceover", "audio & voiceover")
    return [
        tool("audio.names", READ,
             "Resolve Wwise ids (ShortIDs) or names (hashed to ShortIDs) through the game's .pasound: every match "
             "with its kind (event, bank, switch, state, game_parameter, trigger, aux_bus, audio_device) and root "
             "(sound or soundcommon), an event's bank, attenuation radius and duration, a bank's file and path. "
             "Ids .pasound does not name (normal buses) get a hash_matched guess unless guess is false.",
             "service:archive_wwise_pasound.WwiseNameIndex", _audio_names,
             {"ids": ids, "names": texts, "root": root, "guess": {"type": "boolean", "default": True}},
             runs_on=ON_WORKER, keywords=keywords),
        tool("audio.events", READ,
             "List the Wwise events .pasound names, filtered by query (part of the name) and bank (name or "
             "ShortID): name, id, root, bank, attenuation radius in metres (null when not attenuated) and duration "
             f"in ms (null when endless). At most {_MAX_ROWS:,} rows; matching counts them all.",
             "service:archive_wwise_pasound.WwiseNameIndex", _audio_events,
             {"query": TEXT, "bank": TEXT, "root": root}, runs_on=ON_WORKER, paged="events", keywords=keywords),
        tool("audio.banks", READ,
             "List the sound banks .pasound names: name, ShortID, root, whether it ships per language, its .bnk "
             "file, the archive path the scanned archives hold it at (empty when they do not) and its event count.",
             "service:audio_studio_service.bank_choices", _audio_banks,
             {"query": TEXT, "root": root, "in_archives_only": {"type": "boolean", "default": False}},
             runs_on=ON_WORKER, paged="banks", keywords=keywords),
        tool("audio.buses", READ,
             "Read the runtime init bank's (sound/windows) audio and auxiliary buses as the Volume tab shows them: id, "
             "name and where it came from (pasound, or hash_matched for a guess), parent, stored BusVolume/Volume "
             "values and what each can add; plus the auxiliary buses and audio devices .pasound names.",
             "service:audio_studio_service.load_mixer_view", _audio_buses, runs_on=ON_WORKER, keywords=keywords),
        tool("audio.voice_lines", READ,
             "Search voice lines (named and localized numeric .wem) as the Voice Lines tab does: by speaker, voice "
             "language, source (base or dlc_01), text (in the subtitle, string key or file name), string_key and "
             "named_only, with subtitles from subtitle_language (eng, kor, jpn, ...). Each line gives its path, "
             f"speaker, string key and subtitle. At most {_MAX_ROWS:,} rows; the first call lists voice lines "
             "and reads subtitles, which takes a while.",
             "service:voiceover_service.build_voice_catalog", _audio_voice_lines,
             {"speaker": TEXT, "language": {"type": "string", "enum": ["", *VOICE_LANGUAGES]},
              "source": {"type": "string", "enum": [SOURCE_ALL, SOURCE_BASE, SOURCE_DLC]}, "text": TEXT,
              "string_key": TEXT, "named_only": {"type": "boolean", "default": False},
              "subtitle_language": {"type": "string", "maxLength": 16, "default": "eng"}},
             runs_on=ON_WORKER, paged="lines", keywords=keywords),
        tool("audio.state", READ,
             "What the Audio & Voiceover tool shows: its tab, status, the Wwise names it loaded, the bank open in "
             "Sound Banks, the Volume tab, the Voice Lines filter and matches, and what waits to be exported "
             "(replacements and volume changes). open true opens the tool first.",
             "ui:AudioStudioWorkspace", _audio_state, {"open": {"type": "boolean", "default": False}},
             keywords=keywords),
    ]


__all__ = ["audio_tools", "sound_tools"]
