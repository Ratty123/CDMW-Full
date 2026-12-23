"""Host-owned file selection and archive context for replacement commands."""

from PySide6.QtWidgets import QFileDialog, QWidget

from cdmw.services.mesh_asset_context import is_item_set
from cdmw.ui.archive_browser.workflow_dependencies import archive_workflow_dependency_context
from cdmw.ui.shell.tab_registry import DetachedToolWindow

# The mesh file the next Import Replacement takes instead of asking with the file
# chooser; used once. Only CDMW's automated test runs set it (cdmw.automation).
source_path_override = None


def _dialog_parent(tab):
    """The widget a file chooser opens over.

    ``tab`` is usually the Live Edit component, a QObject and not a widget, so
    Qt refuses it as a dialog parent. Its host's window is used instead.
    """

    if tab is None or isinstance(tab, QWidget):
        return tab
    window = getattr(tab, "window", None)
    parent = window() if callable(window) else None
    return parent if isinstance(parent, QWidget) else None


def prepare_replacement_event(tab, session, event):
    global source_path_override
    args = dict(event.get("arguments") or {})
    command = str(event.get("command") or "")
    is_choose_command = command in {"replacement_choose", "hair_import_custom"}
    chosen_override = None
    if command == "replacement_choose" and "_bridge_seq" in args:
        bridge = session.blender_bridge
        if bridge is None or bridge.handoff_seq != args["_bridge_seq"] or not bridge.handoff_path:
            raise ValueError("This replacement review is out of date. Review Blender's return again.")
        chosen_override = bridge.handoff_path
    elif is_choose_command:
        chosen_override, source_path_override = source_path_override, None
    state = session.shadow_service._session(session.shadow_session_id).replacement_state
    owner = tab.window()
    if isinstance(owner, DetachedToolWindow):
        owner = owner.owner
    if command == "replacement_clear_existing_material":
        return {**event, "arguments": args}
    if command == "replacement_pick_existing_material":
        archive_source = _resident_archive_source(owner)
        from cdmw.ui.mesh_editor.host_archive_choice import take_existing_material_choice

        hosted = take_existing_material_choice(tab)
        if hosted is not None:
            args.update(hosted)
            return {**event, "arguments": args}
        pending = getattr(session, "pending_replacement", None)
        initial_ref = None
        part_name = ""
        if pending is not None:
            raw_idx = args.get("source_index")
            parts = getattr(getattr(getattr(pending, "source", None), "mesh", None), "submeshes", ()) or ()
            if raw_idx is None and len(parts) == 1:
                raw_idx = 0
            if raw_idx is not None and 0 <= int(raw_idx) < len(parts):
                part_name = str(getattr(parts[int(raw_idx)], "name", "") or "")
            if raw_idx is not None and int(raw_idx) in getattr(pending, "selected_existing_materials", {}):
                initial_ref = pending.selected_existing_materials[int(raw_idx)]
            elif raw_idx is not None and int(raw_idx) in getattr(pending, "detected_existing_materials", {}):
                initial_ref = pending.detected_existing_materials[int(raw_idx)]
            else:
                detected = getattr(pending, "detected_existing_materials", {}) or {}
                selected = getattr(pending, "selected_existing_materials", {}) or {}
                initial_ref = next(iter(selected.values()), None) or next(iter(detected.values()), None)
        target_entry = tab._current_target_entry()
        target_mesh_path = str(getattr(target_entry, "path", "") or (state.target_path if state is not None else "") or "")
        from cdmw.ui.mesh_editor.existing_material_picker_dialog import choose_existing_game_material

        picked = choose_existing_game_material(
            _dialog_parent(tab),
            archive_source,
            target_mesh_path=target_mesh_path,
            initial_ref=initial_ref,
            part_name=part_name,
        )
        if picked is None:
            args["cancelled"] = True
        else:
            ref, xml_text = picked
            args["_existing_material"] = ref
            args["_existing_xml_text"] = xml_text
        return {**event, "arguments": args}
    if command == "replacement_apply":
        args["_archive_source"] = _resident_archive_source(owner)
        if getattr(getattr(session, "blender_bridge", None), "handoff_textures", None):
            from .blender_bridge_flow import _texture_context
            args["_texture_context"] = _texture_context(tab)
        return {**event, "arguments": args}
    if command in {"replacement_islands", "replacement_physics_profile", "replacement_translucency", "replacement_emission", "replacement_shader_controls", "replacement_material_colours", "replacement_guides", "replacement_cloth", "replacement_weapon_collisions", "replacement_collision_volumes", "replacement_jiggle"} and state is not None:
        # Drafts retain the original target and exact profile dependencies. They
        # remain editable with no mounted archive or live Archive Browser.
        if tab.standalone_rust_authoring_session is not session or tab.standalone_rust_closing:
            raise ValueError("The mesh session closed during replacement selection.")
        return {**event, "arguments": args}
    if command in {"replacement_cloth", "replacement_jiggle"} and is_item_set(
            session.shadow_service._session(session.shadow_session_id).archive_refit_context):
        return {**event, "arguments": args}  # A set's files are in the session already.
    target = tab._current_target_entry()
    if target is None:
        raise ValueError("Open an archive mesh before importing a replacement.")
    if command in {"replacement_material_colours", "replacement_emission"}:
        # A set's other files are found through the loaded archives' index.
        args["_archive_index_source"] = _resident_archive_source(owner)
    if state is None:
        args["_archive_entry"] = target
        # The set this session was opened with. Browse Archives keeps only its last
        # few previews, so asking it again after browsing on could return nothing,
        # or another file's set that lists this model without its textures.
        args["_archive_dependencies"] = (getattr(tab, "archive_session_dependencies", None)
                                         or archive_workflow_dependency_context(owner, target))
    if is_choose_command:
        title = "Import Custom Hair Mesh" if event.get("command") == "hair_import_custom" else "Import Replacement"
        path = chosen_override
        if path is None and event.get("command") == "hair_import_custom" and args.get("source_path"):
            # The file an AI connection gave with the command, in place of the chooser.
            path = _given_hair_mesh(args.pop("source_path"))
        if path is None:
            path, _ = QFileDialog.getOpenFileName(_dialog_parent(tab), title, "",
                                                  "Mesh models (*.obj *.dae *.gltf *.glb *.fbx)")
        blender = _blender_for(tab, path) if path.lower().endswith(".fbx") else ""
        if not path or blender is None:
            args["cancelled"] = True
        else:
            args["source_path"] = path
            if blender:
                args["_blender"] = blender
    if tab.standalone_rust_authoring_session is not session or tab.standalone_rust_closing:
        raise ValueError("The mesh session closed during replacement selection.")
    if tab._current_target_entry().identity != target.identity:
        raise ValueError("The archive target changed during replacement selection.")
    return {**event, "arguments": args}


#: The files Import custom hair mesh takes without asking further (FBX asks for Blender).
_GIVEN_HAIR_MESH_SUFFIXES = (".obj", ".dae", ".gltf", ".glb")


def _given_hair_mesh(value):
    from pathlib import Path
    path = Path(str(value))
    if path.suffix.lower() == ".fbx":
        raise ValueError("An FBX asks for Blender with a second chooser; give an OBJ, DAE, glTF or GLB file.")
    if path.suffix.lower() not in _GIVEN_HAIR_MESH_SUFFIXES or not path.is_absolute() or not path.is_file():
        raise ValueError("Give the full path of an existing OBJ, DAE, glTF or GLB file.")
    return str(path)


def _resident_archive_source(owner):
    """The loaded archives' index, captured on the UI thread for a worker to open; None if not loaded."""
    from pathlib import Path
    from cdmw.core.archive_resident_index import ResidentArchiveSource

    archive = getattr(owner, "archive", None)
    catalogue = getattr(archive, "archive_catalogue_service", None)
    root_edit = getattr(archive, "archive_package_root_edit", None)
    root = str(root_edit.text() or "").strip() if root_edit is not None else ""
    if catalogue is None or not root:
        return None
    return ResidentArchiveSource.capture(catalogue, Path(root))


def _blender_for(tab, fbx_path):
    """The Blender that converts ``fbx_path``, asking once if none was chosen; None if declined.

    The choice is shared with Create New Item's Model step.
    """
    from cdmw.ui.new_item.blender_setting import (
        blender_for_fbx,
        remember_blender,
        suggested_blender,
    )

    chosen = blender_for_fbx()
    if chosen:
        return chosen
    suggestion = suggested_blender()
    path, _ = QFileDialog.getOpenFileName(
        _dialog_parent(tab), "Choose the Blender that reads FBX", str(suggestion) if suggestion is not None else "",
        "Blender (blender.exe blender);;All files (*)")
    if not path:
        return None
    stored = remember_blender(path)
    if not stored:
        raise ValueError(f"{path} is not a Blender CDMW can run. Choose blender.exe, or export the model as GLB.")
    return stored
