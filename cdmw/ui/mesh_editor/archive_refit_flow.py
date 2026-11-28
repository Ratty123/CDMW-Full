"""GUI-thread archive selection for one managed Refit command."""

from PySide6.QtWidgets import QDialog

from cdmw.ui.mesh_editor.replace_from_archive_dialog import ReplaceFromArchivePickerDialog
from cdmw.ui.mesh_editor.replace_from_archive_flow import ReplaceFromArchiveFlowController
from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext, archive_workflow_dependency_context
from cdmw.ui.shell.tab_registry import DetachedToolWindow


def merged_body_dependencies(target_dependencies, staged):
    """The target's dependency context with the staged body (and its companions) in front."""
    from types import MappingProxyType

    added = (staged.entry, *staged.companions)
    base_by_path = dict(getattr(target_dependencies, "entries_by_normalized_path", {}) or {})
    base_by_name = dict(getattr(target_dependencies, "entries_by_basename", {}) or {})
    by_path = {key: tuple(values) for key, values in base_by_path.items()}
    by_name = {key: tuple(values) for key, values in base_by_name.items()}
    for entry in reversed(added):
        key = str(entry.path).replace("\\", "/").strip("/").casefold()
        by_path[key] = (entry, *by_path.get(key, ()))
        by_name[entry.basename.casefold()] = (entry, *by_name.get(entry.basename.casefold(), ()))
    base_entries = tuple(getattr(target_dependencies, "entries", ()) or ())
    return ArchiveWorkflowDependencyContext(
        selected_entry=staged.entry,
        entries=(*added, *base_entries),
        entries_by_normalized_path=MappingProxyType(by_path),
        entries_by_basename=MappingProxyType(by_name),
        remote=bool(getattr(target_dependencies, "remote", False)),
        material_contexts=tuple(getattr(target_dependencies, "material_contexts", ()) or ()),
        archive_index_path=str(getattr(target_dependencies, "archive_index_path", "") or ""),
        archive_package_root=str(getattr(target_dependencies, "archive_package_root", "") or ""),
    )


class ArchiveRefitPickerController(ReplaceFromArchiveFlowController):
    def target_dependencies(self, target_entry):
        owner = self._owner
        dependencies = getattr(getattr(owner, "mesh_editor_tab", None), "archive_session_dependencies", None)
        if not (isinstance(dependencies, ArchiveWorkflowDependencyContext)
                and dependencies.selected_entry.identity == target_entry.identity
                and dependencies.selected_entry.prepared_sha256 == target_entry.prepared_sha256
                and dependencies.selected_entry.prepared_path == target_entry.prepared_path):
            dependencies = archive_workflow_dependency_context(owner, target_entry)
        return dependencies

    def choose_body_source(self, target_entry, *, initial_source: str = "archive", allow_archive: bool = True):
        """An installed DMM body mod or a local PAC (read-only, staged); None for the game archives."""
        from cdmw.services.archive_read_service import read_archive_entry_data
        from cdmw.ui.mesh_editor.refit_body_source_dialog import choose_refit_body_source

        try:
            dependencies = self.target_dependencies(target_entry)
        except Exception:  # noqa: BLE001 - a DMM or local body can still be chosen
            dependencies = None
        dmm = _saved_dmm_folder(self._owner)
        choice = choose_refit_body_source(
            self._owner, dependencies=dependencies, read=lambda entry: read_archive_entry_data(entry)[0],
            dmm_folder=dmm, initial_source=initial_source, allow_archive=allow_archive,
            browse_now=initial_source == "local",
        )
        if choice.kind == "archive":
            return None
        return choice.staged.entry, merged_body_dependencies(dependencies, choice.staged)

    def _other_body_source(self, target_entry, source: str):
        chosen = self.choose_body_source(target_entry, initial_source=source, allow_archive=False)
        if chosen is None:
            raise ValueError("Body selection cancelled; loaded meshes are unchanged")
        return chosen

    def choose(self, target_entry, role):
        owner = self._owner
        service = getattr(getattr(owner, "archive", None), "archive_catalogue_service", None)
        session = getattr(service, "current_session", None)
        if session is None:
            if role == "body":
                # Without the archive catalogue a DMM or local body can still drive the fit.
                return self._other_body_source(target_entry, "dmm")
            raise ValueError("Load the game archive catalogue before choosing a Refit mesh")
        dependencies = self.target_dependencies(target_entry)
        picker = ReplaceFromArchivePickerDialog(
            service, session, target_entry=dependencies.selected_entry,
            target_dependencies=dependencies, refit_role=role, parent=owner,
        )
        self._active_picker = picker
        try:
            accepted = picker.exec() == QDialog.Accepted
            alternate = str(getattr(picker, "alternate_body_source", "") or "")
            if not accepted and role == "body" and alternate:
                # Load Body's dropdown: an installed DMM body mod or a local PAC.
                return self._other_body_source(target_entry, alternate)
            if not accepted:
                raise ValueError("Archive selection cancelled; loaded meshes are unchanged")
            if service.current_session is not session:
                raise ValueError("The archive catalogue changed while selecting a Refit mesh")
            return picker.selected_entry, picker.selected_dependencies
        finally:
            self._active_picker = None
            self._retain_picker_until_idle(picker)


def _saved_dmm_folder(owner) -> str:
    """The DMM folder the user saved, else "" (the scan then looks in the usual places)."""
    try:
        from PySide6.QtCore import QSettings

        from cdmw.services.dmm_send import DMM_FOLDER_SETTING, find_dmm

        path = getattr(getattr(owner, "shell", None), "settings_file_path", None)
        saved = str(QSettings(str(path), QSettings.Format.IniFormat).value(DMM_FOLDER_SETTING, "") or "") if path else ""
        install = find_dmm(saved)
        return str(install) if install is not None else ""
    except (OSError, ValueError, ImportError):
        return ""


def rig_skeleton(dependencies, rig: str, read):
    """The rig folder's own skeleton from the dependency set, or None."""
    from cdmw.modding.skeleton_parser import parse_pab

    by_path = dict(getattr(dependencies, "entries_by_normalized_path", {}) or {})
    names = sorted(key for key in by_path if key.startswith(rig + "/") and key.endswith(".pab")
                   and key.count("/") == rig.count("/") + 1 and not key.endswith("_bs.pab"))
    for key in names[:1]:
        skeleton = parse_pab(read(by_path[key][0]), key)
        if skeleton.bones:
            return skeleton
    return None


def choose_cross_body_port(owner, target, entry, dependencies):
    """Offer the Port Outfit workflow when the body belongs to another rig than the outfit."""
    from cdmw.services.archive_read_service import read_archive_entry_data
    from cdmw.services.mesh_refit_cross_body import cross_body_match, detect_cross_body
    from cdmw.ui.mesh_editor.port_outfit_dialog import choose_port_outfit

    pair = detect_cross_body(getattr(target, "path", ""), getattr(entry, "path", ""))
    if pair is None:
        return None
    source_rig, target_rig = pair

    def read(item):
        return read_archive_entry_data(item)[0]

    def analyse(stop_event):
        source = rig_skeleton(dependencies, source_rig, read)
        destination = rig_skeleton(dependencies, target_rig, read)
        if source is None or destination is None:
            raise ValueError("The skeletons are not in the loaded archive set; the Fit compares them when it runs.")
        return cross_body_match(source, destination)[1]

    return choose_port_outfit(owner, source_rig, target_rig, analyse=analyse)


def _opened_file_is_body(tab, target) -> bool:
    """Whether the opened file is the body the Fit follows: its Parts are the Refit driver."""
    from cdmw.services.mesh_refit_body_sources import is_body_pac_path

    if not is_body_pac_path(str(getattr(target, "path", ""))):
        return False
    try:
        controller = getattr(tab, "standalone_controller", None)
        state = controller.mesh_service.cached_morph_state(controller.active_session_id)
        return bool(getattr(state, "driver_submesh_indices", ()))
    except (AttributeError, KeyError, RuntimeError):
        return False


def prepare_archive_refit_event(tab, session, event):
    """Only host-selected archive objects enter the worker; never client paths."""
    controller = getattr(tab, "_archive_refit_picker", None)
    if controller is None:
        owner = tab.window()
        if isinstance(owner, DetachedToolWindow):
            owner = owner.owner
        controller = ArchiveRefitPickerController(owner)
        tab._archive_refit_picker = controller
    role = str(dict(event.get("arguments") or {}).get("role", ""))
    if role not in {"body", "armor"}:
        raise ValueError("Choose a body or armor archive mesh")
    target = tab._current_target_entry()
    from cdmw.ui.mesh_editor.host_archive_choice import REFIT_COMMAND, take

    # A file already chosen for this request (an AI connection names it): the picker's answer, unasked.
    offered = take(tab, REFIT_COMMAND)
    if offered is not None:
        chosen = offered.arguments_for(tab, role)
        entry, dependencies = chosen["_archive_entry"], chosen["_archive_dependencies"]
    else:
        entry, dependencies = controller.choose(target, role)
    cross_body = None
    if offered is None and (role == "body" or _opened_file_is_body(tab, target)):
        # The outfit is whichever side is not the body: the loaded file for Load body,
        # the incoming file for Load armour onto a body opened first.
        outfit, body = (target, entry) if role == "body" else (entry, target)
        cross_body = choose_cross_body_port(getattr(controller, "_owner", None), outfit, body, dependencies)
    if tab.standalone_rust_authoring_session is not session or tab.standalone_rust_closing:
        raise ValueError("The edit session closed while the archive picker was open")
    if tab._current_target_entry().identity != target.identity:
        raise ValueError("The loaded archive mesh changed during selection")
    return {**event, "arguments": {
        "role": role, "_archive_entry": entry, "_archive_dependencies": dependencies,
        "_primary_entry": target,
        **({"_cross_body": cross_body.to_dict()} if cross_body is not None else {}),
    }}
