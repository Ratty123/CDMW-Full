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

from cdmw.blender_addon.cdmw_blender_bridge.core.names import slot_name
from cdmw.core.material_shader_controls import material_variant_fragments
from cdmw.core.pac_xml_material_transplant import PacXmlMaterialInfo, assess_slot_dye_compatibility, list_pac_xml_materials
from cdmw.domain.mesh.replacement import ExistingGameMaterialRef
from cdmw.services.mesh_existing_materials import (
    filter_material_sources,
    list_archive_material_sources,
    read_archive_sidecar_text,
)
from cdmw.ui.mesh_editor.refit_background import RefitBackgroundRunner


#: The list stops here; a longer search narrows it.
_SOURCE_LIMIT = 150


def _short_file_name(stem: str) -> str:
    """A game file's name without the "cd_" that nearly all of them start with."""

    return stem[3:] if stem[:3].casefold() == "cd_" else stem


def _short_material_names(names: Sequence[str]) -> list[str]:
    """The names without the words that all of them start with; the full ones are tooltips."""

    words = [name.split("_") for name in names]
    shared = 0
    if len({name.casefold() for name in names}) > 1:
        for column in zip(*words):
            if len({word.casefold() for word in column}) > 1:
                break
            shared += 1
    return ["_".join(row[shared:]) for row in words]


class ExistingMaterialPickerDialog(QDialog):
    """Pick a game item on the left and one of its materials on the right."""

    def __init__(
        self,
        archive_source,
        *,
        target_mesh_path: str = "",
        initial_ref: ExistingGameMaterialRef | None = None,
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
        self._rows: list[dict[str, str]] | None = None
        # Listing every game item takes seconds; typing then only filters that list.
        self._runner = RefitBackgroundRunner(lambda: None)

        self.setWindowTitle(self.tr("Choose Material"))
        self.resize(860, 520)

        root = QVBoxLayout(self)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.tr("Search by item name"))
        root.addWidget(self.search_edit)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.source_list = QListWidget()
        self.wrapper_list = QListWidget()
        self.source_label = QLabel(self.tr("Item"))
        self.wrapper_label = QLabel(self.tr("Material"))
        for heading, rows in ((self.source_label, self.source_list), (self.wrapper_label, self.wrapper_list)):
            # Long names end in dots; the full path is in the tooltip.
            rows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            rows.setTextElideMode(Qt.TextElideMode.ElideRight)
            pane = QWidget()
            column = QVBoxLayout(pane)
            column.setContentsMargins(0, 0, 0, 0)
            column.addWidget(heading)
            column.addWidget(rows, 1)
            splitter.addWidget(pane)
        splitter.setSizes([440, 420])
        root.addWidget(splitter, 1)

        self.compatibility_label = QLabel("")
        self.compatibility_label.setWordWrap(True)
        root.addWidget(self.compatibility_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText(self.tr("Use Material"))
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
        self._show_note(self.tr("Loading..."))
        self._runner.start(
            lambda _log, stop: list_archive_material_sources(archive_source, stop_event=stop),
            self._show_rows,
            lambda error: self._show_note(
                self.tr("Could not read loaded game archives: {error}").format(error=error)),
        )

    def _show_rows(self, rows: list[dict[str, str]]) -> None:
        self._rows = list(rows)
        self._populate_sources()

    def done(self, result: int) -> None:
        # A list that arrives after closing is dropped, and the work is asked to stop.
        self._search_timer.stop()
        self._runner.invalidate()
        super().done(result)

    def _slot_text(self, text: str) -> str:
        """The slot words of the Blender add-on, in CDMW's own language."""

        return {
            "Upper Body": self.tr("Upper Body"),
            "Lower Body": self.tr("Lower Body"),
            "Gloves": self.tr("Gloves"),
            "Helmet": self.tr("Helmet"),
            "Shoulders": self.tr("Shoulders"),
            "Boots": self.tr("Boots"),
            "Cloak": self.tr("Cloak"),
            "Jacket": self.tr("Jacket"),
            "Vest": self.tr("Vest"),
            "Belt": self.tr("Belt"),
            "Accessory": self.tr("Accessory"),
            "Bag": self.tr("Bag"),
            "Earring": self.tr("Earring"),
            "Necklace": self.tr("Necklace"),
            "Ring": self.tr("Ring"),
            "Mask": self.tr("Mask"),
            "Hair": self.tr("Hair"),
            "Beard": self.tr("Beard"),
            "Head": self.tr("Head"),
            "Underwear": self.tr("Underwear"),
            "Body": self.tr("Body"),
            "Shield": self.tr("Shield"),
            "Tower Shield": self.tr("Tower Shield"),
            "Sword": self.tr("Sword"),
            "Dagger": self.tr("Dagger"),
            "Axe": self.tr("Axe"),
            "Mace": self.tr("Mace"),
            "Hammer": self.tr("Hammer"),
            "Spear": self.tr("Spear"),
            "Pike": self.tr("Pike"),
            "Bow": self.tr("Bow"),
            "Pistol": self.tr("Pistol"),
            "Quiver": self.tr("Quiver"),
        }.get(text, text)

    def selected_result(self) -> tuple[ExistingGameMaterialRef, str] | None:
        if self._selected_ref is None:
            return None
        return self._selected_ref, self._selected_xml

    def _show_counts(self, limited: bool = False) -> None:
        items = f"{self.source_list.count()}+" if limited else str(self.source_list.count())
        self.source_label.setText(f"{self.tr('Item')} ({items})")
        self.source_label.setToolTip(
            self.tr("Showing the first {count} items. Type more to narrow the list.").format(count=_SOURCE_LIMIT)
            if limited
            else ""
        )
        self._show_material_count()

    def _show_material_count(self) -> None:
        self.wrapper_label.setText(f"{self.tr('Material')} ({self.wrapper_list.count()})")

    def _show_note(self, text: str, details: str = "") -> None:
        self.compatibility_label.setText(text)
        self.compatibility_label.setToolTip(details)

    def _populate_sources(self) -> None:
        if self._rows is None:
            return
        self.source_list.clear()
        self.wrapper_list.clear()
        self._show_counts()
        self._show_note("")
        self.ok_button.setEnabled(False)
        rows = filter_material_sources(self._rows, self.search_edit.text(), limit=_SOURCE_LIMIT)
        preselect_row = 0 if rows else -1
        wanted_sidecar = (self.initial_ref.sidecar_path if self.initial_ref is not None else "").replace("\\", "/").casefold()
        for idx, row in enumerate(rows):
            display = str(row.get("display_name") or row.get("stem") or "")
            sidecar = str(row.get("sidecar_path") or "")
            stem = str(row.get("stem") or "") or sidecar
            text = _short_file_name(stem)
            if display and display.casefold() != stem.casefold():
                # Only the words for a slot; the rest of a file name is a code.
                slots: list[str] = []
                slot_name(stem, translate=lambda word: slots.append(self._slot_text(word)) or word)
                text = " · ".join(filter(None, (display, " ".join(dict.fromkeys(slots)))))
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setToolTip(sidecar)
            self.source_list.addItem(item)
            if wanted_sidecar and sidecar.replace("\\", "/").casefold() == wanted_sidecar:
                preselect_row = idx
        self._show_counts(limited=len(rows) >= _SOURCE_LIMIT)
        if preselect_row >= 0:
            self.source_list.setCurrentRow(preselect_row)
        elif not rows:
            self.compatibility_label.setText(self.tr("No game item matches this search."))

    def _on_source_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        self.wrapper_list.clear()
        self._show_material_count()
        self._show_note("")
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
        names = _short_material_names([info.wrapper_name for info in wrappers])
        for idx, (info, name) in enumerate(zip(wrappers, names)):
            status, details = assess_slot_dye_compatibility(self.target_mesh_path, info.shader, info.has_dye_wiring)
            dye = self.tr("Dyeable") if status == "dyeable" else self.tr("Dye limited")
            item = QListWidgetItem(f"{name or self.tr('main')} · {dye}")
            item.setData(Qt.ItemDataRole.UserRole, info)
            item.setToolTip("\n".join((f"{info.wrapper_name} [{info.shader}]", details, *info.texture_paths[:12])))
            self.wrapper_list.addItem(item)
            if wanted_wrapper and info.wrapper_name.casefold() == wanted_wrapper:
                preselect_wrapper = idx
        self._show_material_count()
        if preselect_wrapper >= 0:
            self.wrapper_list.setCurrentRow(preselect_wrapper)
        else:
            self.compatibility_label.setText(self.tr("This item has no materials to choose from."))

    def _on_wrapper_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        self.ok_button.setEnabled(current is not None)
        if current is not None and self._loaded_versions > 1:
            # The transplant copies one block into every variant of the target.
            self._show_note(
                self.tr("Uses the first of {count} colour versions").format(count=self._loaded_versions),
                self.tr("This item has {count} colour versions. CDMW uses the first one for every version of your item.")
                .format(count=self._loaded_versions),
            )
        else:
            self._show_note("")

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
) -> tuple[ExistingGameMaterialRef, str] | None:
    """Open the Existing Game Material picker modal and return `(ref, xml_text)` or None."""

    if archive_source is None:
        raise ValueError("Open game archives in Browse Archives before selecting an Existing Game Material.")
    dialog = ExistingMaterialPickerDialog(
        archive_source,
        target_mesh_path=target_mesh_path,
        initial_ref=initial_ref,
        parent=parent,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.selected_result()


__all__ = ["ExistingMaterialPickerDialog", "choose_existing_game_material"]
