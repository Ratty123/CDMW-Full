"""What Browse Archives offers for one file, in the same groups everywhere.

The file tree's right-click menu and the four buttons above the preview list the
same actions from here: open the file in a tool, export it, find related files,
and the advanced (raw data) actions. Only actions that work for the file are
listed. Actions that also have a button keep that button's enabled state, so a
running task takes them away in both places.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMenu, QToolButton

from cdmw.domain.archives.constants import (
    ARCHIVE_AUDIO_EXPORT_EXTENSIONS,
    ARCHIVE_AUDIO_PATCH_EXTENSIONS,
    ARCHIVE_MESH_EXTENSIONS,
)
from cdmw.models import ArchiveEntry

#: Group key -> the title its menu or button has.
GROUP_TITLES = {
    "open": "Open",
    "export": "Export",
    "related": "Find Related",
    "advanced": "Advanced",
}
GROUP_TOOLTIPS = {
    "open": "Open or edit the selected file.",
    "export": "Export or extract the selected file, or every selected or listed file.",
    "related": "Find the files that belong to the selected file.",
    "advanced": "Raw data, JSON and XML edits, and byte patches of the selected file.",
}
STRUCTURED_EXTENSIONS = frozenset({
    ".meshinfo", ".motionblending", ".paa", ".paa_metabin", ".pae", ".paem", ".papr", ".paseq", ".paseqc",
    ".paschedule", ".paschedulepath", ".pastage", ".prefab", ".pappt", ".pamhc", ".seqmt",
})


@dataclass(slots=True)
class FileMenuItem:
    text: str
    run: Callable[[], object] | None
    tooltip: str = ""
    enabled: bool = True
    #: A line above this item.
    separated: bool = False
    #: Names an item the caller handles after the native menu closed.
    key: str = ""


@dataclass(slots=True)
class FileMenu:
    open: list[FileMenuItem] = field(default_factory=list)
    view: list[FileMenuItem] = field(default_factory=list)
    export: list[FileMenuItem] = field(default_factory=list)
    related: list[FileMenuItem] = field(default_factory=list)
    advanced: list[FileMenuItem] = field(default_factory=list)


def _button_item(browser: object, attribute: str, text: str) -> list[FileMenuItem]:
    """The button's action, listed only while the button works."""

    button = getattr(browser, attribute, None)
    if button is None or not button.isEnabled():
        return []
    return [FileMenuItem(text, button.click, button.toolTip())]


def _mesh_items(browser, entry: ArchiveEntry, menu: FileMenu) -> None:
    from cdmw.ui.archive_browser.context_commands import scene_add_reason

    bridge = getattr(browser, "archive_remote_bridge", None)
    menu.open.append(FileMenuItem("Open in Mesh Editor", None, key="open_mesh_editor"))
    in_set = callable(getattr(bridge, "item_set_contains", None)) and bridge.item_set_contains(entry)
    if in_set:
        def open_set(target=entry) -> None:
            from cdmw.ui.mesh_editor.item_set_preparation import prepare_item_set_for_editor

            # This open takes the Scene panel's unticked parts, and no later one (8.9).
            take = getattr(browser.shell, "_take_pending_hidden_parts_for_open", None)
            if callable(take):
                take()
            prepare_item_set_for_editor(browser.shell, target, edit_set=True)

        menu.open.append(FileMenuItem("Open set in Mesh Editor", lambda: QTimer.singleShot(0, open_set)))
    why = scene_add_reason(browser, entry)
    if why:
        tooltip = why
    elif bridge.scene_file_count():
        tooltip = (
            f"Show this model in the preview with the scene's other models. Models in the scene now: "
            f"{bridge.scene_file_count()}. Open ticked parts in Mesh Editor then edits them together."
        )
    else:
        tooltip = "Start a scene with this model, then add more models to show them together."
    menu.open.append(FileMenuItem("Add to scene", None if why else (lambda: bridge.add_to_scene()),
                                  tooltip, enabled=not why))
    menu.open.append(FileMenuItem("Continue Earlier Work...", None,
                                  "Show your saved drafts and built mods made from this file.", key="continue_work"))
    if in_set:
        menu.view.append(FileMenuItem("Preview only this file", bridge.preview_only_current_file))
    menu.export.append(FileMenuItem(
        "Export Model...", lambda: browser._open_archive_model_export(entry),
        "Export this model, or every selected model, as GLB, FBX or OBJ."))


def _tool_items(browser, entry: ArchiveEntry, menu: FileMenu) -> None:
    """The tool that edits this kind of file, and its raw data actions."""

    extension = str(entry.extension or "").lower()
    if extension == ".pac":
        menu.open.append(FileMenuItem(
            "Edit Dye Materials...", lambda: browser._open_game_table_editor(entry),
            "Switch this model's dye channels between cloth, leather and metal, and save a DMM mod. "
            "Experimental. The highlighted dye preview can differ from gameplay."))
    if extension == ".dds":
        menu.open.append(FileMenuItem("Open in Textures", lambda: browser._open_archive_entry_in_textures(entry),
                                      "Edit this texture in Textures."))
    if extension == ".hkx":
        menu.open.append(FileMenuItem(
            "Edit HKX Physics...", lambda: browser._open_hkx_physics_editor_for_entry(entry),
            "Change ragdoll joint limits and stiffness, rename physics names, or swap an item's collision, and save a "
            "DMM mod. Experimental: edited physics has not been tested in game."))
    menu.advanced += _button_item(browser, "archive_hkx_placement_button", "Edit HKX Placement...")
    menu.advanced += _button_item(browser, "archive_hkx_edit_button", "Edit HKX as Text...")
    if extension in STRUCTURED_EXTENSIONS:
        menu.advanced.append(FileMenuItem("Inspect Structured Data...", lambda: browser._inspect_current_archive_binary_sidecar()))
        menu.advanced.append(FileMenuItem("Export Decode JSON...", lambda: browser._export_current_archive_binary_sidecar_json()))
    if extension == ".prefab":
        menu.open.append(FileMenuItem("Open Prefab Inspector (Quick Dialog)...",
                                      lambda: browser._open_current_archive_prefab_inspector(),
                                      "Browse the prefab's objects and declared fields, and retarget its asset paths."))
        menu.advanced.append(FileMenuItem("Export Prefab Edit JSON...", lambda: browser._export_current_archive_prefab_edit_json()))
        menu.advanced.append(FileMenuItem("Import Prefab Edit JSON...", lambda: browser._import_current_archive_prefab_edit_json()))
    if extension == ".pab":
        menu.open.append(FileMenuItem(
            "Add Bones...", lambda: browser._open_current_archive_pab_bone_editor(),
            "Add child bones for capes, long hair or tails, then save the skeleton as a mod-ready loose package. "
            "Experimental: a skeleton with added bones has not been tested in game."))
        menu.advanced.append(FileMenuItem("Export Skeleton Edit JSON...", lambda: browser._export_current_archive_pab_edit_json(),
                                          "Write the skeleton's bones as JSON with an empty list for adding child bones."))
        menu.advanced.append(FileMenuItem(
            "Import Skeleton Edit JSON...", lambda: browser._import_current_archive_pab_edit_json(),
            "Add the child bones listed in Skeleton Edit JSON and write the skeleton as a mod-ready loose package."))
    if extension in {".paac", ".paacdesc"}:
        _chart_items(browser, entry, menu)
    if extension == ".paseq":
        menu.open.append(FileMenuItem("Edit Skinned Decal...", lambda: browser._edit_archive_skinned_decal(entry)))
    if extension in {".paseq", ".paseqc", ".pastage", ".pabgh"}:
        menu.advanced.append(FileMenuItem(
            "Edit Structured Data Safely...", lambda: browser._edit_archive_structured_binary_sidecar(entry),
            "Create an edited sidecar copy using only fixed-size string edits or validated PABGH table rows."))
    from cdmw.services.material_sidecar_service import is_material_sidecar_entry

    if is_material_sidecar_entry(entry):
        menu.open.append(FileMenuItem("Edit Material Values...", lambda: browser._open_material_sidecar_editor(entry),
                                      "Inspect and edit values in this material sidecar and export a DMM loose mod."))
    if extension in {".staticinfoheader", ".staticinfobody"}:
        from cdmw.core.static_table_records import DECODED_TABLES
        from cdmw.ui.archive_browser.game_table_actions import table_kind

        known = table_kind(entry.path) in DECODED_TABLES
        menu.open.append(FileMenuItem(
            "Edit Game Table Values...", (lambda: browser._open_game_table_editor(entry)) if known else None,
            "Change values in this table's rows and export a DMM mod or loose files." if known
            else f"CDMW has no closed record schema to edit {entry.basename} safely yet.",
            enabled=known))
    _audio_items(browser, entry, extension, menu)


def _chart_items(browser, entry: ArchiveEntry, menu: FileMenu) -> None:
    from cdmw.services.action_chart_edit_service import is_editable_action_chart_path
    from cdmw.ui.archive_browser.speed_tuning_actions import COMMAND_LABEL

    if is_editable_action_chart_path(entry.path):
        menu.open.append(FileMenuItem(
            "Edit Action Chart (Experimental)...", lambda: browser._open_current_archive_action_chart_editor(),
            "Change the chart's clips, blend spaces, sockets, effects and timing, then export a DMM mod."))
        menu.open.append(FileMenuItem(COMMAND_LABEL, lambda: browser._open_current_archive_speed_tuning()))
        menu.open.append(FileMenuItem(
            "Open in Motion & Combat", lambda: browser._open_current_archive_chart_in_motion_combat(),
            "See this chart's combat events and play its moves on its own skeleton (Moves & Animation > Moves)."))
    menu.related.append(FileMenuItem("Find Action Chart by Character...", lambda: browser._open_action_chart_finder(),
                                     "Pick a character and weapon slot to open the chart it uses."))


def _audio_items(browser, entry: ArchiveEntry, extension: str, menu: FileMenu) -> None:
    if extension in {".pasound", ".bnk", ".wem"}:
        menu.open.append(FileMenuItem(
            "Open in Audio & Voiceover", lambda: browser._open_audio_studio(entry.path),
            "Show the Wwise names this file holds in Audio & Voiceover." if extension == ".pasound" else ""))
    if extension in ARCHIVE_AUDIO_EXPORT_EXTENSIONS or extension in ARCHIVE_AUDIO_PATCH_EXTENSIONS:
        menu.export.append(FileMenuItem("Export WAV...", lambda: browser._start_archive_audio_export(entry)))
    if extension in ARCHIVE_AUDIO_PATCH_EXTENSIONS:
        menu.open.append(FileMenuItem("Import WAV as Loose Mod...", lambda: browser._start_archive_audio_patch(entry)))
    if extension == ".bnk":
        menu.open.append(FileMenuItem("Replace Embedded Sound as Loose Mod...",
                                      lambda: browser._start_archive_bank_media_replace(entry)))
        menu.open.append(FileMenuItem("Edit Sound Bank as Loose Mod...",
                                      lambda: browser._start_archive_sound_bank_edit(entry)))


def file_menu_for(browser, entry: ArchiveEntry) -> FileMenu:
    """Every action Browse Archives has for ``entry``, by group."""

    # A right-click moves the selection first; the items that follow a button need its state for this file.
    update = getattr(browser, "_update_archive_model_action_controls", None)
    if callable(update) and hasattr(browser, "archive_hkx_edit_button"):
        update(browser._archive_model_preview_controls_target())
    menu = FileMenu()
    menu.view += [
        FileMenuItem("Preview", lambda: browser._render_archive_preview(entry)),
        FileMenuItem("Open Preview Window...", lambda: browser._open_archive_reference_preview_entry(entry)),
    ]
    if entry.extension in ARCHIVE_MESH_EXTENSIONS:
        _mesh_items(browser, entry, menu)
    _tool_items(browser, entry, menu)
    menu.view += [
        FileMenuItem("Copy Filename", lambda: browser._copy_archive_entry_filename(entry),
                     "Copy only the archive file name, without folders."),
        FileMenuItem("Show Only This File", lambda: browser._scope_current_archive_entry_only(),
                     "List only this file. Clear the search to list all files again."),
    ]

    menu.export += [
        FileMenuItem("Export File...", lambda: browser._export_archive_reference_entry(entry, title="Export Archive File"),
                     "Save this file where you choose.", separated=True),
        FileMenuItem("Extract File...", lambda: browser._extract_current_archive_file(),
                     "Extract this file into its game folders."),
        FileMenuItem("Extract Selected", lambda: browser.extract_selected_archive_entries(),
                     "Extract every selected file into its game folders."),
        FileMenuItem("Extract Filtered", lambda: browser.extract_filtered_archive_entries(),
                     "Extract every file the list shows now into its game folders."),
    ]
    if browser._archive_entry_supports_family_context_actions(entry):
        menu.related = [
            FileMenuItem("Asset Family...", lambda: browser._open_archive_asset_family_workspace_dialog(entry),
                         "Show the models, textures, materials and other files that belong together."),
            FileMenuItem("Filter to Family",
                         lambda: browser._scope_archive_asset_family_for_entry(entry, include_hints=False),
                         "Filter Archive Files to the required/recommended files in this Asset Family."),
            *menu.related,
        ]
        menu.export.append(FileMenuItem(
            "Export Family...", lambda: browser._export_archive_asset_family_for_entry(entry, include_hints=False),
            "Export the resolved files in the selected asset family.", separated=True))
    if entry.extension in ARCHIVE_MESH_EXTENSIONS:
        menu.export.append(FileMenuItem(
            "Export Character and Related Game Files...",
            lambda: browser._export_character_dependency_package_for_entry(entry),
            "Collect the selected body/model with its strict appearance, prefab, material, texture, skeleton, physics, "
            "and motion dependencies."))
    menu.related += _button_item(browser, "archive_appearance_composite_button", "Composite Preview...")

    menu.advanced.append(FileMenuItem("Import Loose Mod Folder...", lambda: browser._open_archive_loose_mod_overlay_dialog(),
                                      "Load a whole loose mod folder, match its files and write selected replacements as one loose package.",
                                      separated=bool(menu.advanced)))
    for attribute, text in (
        ("archive_hkx_export_json_button", "Export HKX JSON..."),
        ("archive_hkx_import_json_button", "Import HKX JSON..."),
        ("archive_hkx_export_xml_button", "Export HKX XML..."),
        ("archive_hkx_import_xml_button", "Import HKX XML..."),
        ("archive_hkx_export_havok_xml_view_button", "Export Havok XML View..."),
    ):
        menu.advanced += _button_item(browser, attribute, text)
    menu.advanced.append(FileMenuItem(
        "Inspect / Patch Hex (Advanced)...", lambda: browser._open_hex_inspector_for_entry(entry),
        "Inspect raw bytes with decoded structure highlights and optionally export fixed-size in-place byte patches as "
        "a DMM mod. Experimental; raw patches are tied to the current game build."))
    return menu


def add_items(menu: QMenu, items: list[FileMenuItem]) -> dict[str, object]:
    """Add ``items`` to ``menu``; the actions of keyed items come back by key."""

    keyed: dict[str, object] = {}
    for item in items:
        if item.separated and menu.actions():
            menu.addSeparator()
        action = menu.addAction(item.text.replace("&", "&&"))
        if item.tooltip:
            action.setToolTip(item.tooltip)
        action.setEnabled(item.enabled)
        if item.run is not None:
            action.triggered.connect(lambda _checked=False, run=item.run: run())
        if item.key:
            keyed[item.key] = action
    return keyed


def fill_context_menu(menu: QMenu, groups: FileMenu) -> dict[str, object]:
    """The right-click menu: the file's own tools first, then one submenu for each other group."""

    keyed = add_items(menu, groups.open)
    if groups.open:
        menu.addSeparator()
    add_items(menu, groups.view)
    menu.addSeparator()
    for key in ("export", "related", "advanced"):
        items = getattr(groups, key)
        if not items:
            continue
        submenu = menu.addMenu(GROUP_TITLES[key])
        submenu.setToolTipsVisible(True)
        add_items(submenu, items)
    return keyed


class FileGroupButton(QToolButton):
    """One group of the shown file's actions, above the preview. The menu fills when it opens."""

    def __init__(self, browser: object, key: str) -> None:
        super().__init__()
        self._browser = browser
        self._key = key
        self.setObjectName("ArchiveActionMenuButton")
        self.setText(GROUP_TITLES[key])
        self.setToolTip(GROUP_TOOLTIPS[key])
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self)
        menu.setObjectName("ArchiveActionMenu")
        menu.setToolTipsVisible(True)
        menu.aboutToShow.connect(self.refill)
        self.setMenu(menu)

    def refill(self) -> None:
        menu = self.menu()
        menu.clear()
        entry = self._browser._current_archive_entry()
        if not isinstance(entry, ArchiveEntry):
            menu.addAction("Select an archive file first.").setEnabled(False)
            return
        groups = file_menu_for(self._browser, entry)
        items = list(getattr(groups, self._key))
        keyed = add_items(menu, items)
        if self._key == "open":
            if items:
                menu.addSeparator()
            add_items(menu, groups.view)
        launch = keyed.get("open_mesh_editor")
        if launch is not None:
            launch.triggered.connect(lambda _checked=False: self._browser._queue_archive_mesh_editor_context_launch(entry))
        earlier = keyed.get("continue_work")
        if earlier is not None:
            earlier.triggered.connect(
                lambda _checked=False: QTimer.singleShot(0, lambda: self._browser.shell._open_mesh_editor_saved_work(entry.path)))


__all__ = ["FileGroupButton", "FileMenu", "FileMenuItem", "GROUP_TITLES", "add_items", "file_menu_for", "fill_context_menu"]
