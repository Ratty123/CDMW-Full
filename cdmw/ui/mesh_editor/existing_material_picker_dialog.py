"""Modal archive picker for Existing Game Materials (.pac_xml / .pami wrapper selection)."""

from __future__ import annotations

from typing import Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from cdmw.core.material_shader_controls import material_variant_fragments
from cdmw.core.pac_xml_material_transplant import PacXmlMaterialInfo, assess_slot_dye_compatibility, list_pac_xml_materials
from cdmw.domain.mesh.replacement import ExistingGameMaterialRef
from cdmw.services.mesh_existing_materials import (
    read_archive_sidecar_text,
    search_archive_material_sources,
)


#: The list stops here; a longer search narrows it.
_SOURCE_LIMIT = 150


class ExistingMaterialPickerDialog(QDialog):
    """Pick a game item on the left and one of its materials on the right."""

    def __init__(
        self,
        archive_source,
        *,
        target_mesh_path: str = "",
        initial_ref: ExistingGameMaterialRef | None = None,
        part_name: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.archive_source = archive_source
        self.target_mesh_path = str(target_mesh_path or "")
        self.initial_ref = initial_ref
        self._selected_ref: ExistingGameMaterialRef | None = None
        self._selected_xml: str = ""
        self._loaded_sidecar_path: str = ""
        self._loaded_mesh_path: str = ""
        self._loaded_display_name: str = ""
        self._loaded_xml_text: str = ""
        self._loaded_wrappers: tuple[PacXmlMaterialInfo, ...] = ()
        self._loaded_versions = 1

        self.setWindowTitle(self.tr("Select Existing Game Material"))
        self.resize(860, 520)

        root = QVBoxLayout(self)
        hint = QLabel(
            self.tr("Choose the game item whose material {part} should use.").format(part=part_name)
            if part_name
            else self.tr("Choose the game item whose material all imported parts should use.")
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.tr("Search by item name or file name, for example Vest or lb_belt"))
        root.addWidget(self.search_edit)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.source_list = QListWidget()
        self.wrapper_list = QListWidget()
        for title, rows in ((self.tr("Game item"), self.source_list), (self.tr("Material"), self.wrapper_list)):
            # Long names end in dots; the full path is in the tooltip.
            rows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            rows.setTextElideMode(Qt.TextElideMode.ElideRight)
            rows.setSpacing(2)
            pane = QWidget()
            column = QVBoxLayout(pane)
            column.setContentsMargins(0, 0, 0, 0)
            column.addWidget(QLabel(title))
            column.addWidget(rows, 1)
            splitter.addWidget(pane)
        self.count_label = QLabel("")
        self.source_list.parentWidget().layout().addWidget(self.count_label)
        splitter.setSizes([440, 420])
        root.addWidget(splitter, 1)

        self.compatibility_label = QLabel("")
        self.compatibility_label.setWordWrap(True)
        root.addWidget(self.compatibility_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText(self.tr("Use Selected Material"))
        self.ok_button.setEnabled(False)
        root.addWidget(self.buttons)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._populate_sources)

        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        self.source_list.currentItemChanged.connect(self._on_source_changed)
        self.wrapper_list.currentItemChanged.connect(self._on_wrapper_changed)
        self.wrapper_list.itemDoubleClicked.connect(lambda _item: self._accept_current())
        self.buttons.accepted.connect(self._accept_current)
        self.buttons.rejected.connect(self.reject)

        if initial_ref is not None and (initial_ref.source_mesh_path or initial_ref.sidecar_path):
            initial_query = (initial_ref.sidecar_path or initial_ref.source_mesh_path).rsplit("/", 1)[-1]
            self.search_edit.setText(initial_query.rsplit(".", 1)[0])
        self._populate_sources()

    def selected_result(self) -> tuple[ExistingGameMaterialRef, str] | None:
        if self._selected_ref is None:
            return None
        return self._selected_ref, self._selected_xml

    def _populate_sources(self) -> None:
        self.source_list.clear()
        self.wrapper_list.clear()
        self.count_label.setText("")
        self.compatibility_label.setText("")
        self.ok_button.setEnabled(False)
        try:
            rows = search_archive_material_sources(
                self.archive_source,
                self.search_edit.text(),
                limit=_SOURCE_LIMIT,
            )
        except Exception as exc:  # noqa: BLE001
            self.compatibility_label.setText(self.tr("Could not read loaded game archives: {error}").format(error=exc))
            return

        self.count_label.setText(
            self.tr("Showing the first {count} items. Type more to narrow the list.").format(count=len(rows))
            if len(rows) >= _SOURCE_LIMIT
            else ""
        )
        preselect_row = 0 if rows else -1
        wanted_sidecar = (self.initial_ref.sidecar_path if self.initial_ref is not None else "").replace("\\", "/").casefold()
        for idx, row in enumerate(rows):
            display = str(row.get("display_name") or row.get("stem") or "")
            sidecar = str(row.get("sidecar_path") or "")
            stem = str(row.get("stem") or "") or sidecar
            item = QListWidgetItem(f"{display}\n{stem}" if display and display.casefold() != stem.casefold() else stem)
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setToolTip(sidecar)
            self.source_list.addItem(item)
            if wanted_sidecar and sidecar.replace("\\", "/").casefold() == wanted_sidecar:
                preselect_row = idx
        if preselect_row >= 0:
            self.source_list.setCurrentRow(preselect_row)
        elif not rows:
            self.compatibility_label.setText(self.tr("No game item matches this search."))

    def _on_source_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        self.wrapper_list.clear()
        self.compatibility_label.setText("")
        self.ok_button.setEnabled(False)
        if current is None:
            return
        row = current.data(Qt.ItemDataRole.UserRole) or {}
        sidecar_path = str(row.get("sidecar_path") or "")
        display_name = str(row.get("display_name") or row.get("stem") or "")
        try:
            mesh_path, resolved_xml_path, xml_text = read_archive_sidecar_text(self.archive_source, sidecar_path)
            wrappers: Sequence[PacXmlMaterialInfo] = list_pac_xml_materials(xml_text)
        except Exception as exc:  # noqa: BLE001
            self.compatibility_label.setText(self.tr("Failed to read {path}: {error}").format(path=sidecar_path, error=exc))
            return

        self._loaded_mesh_path = mesh_path
        self._loaded_sidecar_path = resolved_xml_path
        self._loaded_display_name = display_name
        self._loaded_xml_text = xml_text
        self._loaded_wrappers = tuple(wrappers)
        self._loaded_versions = len(material_variant_fragments(xml_text))

        preselect_wrapper = 0 if wrappers else -1
        wanted_wrapper = (self.initial_ref.wrapper_name if self.initial_ref is not None else "").casefold()
        for idx, info in enumerate(wrappers):
            dye = self.tr("Dyeable") if info.has_dye_wiring else self.tr("Dye limited")
            textures = self.tr("{count} textures").format(count=len(info.texture_paths))
            item = QListWidgetItem(f"{info.wrapper_name}\n{dye} · {textures}")
            item.setData(Qt.ItemDataRole.UserRole, info)
            item.setToolTip("\n".join((f"{info.wrapper_name} [{info.shader}]", *info.texture_paths[:12])))
            self.wrapper_list.addItem(item)
            if wanted_wrapper and info.wrapper_name.casefold() == wanted_wrapper:
                preselect_wrapper = idx
        if preselect_wrapper >= 0:
            self.wrapper_list.setCurrentRow(preselect_wrapper)
        else:
            self.compatibility_label.setText(self.tr("This item has no materials to choose from."))

    def _on_wrapper_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current is None:
            self.ok_button.setEnabled(False)
            self.compatibility_label.setText("")
            return
        info: PacXmlMaterialInfo = current.data(Qt.ItemDataRole.UserRole)
        status, details = assess_slot_dye_compatibility(
            self.target_mesh_path,
            info.shader,
            info.has_dye_wiring,
        )
        notes = [
            self.tr("This material can be dyed. Check the result in game.")
            if status == "dyeable"
            else self.tr("Dyeing this material in game may not work.")
        ]
        if self._loaded_versions > 1:
            # The transplant copies one block into every variant of the target.
            notes.append(
                self.tr("This item has {count} colour versions. CDMW uses the first one for every version of your item.")
                .format(count=self._loaded_versions)
            )
        self.compatibility_label.setText("\n".join(notes))
        self.compatibility_label.setToolTip(details)
        self.ok_button.setEnabled(True)

    def _accept_current(self) -> None:
        current = self.wrapper_list.currentItem()
        if current is None:
            return
        info: PacXmlMaterialInfo = current.data(Qt.ItemDataRole.UserRole)
        stem = self._loaded_display_name or self._loaded_mesh_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        label = f"{stem} · {info.wrapper_name}" if stem else info.wrapper_name
        self._selected_ref = ExistingGameMaterialRef(
            source_mesh_path=self._loaded_mesh_path,
            sidecar_path=self._loaded_sidecar_path,
            wrapper_name=info.wrapper_name,
            shader=info.shader,
            auto_detected=False,
            display_label=label,
        )
        self._selected_xml = self._loaded_xml_text
        self.accept()


def choose_existing_game_material(
    parent,
    archive_source,
    *,
    target_mesh_path: str = "",
    initial_ref: ExistingGameMaterialRef | None = None,
    part_name: str = "",
) -> tuple[ExistingGameMaterialRef, str] | None:
    """Open the Existing Game Material picker modal and return `(ref, xml_text)` or None."""

    if archive_source is None:
        raise ValueError("Open game archives in Archive Browser before selecting an Existing Game Material.")
    dialog = ExistingMaterialPickerDialog(
        archive_source,
        target_mesh_path=target_mesh_path,
        initial_ref=initial_ref,
        part_name=part_name,
        parent=parent,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.selected_result()


__all__ = ["ExistingMaterialPickerDialog", "choose_existing_game_material"]
