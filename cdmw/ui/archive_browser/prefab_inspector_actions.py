"""Archive Browser action that opens the Prefab Inspector."""

from __future__ import annotations

import inspect
import threading
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from cdmw.constants import PACKAGE_EXTENSION, PACKAGE_EXTENSIONS
from cdmw.core.archive_resident_index import (
    archive_files_with_extensions,
    archive_paths_with_extensions,
    open_archive_files,
)
from cdmw.domain.archives.mesh_contracts import ArchiveLooseExportResult
from cdmw.domain.archives.prefab_companions import companion_extensions
from cdmw.models import ArchiveEntry
from cdmw.services.archive_mutation_service import ArchivePatchRequest
from cdmw.services.archive_read_service import read_archive_entry_data
from cdmw.services.archive_workflow_service import export_archive_payloads_to_mod_ready_loose
from cdmw.services.dmm_runtime_mount import DMM_NOTE_PREFIX, current_overlay
from cdmw.services.independent_prefab_authoring import prepare_prefab_package, write_prefab_package
from cdmw.services.prefab_structure_service import (
    asset_extension_for,
    collect_asset_paths,
    decode_prefab_binary,
    prefab_references,
    walk_is_determined,
)
from cdmw.ui.archive_browser.prefab_inspector_dialog import PrefabInspectorDialog
from cdmw.ui.archive_browser.remote_entry_lookup import archive_files_source


def resolve_dmm_prefab_entry(entry: ArchiveEntry, package_root: str) -> ArchiveEntry:
    """Attach DMM's mounted prefab bytes when the overlay is enabled and ``entry`` is unprepared."""

    if getattr(entry, "prepared_path", None) is not None or not str(package_root or "").strip():
        return entry
    overlay = current_overlay()
    if not overlay.enabled:
        return entry
    try:
        prepared = overlay.prepare(package_root, entry.path)
    except OSError:
        return entry
    if prepared is None:
        return entry
    note_part = f"{DMM_NOTE_PREFIX} {prepared.mod}"
    existing_note = str(getattr(entry, "prepared_note", "") or "").strip()
    existing_parts = [part.strip() for part in existing_note.split(",") if part.strip()]
    if any(part.startswith(DMM_NOTE_PREFIX) for part in existing_parts):
        note = existing_note
    elif existing_note:
        note = f"{existing_note},{note_part}"
    else:
        note = note_part
    return replace(
        entry,
        prepared_path=prepared.path,
        prepared_size=prepared.size,
        prepared_sha256=prepared.sha256,
        prepared_note=note,
    )


class ArchivePrefabInspectorActionsMixin:
    """Open a decoded view of a prefab and write retargeted copies out."""

    def _open_current_archive_prefab_inspector(self) -> None:
        entry = self._current_archive_prefab_entry()
        if entry is None:
            self.shell.set_status_message("Select a .prefab archive entry before opening the inspector.", error=True)
            return
        status_message = f"Preparing Prefab Inspector for {entry.basename}..."
        # Said at once: the task may first wait for another one, and the index
        # below takes seconds. A click that changes nothing reads as broken.
        self.shell.set_status_message(status_message)
        # Read on the UI thread; the worker must not touch widgets.
        package_root_edit = getattr(self, "archive_package_root_edit", None)
        package_root = str((package_root_edit.text() if package_root_edit is not None else "") or "").strip()
        archive_source = archive_files_source(self, package_root)

        def _prepare(
            log: Callable[[str], None],
        ) -> tuple[ArchiveEntry, bytes, dict[str, tuple[str, ...]], object | None, bool]:
            """Read and decode the prefab and index the archives for the asset kinds it references.

            Built here rather than inside the dialog because decoding large prefabs
            and scanning the catalogue take seconds, and the UI thread must stay
            responsive.
            """
            resolved_entry = resolve_dmm_prefab_entry(entry, package_root)
            log(f"Reading prefab payload: {resolved_entry.path}")
            try:
                data, _decompressed, _note = read_archive_entry_data(resolved_entry)
            except Exception as exc:  # noqa: BLE001 - surfaced through the worker error path
                raise RuntimeError(f"Could not read {resolved_entry.path}: {exc}") from exc
            try:
                document = decode_prefab_binary(data)
                determined = walk_is_determined(data, document=document)
            except Exception:  # noqa: BLE001 - inspector still opens and shows the decode banner
                return resolved_entry, data, {}, None, True
            if not package_root:
                return resolved_entry, data, {}, document, determined
            wanted = {
                asset_extension_for(item.text)
                for item in document.all_strings()
                if asset_extension_for(item.text)
            }
            if not wanted:
                return resolved_entry, data, {}, document, determined
            # Companion kinds are never referenced by the prefab, so they have
            # to be added explicitly or their existence can never be checked.
            wanted |= companion_extensions()
            log(f"Indexing archive paths for: {', '.join(sorted(wanted))}")
            # Without loaded archives the paths come from reading the game folder's own lists.
            scan = None if archive_source is None else (
                lambda _root: archive_paths_with_extensions(open_archive_files(archive_source), wanted)
            )
            return resolved_entry, data, collect_asset_paths(package_root, wanted, scan=scan), document, determined

        def _open(result: object) -> None:
            if not isinstance(result, tuple) or len(result) != 5:
                self.shell.set_status_message(f"Could not read {entry.path}: {result!r}", error=True)
                return
            resolved_entry, data, known, document, determined = result
            known_dict = known if isinstance(known, dict) else {}
            try:
                params = inspect.signature(self._show_prefab_inspector).parameters
                accepts_predecoded = "document" in params or any(
                    p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
            except (TypeError, ValueError):
                accepts_predecoded = False
            if accepts_predecoded:
                self._show_prefab_inspector(
                    resolved_entry,
                    data,
                    known_dict,
                    document=document,
                    determined=bool(determined),
                )
            else:
                self._show_prefab_inspector(resolved_entry, data, known_dict)

        self.shell._run_utility_task_when_idle(
            status_message=status_message,
            task=_prepare,
            on_complete=_open,
            show_archive_progress=True,
        )

    def _prefab_users_finder(self, entry: ArchiveEntry):
        """A lookup of the other prefabs that reference a file, or None when no archives are loaded.

        Lives here rather than in the dialog because archive access belongs to the browser;
        the Inspector's own window and the one inside Speed & Prefabs share it.
        """

        source = archive_files_source(self)
        entries = getattr(self, "archive_entries", ()) or ()
        if source is None and not entries:
            return None
        source_path = entry.path

        def _find_users(path: str, *, stop_event=None) -> tuple[str, ...]:
            """Which other prefabs reference ``path``.

            A plain substring test rejects almost every entry before anything is
            decoded, which is what makes this affordable.
            """
            found: list[str] = []
            files = open_archive_files(source, entries, stop_event=stop_event)
            for candidate in archive_files_with_extensions(files, (".prefab",), stop_event=stop_event):
                if stop_event is not None and stop_event.is_set():
                    break
                if candidate.path == source_path:
                    continue
                try:
                    payload, _decompressed, _note = read_archive_entry_data(candidate)
                except Exception:  # noqa: BLE001 - one unreadable entry is not fatal
                    continue
                if stop_event is not None and stop_event.is_set():
                    break
                if prefab_references(payload, path):
                    found.append(candidate.path)
            return tuple(found)

        return _find_users

    def _show_prefab_inspector(
        self,
        entry: ArchiveEntry,
        data: bytes,
        known_paths: dict[str, tuple[str, ...]],
        *,
        speed_filter: bool = False,
        document: object | None = None,
        determined: bool | None = None,
    ) -> None:
        # Build the dialog from pre-decoded worker output so opening large prefabs never stalls Qt.
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            dialog = PrefabInspectorDialog(
                data,
                title=f"Prefab Inspector - {entry.basename}",
                parent=self,
                known_paths=known_paths,
                find_users=self._prefab_users_finder(entry),
                speed_filter=speed_filter,
                document=document,
                determined=determined,
            )
        finally:
            QApplication.restoreOverrideCursor()
        dialog.exec()
        payload = dialog.result_payload
        if payload is None or payload.data == data:
            return
        self._offer_prefab_export(entry, data, payload.data, payload.summary)

    def _offer_prefab_export(self, entry: ArchiveEntry, original: bytes, patched: bytes, summary: str) -> bool:
        """Ask how an edited prefab leaves CDMW; shared by the Inspector and Prefab Edit JSON import.

        False when the user cancelled at this question, so nothing was started.
        """
        # Say the unproven part before they install it, not after it fails.
        # Prefab editing has never been confirmed to load in game, and a modder
        # deserves to know which of their mods is the experimental one.
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Export Edited Prefab")
        box.setText(f"{summary}\n\nHow do you want to save the edited prefab?")
        box.setInformativeText(
            "An item package (.cdmw) is added on the Mods page. It replaces only the game's own copy "
            "of this prefab and refuses to load after a game update changes that copy. Adding the edit to "
            "an existing item package lets the prefab use a mesh that package's item adds.\n\n"
            "A loose folder holds game-relative files for another mod manager.\n\n"
            "Prefab editing is new and has not yet been confirmed to load in game. "
            "Your game files are untouched either way, so if anything misbehaves, "
            "disable the mod in your manager and delete that package - that is the whole of the fix."
        )
        package_button = box.addButton("Item Package (.cdmw)...", QMessageBox.ButtonRole.AcceptRole)
        add_button = box.addButton("Add to Item Package...", QMessageBox.ButtonRole.ActionRole)
        loose_button = box.addButton("Loose Folder...", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(package_button)
        box.exec()
        if box.clickedButton() is package_button:
            self._export_inspected_prefab_package(entry, original, patched)
        elif box.clickedButton() is add_button:
            self._export_inspected_prefab_package(entry, original, patched, add=True)
        elif box.clickedButton() is loose_button:
            self._export_inspected_prefab(entry, patched, summary)
        else:
            return False
        return True

    def _export_inspected_prefab_package(
        self, entry: ArchiveEntry, original: bytes, patched: bytes, *, add: bool = False
    ) -> None:
        package_root = str(self.archive_package_root_edit.text() or "").strip()
        if not package_root:
            self.shell.set_status_message("Set the game package root before saving an item package.", error=True)
            return
        stem = Path(PurePosixPath(entry.path.replace("\\", "/")).name).stem or "prefab"
        default = self.shell.settings_file_path.parent / "prefab_packages" / f"{stem}{PACKAGE_EXTENSION}"
        if add:
            # The package keeps its identity and gets a new release, so the
            # Mods page treats it as an update of the item already there.
            selected, _selected_filter = QFileDialog.getOpenFileName(
                self, "Add to Item Package", str(default.parent), "Independent items (*.cdmw *.cditem)"
            )
        else:
            selected, _selected_filter = QFileDialog.getSaveFileName(
                self, "Save Prefab Package", str(default), "Independent items (*.cdmw)"
            )
        if not selected:
            return
        destination = Path(selected)
        if not add and destination.suffix.lower() not in PACKAGE_EXTENSIONS:
            destination = destination.with_name(f"{destination.name}{PACKAGE_EXTENSION}")

        def _task(log: Callable[[str], None], stop_event: threading.Event) -> tuple[Path, tuple[str, ...]]:
            # Reading the game catalogue takes seconds; the package pins the
            # shipped copy and refuses an edit made on another mod's version.
            log(f"Checking {entry.path} against the game's own copy...")
            review = prepare_prefab_package(
                package_root,
                entry.path,
                patched,
                edited_from=original,
                title=destination.stem,
                add_to=destination if add else None,
                stop_event=stop_event,
                on_log=log,
            )
            write_prefab_package(review, destination, stop_event=stop_event, on_log=log)
            return destination, review.lines

        def _handle_complete(result: object) -> None:
            if not isinstance(result, tuple) or len(result) != 2:
                self.shell.set_status_message("Prefab export finished with an unexpected result payload.", error=True)
                return
            written, lines = result
            QMessageBox.information(
                self,
                "Prefab Package Complete",
                f"Wrote prefab item package:\n{written}\n\n" + "\n".join(lines),
            )
            self.shell.set_status_message(f"Wrote prefab item package: {written}")

        self.shell._run_utility_task_when_idle(
            status_message=f"Building prefab item package for {entry.basename}...",
            task=_task,
            on_complete=_handle_complete,
            show_archive_progress=True,
            task_accepts_cancel=True,
        )

    def _export_inspected_prefab(self, entry: ArchiveEntry, patched: bytes, summary: str) -> None:
        export_target = self._collect_archive_mod_ready_export_target(
            browse_title="Choose Prefab Export Root",
            prompt_for_metadata=True,
            dialog_title="Build Prefab Package",
            allow_dmm_texture_structure=False,
            initial_package_title=f"{PurePosixPath(entry.path).stem} prefab",
            initial_package_description=f"CDMW prefab path edit for {entry.path}",
        )
        if export_target is None:
            return
        export_root, package_info, create_no_encrypt_file, _include_related, export_options = export_target

        def _task(log: Callable[[str], None]) -> ArchiveLooseExportResult:
            # Only the prefab goes in. A retargeted mesh's material and physics
            # are resolved by the engine from the mesh path, so the new mesh's
            # own companions apply and they already ship with the game --
            # bundling copies of them would add mod conflicts and change
            # nothing. A companion that does not exist is a blocking warning at
            # the review step instead.
            log(f"Source prefab: {entry.path}")
            log(summary)
            return export_archive_payloads_to_mod_ready_loose(
                [ArchivePatchRequest(entry, patched)],
                parent_root=export_root,
                package_info=package_info,
                export_options=export_options,
                create_no_encrypt_file=create_no_encrypt_file,
                on_log=log,
            )

        def _handle_complete(result: object) -> None:
            if not isinstance(result, ArchiveLooseExportResult):
                self.shell.set_status_message("Prefab export finished with an unexpected result payload.", error=True)
                return
            QMessageBox.information(
                self,
                "Prefab Package Complete",
                f"Wrote prefab loose package into:\n{result.package_root}",
            )
            self.shell.set_status_message(f"Wrote prefab loose package: {result.package_root}")

        self.shell._run_utility_task_when_idle(
            status_message=f"Building prefab package for {entry.basename}...",
            task=_task,
            on_complete=_handle_complete,
            show_archive_progress=True,
        )


__all__ = ["ArchivePrefabInspectorActionsMixin", "resolve_dmm_prefab_entry"]
