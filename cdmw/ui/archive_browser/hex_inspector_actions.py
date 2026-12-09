"""Archive Browser actions for the Advanced Hex Inspector & In-Place Byte Patcher."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from cdmw.core.action_chart_binary import LAYOUT_CHART, ActionChart, ActionChartError, decode_action_chart
from cdmw.core.hex_inspector import BytePatch, HexSpan, decode_hex_spans
from cdmw.models import ArchiveEntry
from cdmw.services.archive_read_service import read_archive_entry_data
from cdmw.services.hex_patch_export_service import (
    HEX_PATCH_MAX_FILE_BYTES,
    HexPatchModResult,
    hex_patch_mod_destination,
    write_hex_patch_dmm_mod,
    write_patched_loose_file,
)
from cdmw.ui.archive_browser.hex_inspector_dialog import (
    SEND_TO_DMM,
    HexInspectorDialog,
    HexPatchExportDialog,
)


@dataclass(frozen=True, slots=True)
class _HexExportPlan:
    parent: Path
    sent: bool
    title: str
    author: str
    version: str
    description: str


@dataclass(frozen=True, slots=True)
class _PreparedHexFile:
    entry: ArchiveEntry
    data: bytes
    spans: tuple[HexSpan, ...]
    chart: Optional[ActionChart]


class ArchiveHexInspectorActionsMixin:
    """Open any archive entry in the read-only Hex Inspector / Advanced In-Place Patcher."""

    def _open_current_archive_hex_inspector(self) -> None:
        if getattr(self, "archive_preview_showing_loose", False):
            self.shell.set_status_message("Select an archive file first.", error=True)
            return
        entry = self._current_archive_entry()
        if entry is None:
            self.shell.set_status_message("Select an archive file first.", error=True)
            return
        self._open_hex_inspector_for_entry(entry)

    def _open_hex_inspector_for_entry(self, entry: ArchiveEntry, *, initial_offset: int = 0) -> None:
        if int(getattr(entry, "orig_size", 0) or 0) > HEX_PATCH_MAX_FILE_BYTES:
            self.shell.set_status_message(
                f"{entry.basename} exceeds the {HEX_PATCH_MAX_FILE_BYTES // (1024 * 1024)} MiB Hex Inspector limit.",
                error=True,
            )
            return
        status_message = f"Opening Hex Inspector for {entry.basename}..."
        self.shell.set_status_message(status_message)

        def _prepare(log: Callable[[str], None]) -> _PreparedHexFile:
            log(f"Reading {entry.path}")
            data = read_archive_entry_data(entry)[0]
            if len(data) > HEX_PATCH_MAX_FILE_BYTES:
                raise ValueError(
                    f"{entry.basename} is {len(data):,} bytes, above the {HEX_PATCH_MAX_FILE_BYTES:,}-byte limit."
                )
            log("Decoding known binary sections")
            spans = decode_hex_spans(data, entry.path)
            chart: Optional[ActionChart] = None
            if PurePosixPath(entry.path.replace("\\", "/").lower()).suffix == ".paac":
                try:
                    decoded = decode_action_chart(data, virtual_path=entry.path)
                    if decoded.layout == LAYOUT_CHART:
                        chart = decoded
                except (ActionChartError, ValueError):
                    chart = None
            return _PreparedHexFile(entry, data, spans, chart)

        def _complete(result: object) -> None:
            if not isinstance(result, _PreparedHexFile):
                self.shell.set_status_message(f"Could not open Hex Inspector: {result!r}", error=True)
                return
            self._show_hex_inspector(result, initial_offset=initial_offset)

        self.shell._run_utility_task_when_idle(
            status_message=status_message,
            task=_prepare,
            on_complete=_complete,
            show_archive_progress=False,
        )

    def _show_hex_inspector(self, prepared: _PreparedHexFile, *, initial_offset: int = 0) -> None:
        entry = prepared.entry
        dialog = HexInspectorDialog(
            prepared.data,
            virtual_path=entry.path,
            spans=prepared.spans,
            chart=prepared.chart,
            export_details=lambda edited, patches: self._ask_hex_patch_export(entry, patches),
            export_writer=self._hex_patch_export_writer(entry, prepared.data),
            export_done=self._hex_patch_mod_written,
            loose_destination=lambda: self._choose_hex_loose_destination(entry),
            save_loose=lambda edited, dest: write_patched_loose_file(edited, dest),
            initial_offset=initial_offset,
            title=f"Hex Inspector - {entry.basename}",
            parent=self,
        )
        dialogs = getattr(self, "_hex_inspector_dialogs", None)
        if dialogs is None:
            dialogs = []
            self._hex_inspector_dialogs = dialogs
        dialogs.append(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dialog.finished.connect(lambda _result, dlg=dialog: self._hex_inspector_finished(dlg))
        dialog.setModal(False)
        dialog.show()

    def _hex_inspector_finished(self, dialog: HexInspectorDialog) -> None:
        dialogs = getattr(self, "_hex_inspector_dialogs", [])
        if dialog in dialogs:
            dialogs.remove(dialog)

    def _choose_hex_patch_mod_parent(self, choice: str, owner=None) -> Optional[Path]:
        owner = owner if owner is not None else self
        if choice == SEND_TO_DMM:
            from cdmw.ui.new_item.dmm_send_ui import choose_dmm_mods_folder

            return choose_dmm_mods_folder(owner)
        from cdmw.services.workspace_layout import workspace_paths

        default = workspace_paths(self.shell.settings_file_path.parent)["mod_ready_export_root"]
        selected = QFileDialog.getExistingDirectory(owner, "Choose Where to Save the Mod Folder", str(default))
        return Path(selected) if selected else None

    def _ask_hex_patch_export(
        self, entry: ArchiveEntry, patches: tuple[BytePatch, ...]
    ) -> Optional[_HexExportPlan]:
        stem = Path(PurePosixPath(entry.path.replace("\\", "/")).name).stem or "hex_patch"
        changed_bytes = sum(len(patch.new_bytes) for patch in patches)
        owner = QApplication.activeModalWidget() or QApplication.activeWindow() or self
        details = HexPatchExportDialog(
            title=f"{stem} hex patch",
            description=f"In-place byte patch for {entry.path} ({len(patches)} patch(es), {changed_bytes} byte(s) changed).",
            author="",
            version="1.0",
            parent=owner,
        )
        if not details.exec() or not details.choice:
            return None
        parent = self._choose_hex_patch_mod_parent(details.choice, owner)
        if parent is None:
            return None
        try:
            hex_patch_mod_destination(parent, details.mod_title)
        except ValueError as exc:
            QMessageBox.warning(owner, "Export Hex Patch Mod", str(exc))
            return None
        return _HexExportPlan(
            parent=parent,
            sent=details.choice == SEND_TO_DMM,
            title=details.mod_title,
            author=details.mod_author,
            version=details.mod_version,
            description=details.mod_description,
        )

    def _hex_patch_export_writer(
        self, entry: ArchiveEntry, original: bytes
    ) -> Callable[[bytes, object, Callable[[str], None]], HexPatchModResult]:
        def _write(edited: bytes, plan: object, log: Callable[[str], None]) -> HexPatchModResult:
            if not isinstance(plan, _HexExportPlan):
                raise ValueError("The export has no destination.")
            return write_hex_patch_dmm_mod(
                entry,
                original,
                edited,
                parent=plan.parent,
                title=plan.title,
                description=plan.description,
                author=plan.author,
                version=plan.version,
                on_log=log,
            )

        return _write

    def _hex_patch_mod_written(self, plan: object, result: object) -> None:
        if not isinstance(result, HexPatchModResult) or not isinstance(plan, _HexExportPlan):
            self.shell.set_status_message("Hex patch export finished with an unexpected result.", error=True)
            return
        if plan.sent:
            message = (
                f"Sent the hex patch mod to DMM:\n{result.folder}\n\n"
                "In DMM, enable it and click Mount. Raw byte patches are experimental and tied to this game build."
            )
        else:
            message = (
                f"Wrote the hex patch DMM mod into:\n{result.folder}\n\n"
                "Add it in DMM and enable it there. Raw byte patches are experimental and tied to this game build."
            )
        if result.replaced:
            message += "\n\nIt replaced the copy CDMW wrote earlier."
        message += f"\n\nPatched file:\n  {result.path} ({result.changed_bytes} byte(s) changed)"
        self.shell.set_status_message(f"Wrote hex patch mod: {result.folder}")
        QMessageBox.information(self, "Export Hex Patch Mod", message)

    def _choose_hex_loose_destination(self, entry: ArchiveEntry) -> Optional[Path]:
        from cdmw.services.workspace_layout import workspace_paths

        owner = QApplication.activeModalWidget() or QApplication.activeWindow() or self
        default_dir = workspace_paths(self.shell.settings_file_path.parent)["mod_ready_export_root"]
        suggested = str(Path(default_dir) / entry.basename)
        selected, _ = QFileDialog.getSaveFileName(owner, "Save Patched File", suggested)
        return Path(selected) if selected else None


__all__ = ["ArchiveHexInspectorActionsMixin"]
