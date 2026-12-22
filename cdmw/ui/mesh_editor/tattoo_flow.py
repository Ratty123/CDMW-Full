"""The Tattoos tool's side in CDMW: open a body or face for it, keep its tattoos, build its mod.

The placing itself happens in the Mesh Editor helper. CDMW opens the character's body or
face, gives the helper the tattoos kept from last time, and turns the sheet the helper
hands over into a mod that replaces one of the game's own tattoos.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from PySide6.QtWidgets import QMenu, QMessageBox, QPushButton

from cdmw.ui.shell.tab_registry import DetachedToolWindow

BODY, FACE = "body", "face"
LAST_TARGET_SETTING = "mesh_editor/last_tattoo_target"


@dataclass(frozen=True, slots=True)
class TattooModel:
    character: str
    part: str
    path: str

    @property
    def label(self) -> str:
        return f"{self.character}'s {self.part}"


#: The bodies and faces the three playable characters wear.
TATTOO_MODELS = (
    TattooModel("Kliff", BODY, "character/model/1_pc/1_phm/nude/phm_00_nude_00_0001.pac"),
    TattooModel("Kliff", FACE, "character/model/1_pc/1_phm/head/head/phm_00_head_00_0001_macduff.pac"),
    TattooModel("Damiane", BODY, "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001_damian.pac"),
    TattooModel("Damiane", FACE, "character/model/1_pc/2_phw/head/head/phw_00_head_00_0001.pac"),
    TattooModel("Oongka", BODY, "character/model/1_pc/5_pom/nude/pom_00_nude_00_0001.pac"),
    TattooModel("Oongka", FACE, "character/model/1_pc/5_pom/head/head/cd_pom_00_head_0001_oongka.pac"),
)


def tattoo_model(character: str, part: str) -> TattooModel:
    for model in TATTOO_MODELS:
        if (model.character.casefold(), model.part) == (str(character).casefold(), part):
            return model
    raise ValueError("Tattoos open the body or face of Kliff, Damiane or Oongka.")


def _owner(tab):
    owner = tab.window()
    return owner.owner if isinstance(owner, DetachedToolWindow) else owner


def _status(tab, text: str, error: bool = False) -> None:
    signal = getattr(tab, "status_message_requested", None)
    if signal is not None and hasattr(signal, "emit"):
        signal.emit(text, error)


# ----- open a body or face ------------------------------------------------------------------
def build_tattoo_entry_button(tab, parent) -> QPushButton:
    button = QPushButton("Tattoos (Experimental)", parent)
    button.setObjectName("MeshEditorTattooMenu")
    button.setToolTip("Place your own tattoos on Kliff, Damiane or Oongka and build them as a mod")
    menu = QMenu(button)
    for model in TATTOO_MODELS:
        action = menu.addAction(model.label)
        action.triggered.connect(lambda _checked=False, chosen=model: open_tattoo_model(tab, chosen))
    button.setMenu(menu)
    return button


def _model_path(entry: object) -> str:
    return str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").casefold()


def _shown_model_path(tab) -> str:
    return _model_path(getattr(tab, "_current_target_entry", lambda: None)())


def _next_model_path(tab) -> str:
    """What the document edits next: a mesh waits there while the one before it closes."""

    waiting = getattr(tab, "archive_session_open_pending", None)
    return _model_path(waiting.get("entry")) if isinstance(waiting, Mapping) else _shown_model_path(tab)


def start_tattoo_tool(tab) -> bool:
    """Turn the Tattoos tool on in the shown document's editor and show its tab."""

    from cdmw.ui.mesh_editor.editor_controls import send_editor_control

    return bool(send_editor_control(tab, "tattoo", {"action": "start"}))


def open_tattoo_model(tab, model: TattooModel, finished=None) -> None:
    """Open ``model`` in the Mesh Editor with the Tattoos tool on.

    ``finished(error)`` is called once: with "" when the model is opening (or is open
    already), otherwise with the reason it is not.
    """

    from cdmw.ui.mesh_editor.entry_progress import entry_progress
    from cdmw.ui.mesh_editor.hair_flow import _launch_document
    from cdmw.ui.mesh_editor.tab_rust_editor import (
        hold_warmups_for_mesh_editor_open,
        release_warmups_for_mesh_editor_open,
    )
    from cdmw.ui.mesh_editor.tattoo_body_lookup import READING, TattooBodyLookup

    progress = entry_progress(tab)

    def done(error: str = "") -> None:
        if error:
            _status(tab, error, True)
        if finished is not None:
            finished(error)

    if _shown_model_path(tab) == model.path and start_tattoo_tool(tab):
        done()
        return
    owner = _owner(tab)
    shell = getattr(owner, "shell", None)
    archive = getattr(owner, "archive", None)
    service = getattr(archive, "archive_catalogue_service", None)
    if shell is None or service is None:
        error = "Load the game archives first, then choose Tattoos again."
        if progress is not None:
            progress.end(error)
        done(error)
        return
    previous = getattr(tab, "_tattoo_model_lookup", None)
    if previous is not None:
        previous.cancel()
        previous.deleteLater()
    _status(tab, f"Opening {model.label} for tattoos...")
    hold_warmups_for_mesh_editor_open(archive, tab)
    lookup = TattooBodyLookup(service, tab)
    tab._tattoo_model_lookup = lookup

    def step(stage: str, completed: int, total: int) -> None:
        if progress is None:
            return
        if stage == READING and total > 0:
            progress.show_step(f"Opening {model.label}: reading its files ({completed} of {total})...", completed, total)
        else:
            progress.show_step(f"Opening {model.label}: finding its files...")

    def found(entry, dependencies, error) -> None:
        if getattr(tab, "_tattoo_model_lookup", None) is lookup:
            tab._tattoo_model_lookup = None
        lookup.deleteLater()
        if error or entry is None:
            release_warmups_for_mesh_editor_open(archive)
            error = (f"CDMW could not open {model.label}. {error} Choose it again to retry, or open {model.path} "
                     "from Browse Archives; its Mesh Editor has the Tattoos tool too.")
            if progress is not None:
                progress.end(error)
            done(error)
            return
        shell._open_archive_mesh_editor_with_dependencies(entry, dependencies)
        document, tool = _launch_document(shell, tab)
        opens = _next_model_path(document) in ("", model.path)
        if progress is not None:
            if opens and document is tab and isinstance(tab.archive_session_open_pending, Mapping):
                progress.show_step(f"Opening {model.label}: closing the open mesh first...")
            elif not opens or document is not tab:
                progress.end()
        if not opens:
            release_warmups_for_mesh_editor_open(archive)
            done(f"{model.label} was not opened. The document you were editing is unchanged.")
            return
        document._pending_tattoo_start = model.path
        shell._activate_tool_widget(tool)
        if getattr(document, "standalone_rust_ready", False):
            start_pending_tattoos(document)
        if document._pending_tattoo_start is None:  # it was open already: nothing is loading
            release_warmups_for_mesh_editor_open(archive)
        done()

    lookup.done.connect(found)
    lookup.progress.connect(step)
    lookup.start(model.path)


def start_pending_tattoos(tab) -> None:
    """The editor is ready: turn the tool on when this body was opened for tattoos."""

    wanted = getattr(tab, "_pending_tattoo_start", None)
    if not wanted or _shown_model_path(tab) != wanted:
        return
    tab._pending_tattoo_start = None
    start_tattoo_tool(tab)


# ----- the tattoos kept for a body ------------------------------------------------------------
def _mesh_path(session: object) -> str:
    try:
        source = session.authoritative_service._session(session.authoritative_session_id)
    except (AttributeError, KeyError):
        return ""
    return str(getattr(source.base_mesh, "path", "") or "")


def attach_kept_tattoos(tab, session: object) -> None:
    """Give a new session the tattoos kept for its body, and keep its own when it closes."""

    from cdmw.services.mesh_tattoo_export import kept_project_path, restore_kept_project
    from cdmw.services.mesh_tattoo_layout import TATTOO_DIRNAME

    drafts = getattr(tab, "mesh_editor_draft_root", None)
    root = getattr(session, "root", None)
    if drafts is None or root is None or not (Path(root) / TATTOO_DIRNAME).is_dir():
        return
    kept = kept_project_path(Path(drafts).parent / "tattoos", _mesh_path(session))
    if kept is None:
        return
    session.kept_tattoo_project = kept
    try:
        restore_kept_project(Path(root), kept)
    except OSError as exc:
        _status(tab, f"The tattoos kept for this body could not be opened: {exc}", True)


# ----- build the mod --------------------------------------------------------------------------
def handle_tattoo_state(tab, payload: Mapping[str, object]) -> None:
    """How many tattoos the editor holds, and whether its project file is behind."""

    tab._tattoo_info = {"count": int(payload.get("count") or 0), "unsaved": bool(payload.get("unsaved"))}


class TattooExport:
    """One Build Tattoo Mod, from the editor's sheet to the written mod."""

    def __init__(self, tab, payload: Mapping[str, object]) -> None:
        from cdmw.services.mesh_tattoo_export import who_wears
        from cdmw.ui.mesh_editor.saved_work_sources import SavedWorkSourceResolver

        self.tab = tab
        self.owner = _owner(tab)
        self.kind = FACE if payload.get("kind") == FACE else BODY
        session = getattr(tab, "standalone_rust_authoring_session", None)
        self.wearer = who_wears(_mesh_path(session) or _shown_model_path(tab))
        self.resolver = SavedWorkSourceResolver(self.owner.archive, tab)
        self.folder: tempfile.TemporaryDirectory | None = None
        self.sheet, self.icon = self._take_pictures(session, payload)

    def _take_pictures(self, session, payload) -> tuple[Path, Path | None]:
        """Copies of the sheet and icon: the session folder may be gone before the mod is written."""

        from cdmw.services.mesh_tattoo_export import TattooExportError, sheet_file

        root = getattr(session, "root", None)
        if root is None:
            raise TattooExportError("The Mesh Editor session is no longer open.")
        sheet = sheet_file(Path(root), payload.get("file"))
        icon = sheet_file(Path(root), payload.get("icon")) if payload.get("icon") else None
        self.folder = tempfile.TemporaryDirectory(prefix="cdmw-tattoo-", ignore_cleanup_errors=True)
        folder = Path(self.folder.name)
        shutil.copyfile(sheet, folder / "sheet.png")
        if icon is not None:
            shutil.copyfile(icon, folder / "icon.png")
        return folder / "sheet.png", folder / "icon.png" if icon is not None else None

    def close(self, error: str = "") -> None:
        self.resolver.cancel()
        self.resolver.deleteLater()
        if self.folder is not None:
            self.folder.cleanup()
            self.folder = None
        if getattr(self.tab, "_tattoo_export", None) is self:
            self.tab._tattoo_export = None
        if error:
            _status(self.tab, error, True)
            QMessageBox.warning(self.owner, "Build Tattoo Mod", error)

    def start(self) -> None:
        from cdmw.services.mesh_tattoo_export import PALETTE_PATH

        _status(self.tab, "Reading the game's tattoo list...")
        self.resolver.resolve([PALETTE_PATH], self._palette_found)

    def _palette_found(self, found) -> None:
        from cdmw.services.archive_read_service import read_archive_entry_data
        from cdmw.services.mesh_tattoo_export import PALETTE_PATH, tattoo_targets

        entry = (found or {}).get(PALETTE_PATH)
        if entry is None:
            self.close("Load the game archives in Browse Archives first, then build the tattoo mod again."
                       if found is None else "The game's tattoo list is not in the loaded archives.")
            return
        kind, wearer = self.kind, self.wearer
        self.owner.shell._run_utility_task_when_idle(
            status_message="Reading the game's tattoo list...",
            task=lambda _log: tattoo_targets(read_archive_entry_data(entry)[0], kind, wearer),
            on_complete=self._targets_read, on_error=lambda message: self.close(str(message)))

    def _targets_read(self, targets) -> None:
        paths = [target.path for target in targets] + [target.icon_path for target in targets if target.icon_path]
        self.resolver.resolve(paths, lambda found: self._choose(targets, found or {}))

    def _choose(self, targets, entries) -> None:
        from cdmw.ui.mesh_editor.tattoo_target_dialog import TattooTargetDialog

        targets = tuple(target for target in targets if entries.get(target.path) is not None)
        if not targets:
            self.close("None of the game's tattoos are in the loaded archives.")
            return
        settings = getattr(self.tab, "settings", None)
        preferred = str(settings.value(LAST_TARGET_SETTING, "") or "") if settings is not None else ""
        dialog = TattooTargetDialog(self.owner, targets, preferred=preferred, has_icon=self.icon is not None)
        self.dialog = dialog
        self._load_icons(dialog, [entries[target.icon_path] for target in targets
                                  if entries.get(target.icon_path) is not None])

        def finished(result: int) -> None:
            target, wants_icon = dialog.selected_target(), dialog.wants_icon()
            self.icon_stop.set()
            dialog.deleteLater()
            if not result or target is None:
                self.close()
                _status(self.tab, "No tattoo mod was built.")
                return
            if settings is not None:
                settings.setValue(LAST_TARGET_SETTING, target.path)
            self._write(target, entries[target.path], entries.get(target.icon_path) if wants_icon else None)

        dialog.finished.connect(finished)
        dialog.open()

    def _load_icons(self, dialog, entries) -> None:
        import threading

        from cdmw.workers.hair_catalogue_icons import prepare_hair_icons

        self.icon_stop = stop = threading.Event()
        if not entries:
            return

        def load(_log):
            images = {}
            for start in range(0, len(entries), 24):
                images.update(prepare_hair_icons(tuple(entries[start:start + 24]), stop))
            return images

        def show(images) -> None:
            if not stop.is_set() and isinstance(images, dict):
                dialog.set_icons(images)

        self.owner.shell._run_utility_task_when_idle(
            status_message="Loading the barbershop's tattoo pictures...", task=load, on_complete=show,
            on_error=lambda _message: None)

    def _write(self, target, entry, icon_entry) -> None:
        from cdmw.services.mesh_tattoo_export import build_tattoo_mod

        chosen = self.owner.archive._collect_archive_mod_ready_export_target(
            browse_title="Select the folder for the tattoo mod", prompt_for_metadata=True,
            dialog_title="Tattoo Mod", allow_dmm_texture_structure=False,
            initial_package_title=f"Custom {target.label}",
            initial_package_description=f"Replaces the barbershop's {target.label} with a custom tattoo.",
            parent=self.owner)
        if chosen is None:
            self.close()
            _status(self.tab, "No tattoo mod was built.")
            return
        parent_root, package_info, no_encrypt, _related, options = chosen
        sheet = self.sheet
        icon = (icon_entry, self.icon) if icon_entry is not None and self.icon is not None else None

        def write(log):
            return build_tattoo_mod(entry, sheet, icon=icon, parent_root=parent_root, package_info=package_info,
                                    export_options=options, create_no_encrypt_file=no_encrypt, on_log=log)

        def complete(result) -> None:
            self.close()
            _status(self.tab, f"Built the tattoo mod: {result.package_root}")
            QMessageBox.information(
                self.owner, "Tattoo Mod Built",
                f"Wrote the tattoo mod:\n{result.package_root}\n\nIt replaces {target.label} "
                f"({PurePosixPath(target.path).name}). Turn the mod on in your mod manager, then pick that tattoo at "
                "the barber in game. Tattoo mods are not tested in game yet. The game's own files were not changed.")

        self.owner.shell._run_utility_task_when_idle(
            status_message=f"Building the tattoo mod for {target.label}...", task=write, on_complete=complete,
            on_error=lambda message: self.close(str(message)), show_archive_progress=True)


def handle_tattoo_export(tab, payload: Mapping[str, object]) -> None:
    """Build Tattoo Mod… was pressed in the editor: ask what it replaces and write it."""

    from cdmw.services.mesh_tattoo_export import TattooExportError

    if getattr(tab, "_tattoo_export", None) is not None:
        _status(tab, "A tattoo mod is already being built.", True)
        return
    try:
        export = TattooExport(tab, payload)
    except (TattooExportError, OSError) as exc:
        _status(tab, str(exc), True)
        return
    tab._tattoo_export = export
    export.start()


__all__ = ["TATTOO_MODELS", "TattooModel", "attach_kept_tattoos", "build_tattoo_entry_button", "handle_tattoo_export",
           "handle_tattoo_state", "open_tattoo_model", "start_pending_tattoos", "start_tattoo_tool", "tattoo_model"]
