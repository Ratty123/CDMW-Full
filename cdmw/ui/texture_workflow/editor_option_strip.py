"""The option strip above the Textures canvas: the settings of the tool that is active.

Textures > Edit shows its tools as a slim column of icons, and what the chosen tool can
be set to in one strip over the canvas. The options used most are always there; the rest
of the tool's options come with "More options". The Mesh Editor's texture panel keeps the
form of the same rows (``TextureEditorTab._build_tool_settings_section``).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSlider, QToolButton, QWidget

from cdmw.ui.wrapping_layout import WrappingLayout

#: The options that stay on the strip. Every other option of the tool is under "More options".
MAIN_OPTIONS = frozenset({
    "brush_preset", "paint_color", "brush_size", "hardness", "opacity", "strength", "smudge_strength",
    "dodge_burn_mode", "dodge_burn_exposure", "patch_blend", "gradient_type", "sharpen_mode", "soften_mode",
    "fill_tolerance", "fill_contiguous", "clone_clear_source", "lasso_snap_to_edges", "lasso_snap_radius",
    "lasso_snap_sensitivity", "recolor_mode", "recolor_source", "recolor_target", "recolor_tolerance",
    "recolor_strength", "recolor_apply",
})
SLIDER_WIDTH = 96


class ToolOptionStrip(QFrame):
    """Label and field pairs in a line that wraps, filled one option at a time."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("EditorActionPane")
        self._cells: dict[str, tuple[QWidget, QWidget]] = {}
        self._arranged = False
        self._layout = WrappingLayout(self)
        self._layout.setContentsMargins(8, 4, 8, 4)
        self._layout.setSpacing(12)
        self.more_button = QToolButton(self)
        self.more_button.setText("More options")
        self.more_button.setCheckable(True)
        self.more_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.more_button.setArrowType(Qt.RightArrow)
        self.more_button.setObjectName("SectionToggle")
        self.more_button.toggled.connect(self._toggle_more)

    def add_option(self, key: str, label_text: str, field: QWidget) -> QLabel | None:
        """Add one option and return its label, the pair ``_tool_setting_rows`` keeps."""

        cell = QWidget()
        row = QHBoxLayout(cell)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        label = None
        if label_text:
            label = QLabel(label_text)
            row.addWidget(label)
        if isinstance(field, QLabel):
            # A hint, not a control: one quiet line.
            field.setWordWrap(False)
            field.setObjectName("HintLabel")
        row.addWidget(field)
        if isinstance(field, QSlider):
            field.setFixedWidth(SLIDER_WIDTH)
            value = QLabel(str(field.value()))
            value.setObjectName("HintLabel")
            value.setMinimumWidth(value.fontMetrics().horizontalAdvance("-180"))
            field.valueChanged.connect(lambda number, target=value: target.setText(str(number)))
            row.addWidget(value)
        cell.setParent(self)
        self._cells[key] = (cell, field)
        self._arranged = False
        return label

    def _arrange(self) -> None:
        """The main options, then "More options", then what it opens."""

        if self._arranged:
            return
        while self._layout.count():
            self._layout.takeAt(0)
        cells = [(key in MAIN_OPTIONS, cell) for key, (cell, _field) in self._cells.items()]
        for widget in (*(cell for main, cell in cells if main), self.more_button,
                       *(cell for main, cell in cells if not main)):
            self._layout.addWidget(widget)
        self._arranged = True

    def refresh(self) -> None:
        """Follow the active tool: a field hidden for it takes its whole cell with it."""

        self._arrange()
        more = False
        expanded = self.more_button.isChecked()
        for key, (cell, field) in self._cells.items():
            wanted = not field.isHidden()
            if key not in MAIN_OPTIONS:
                more = more or wanted
                wanted = wanted and expanded
            cell.setVisible(wanted)
        self.more_button.setVisible(more)
        self._layout.invalidate()
        self.updateGeometry()

    def _toggle_more(self, expanded: bool) -> None:
        self.more_button.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
        self.refresh()


__all__ = ["MAIN_OPTIONS", "ToolOptionStrip"]
