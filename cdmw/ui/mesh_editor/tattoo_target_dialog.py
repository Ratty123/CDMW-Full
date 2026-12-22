"""Choose which of the game's tattoos a tattoo mod replaces."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.mesh_tattoo_export import TattooTarget

_PATH_ROLE = Qt.ItemDataRole.UserRole


class TattooTargetDialog(QDialog):
    """The barbershop's tattoos with their pictures; one takes the new design."""

    def __init__(self, parent: QWidget | None, targets: Sequence[TattooTarget], *, preferred: str = "",
                 has_icon: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("TattooTargetDialog")
        self.setWindowTitle("Build Tattoo Mod")
        self.resize(720, 560)
        self._targets = {target.path: target for target in targets}
        layout = QVBoxLayout(self)
        hint = QLabel(
            "Choose the game tattoo your design replaces. In game, pick that tattoo at the barber to wear your "
            "design; its colour, strength, place and size are set there. Everyone who wears it gets your design.",
            self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Filter by number")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.list = QListWidget(self)
        self.list.setObjectName("TattooTargetList")
        self.list.setViewMode(QListWidget.ViewMode.IconMode)
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setMovement(QListWidget.Movement.Static)
        self.list.setUniformItemSizes(True)
        self.list.setIconSize(QSize(96, 96))
        metrics = self.list.fontMetrics()
        self.list.setGridSize(QSize(max(120, metrics.horizontalAdvance("Tattoo 0000_00") + 24),
                                    112 + metrics.height() * 2))
        for target in targets:
            item = QListWidgetItem(target.label)
            item.setData(_PATH_ROLE, target.path)
            item.setToolTip(target.path)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.list.addItem(item)
            if target.path == preferred:
                self.list.setCurrentItem(item)
        self.list.currentItemChanged.connect(lambda _current, _previous: self._refresh())
        self.list.itemDoubleClicked.connect(lambda _item: self._accept_choice())
        layout.addWidget(self.list, 1)
        self.shared_note = QLabel("", self)
        self.shared_note.setWordWrap(True)
        layout.addWidget(self.shared_note)
        self.replace_icon = QCheckBox("Also change its picture in the barbershop", self)
        self.replace_icon.setChecked(has_icon)
        self.replace_icon.setVisible(has_icon)
        layout.addWidget(self.replace_icon)
        untested = QLabel("Tattoo mods are experimental and not tested in game yet.", self)
        untested.setObjectName("HintLabel")
        untested.setWordWrap(True)
        layout.addWidget(untested)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Next…")
        self.buttons.accepted.connect(self._accept_choice)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._refresh()

    def selected_target(self) -> TattooTarget | None:
        item = self.list.currentItem()
        return self._targets.get(item.data(_PATH_ROLE)) if item is not None and not item.isHidden() else None

    def wants_icon(self) -> bool:
        return not self.replace_icon.isHidden() and self.replace_icon.isChecked()

    def set_icons(self, images: Mapping[str, QImage]) -> None:
        """Show the barbershop's pictures, by their file path."""

        by_path = {target.path: images.get(target.icon_path) for target in self._targets.values()}
        for index in range(self.list.count()):
            item = self.list.item(index)
            image = by_path.get(item.data(_PATH_ROLE))
            if image is not None and not image.isNull():
                item.setIcon(QIcon(QPixmap.fromImage(image)))

    def _filter(self, text: str) -> None:
        wanted = text.strip().casefold()
        for index in range(self.list.count()):
            item = self.list.item(index)
            item.setHidden(bool(wanted) and wanted not in item.text().casefold()
                           and wanted not in str(item.data(_PATH_ROLE)))
        self._refresh()

    def _refresh(self) -> None:
        target = self.selected_target()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(target is not None)
        self.shared_note.setText("Men and women share this tattoo, so both get your design."
                                 if target is not None and target.shared else "")

    def _accept_choice(self) -> None:
        if self.selected_target() is not None:
            self.accept()


__all__ = ["TattooTargetDialog"]
