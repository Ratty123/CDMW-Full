"""The Atmosphere & Weather page of the Prefabs & World tab (experimental, untested in game).

Presentation only. The page holds an :class:`AtmosphereEdits` and shows the
library the owner hands it (:meth:`AtmospherePage.set_library`); reading the
archives, building and exporting happen in the owner's worker
(``cdmw/ui/archive_browser/atmosphere_actions.py``) through the callbacks in
:class:`AtmosphereActions`. Editing a field only checks the value's shape: the
file itself is built and verified when the mod is exported.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.core.environment_prefab import CHECK_STORED, EnvironmentPrefabError, check_value
from cdmw.domain.atmosphere import catalog
from cdmw.services.atmosphere_service import (
    AtmosphereEdits,
    AtmosphereError,
    AtmosphereFile,
    AtmosphereLibrary,
    apply_starter,
    batch_apply,
    copy_preset_values,
    diff_presets,
    effective_values,
    normalized_value,
    parse_value_text,
    recipe_from_json,
    recipe_to_json,
    save_draft,
    value_text,
)
from cdmw.ui.prefabs_world.tone_preview import TonePreview

EXPERIMENTAL = ("Experimental: these edits have not been tested in game. Values a preset does not set are "
                "inherited from the game; tick Override to add one to the preset, untick it to remove one.")
KEY_ROLE = Qt.ItemDataRole.UserRole
PATH_ROLE = Qt.ItemDataRole.UserRole + 1
KIND_ROLE = Qt.ItemDataRole.UserRole + 2
COLUMN_FIELD, COLUMN_VALUE, COLUMN_STATE, COLUMN_OVERRIDE = 0, 1, 2, 3
PRESENCE_ROLE = Qt.ItemDataRole.UserRole + 3


def _noop(*_args, **_kwargs) -> None:
    return None


@dataclass
class AtmosphereActions:
    """What the page asks its owner to do."""

    reload: Callable[[], None] = _noop
    export: Optional[Callable[[AtmosphereEdits], None]] = None
    open_mod: Optional[Callable[[], None]] = None
    open_texture: Optional[Callable[[str], None]] = None
    browse: Optional[Callable[[str], None]] = None
    #: Where unsaved edits are kept between sessions; ``None`` keeps no draft.
    draft_path: Optional[Path] = None


class _DraftSignals(QObject):
    saved = Signal(str)


class _DraftJob(QRunnable):
    def __init__(self, edits: AtmosphereEdits, path: Path, signals: _DraftSignals) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._edits, self._path, self._signals = edits, path, signals

    def run(self) -> None:
        try:
            save_draft(self._edits, self._path)
            self._signals.saved.emit("")
        except Exception as exc:  # noqa: BLE001 - a draft is a help; report, never raise
            self._signals.saved.emit(str(exc))


def _swatch(kind: str, value: object) -> QIcon:
    if kind != "color" or value is None:
        return QIcon()
    try:
        from cdmw.domain.archives.prefab_values import color_from_xml

        red, green, blue, alpha = color_from_xml(value) if isinstance(value, str) else tuple(value)  # type: ignore[misc]
    except (TypeError, ValueError):
        return QIcon()
    pixmap = QPixmap(14, 14)
    pixmap.fill(QColor(red, green, blue, alpha))
    return QIcon(pixmap)


def _kelvin_color(kelvin: float) -> QColor:
    """An approximate sRGB swatch for a colour temperature (Tanner Helland's fit)."""

    temp = max(1000.0, min(40000.0, float(kelvin))) / 100.0
    if temp <= 66:
        red = 255.0
        green = 99.4708025861 * math.log(temp) - 161.1195681661
        blue = 0.0 if temp <= 19 else 138.5177312231 * math.log(temp - 10) - 305.0447927307
    else:
        red = 329.698727446 * ((temp - 60) ** -0.1332047592)
        green = 288.1221695283 * ((temp - 60) ** -0.0755148492)
        blue = 255.0
    clamp = lambda value: int(max(0, min(255, value)))  # noqa: E731
    return QColor(clamp(red), clamp(green), clamp(blue))


class AtmospherePage(QWidget):
    """Five sections of environment values, with preview, compare, batch apply and textures."""

    edits_changed = Signal()

    def __init__(self, actions: Optional[AtmosphereActions] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("atmospherePage")
        self.actions = actions or AtmosphereActions()
        self.library: Optional[AtmosphereLibrary] = None
        self.edits = AtmosphereEdits()
        self.current_path = ""
        self.loading = False
        self._filling = False
        self._draft_pool = QThreadPool(self)
        self._draft_pool.setMaxThreadCount(1)
        self._draft_signals = _DraftSignals()
        self._draft_signals.saved.connect(self._draft_saved, Qt.ConnectionType.QueuedConnection)
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(800)
        self._draft_timer.timeout.connect(self._save_draft_now)
        self._pending_draft: Optional[AtmosphereEdits] = None
        self.trees: dict[str, QTreeWidget] = {}
        self._build()

    # --- layout ------------------------------------------------------------------------

    def _build(self) -> None:
        title = QLabel("Atmosphere & Weather (Experimental)")
        font = title.font()
        font.setPointSizeF(font.pointSizeF() + 2)
        font.setBold(True)
        title.setFont(font)
        note = QLabel(EXPERIMENTAL)
        note.setWordWrap(True)
        note.setObjectName("atmosphereExperimentalNote")
        self.status = QLabel("")
        self.status.setObjectName("atmosphereStatus")
        self.status.setWordWrap(True)

        self.start_button = QToolButton()
        self.start_button.setObjectName("atmosphereStartFrom")
        self.start_button.setText("Start from…")
        self.start_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.start_menu = QMenu(self.start_button)
        for starter in catalog.STARTERS:
            action = self.start_menu.addAction(starter.title)
            action.setToolTip(starter.description + " Experimental; untested in game.")
            action.triggered.connect(lambda _checked=False, item=starter: self.apply_starter(item))
        self.start_menu.addSeparator()
        copy_action = self.start_menu.addAction("Copy Values from Another Preset…")
        copy_action.triggered.connect(lambda _checked=False: self._choose_copy_source())
        self.start_button.setMenu(self.start_menu)

        self.recipe_button = QToolButton()
        self.recipe_button.setText("Recipe")
        self.recipe_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        recipe_menu = QMenu(self.recipe_button)
        recipe_menu.addAction("Import Recipe…").triggered.connect(lambda _checked=False: self._choose_recipe())
        recipe_menu.addAction("Export Recipe…").triggered.connect(lambda _checked=False: self._save_recipe())
        self.recipe_button.setMenu(recipe_menu)
        self.open_mod_button = QPushButton("Open Mod…")
        self.open_mod_button.setToolTip("Continue an atmosphere mod CDMW wrote: its edits are read from manifest.json.")
        self.open_mod_button.clicked.connect(lambda: self.actions.open_mod and self.actions.open_mod())
        self.export_button = QPushButton("Export Mod…")
        self.export_button.setObjectName("atmosphereExport")
        self.export_button.setToolTip("Write the edited files as a DMM mod (optionally sent to DMM, with a ZIP copy).")
        self.export_button.clicked.connect(self._export)
        from cdmw.ui.saved_work.add_to_project import AddToProjectAction

        self.project_action = AddToProjectAction(self, kind="atmosphere_edit", studio="atmosphere",
                                                 collect=self._project_edits)
        self.project_action.status.connect(lambda text, error: self.set_status(text, error=error))
        self.project_button = self.project_action.button
        self.reset_button = QPushButton("Discard All Edits")
        self.reset_button.clicked.connect(self._discard_all)
        self.reload_button = QPushButton("Reload")
        self.reload_button.clicked.connect(lambda: self.actions.reload())

        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        for widget in (self.start_button, self.recipe_button, self.open_mod_button, self.reset_button,
                       self.reload_button, self.export_button, self.project_button):
            header.addWidget(widget)

        self.draft_banner = QFrame()
        self.draft_banner.setObjectName("atmosphereDraftBanner")
        self.draft_banner.setFrameShape(QFrame.Shape.StyledPanel)
        banner = QHBoxLayout(self.draft_banner)
        self.draft_label = QLabel("Unsaved Atmosphere & Weather edits from an earlier session were found.")
        recover = QPushButton("Recover")
        recover.setObjectName("atmosphereRecoverDraft")
        recover.clicked.connect(self.recover_draft)
        discard = QPushButton("Discard")
        discard.clicked.connect(self.discard_draft)
        banner.addWidget(self.draft_label, 1)
        banner.addWidget(recover)
        banner.addWidget(discard)
        self.draft_banner.hide()
        self._draft: Optional[AtmosphereEdits] = None

        # Left: presets.
        self.preset_list = QListWidget()
        self.preset_list.setObjectName("atmospherePresetList")
        self.preset_list.currentItemChanged.connect(lambda current, _previous: self._preset_chosen(current))
        check_all = QPushButton("Check All")
        check_all.clicked.connect(lambda: self._check_all(True))
        check_none = QPushButton("Check None")
        check_none.clicked.connect(lambda: self._check_all(False))
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(QLabel("Presets (checked ones take Batch Apply and Start from)"))
        left_layout.addWidget(self.preset_list, 1)
        row = QHBoxLayout()
        row.addWidget(check_all)
        row.addWidget(check_none)
        left_layout.addLayout(row)

        # Centre: the five sections.
        self.sections = QTabWidget()
        self.sections.setObjectName("atmosphereSections")
        for key, label in catalog.SECTIONS:
            tree = QTreeWidget()
            tree.setObjectName(f"atmosphereSection_{key}")
            tree.setColumnCount(4)
            tree.setHeaderLabels(["Field", "Value", "State", "Override"])
            tree.headerItem().setToolTip(COLUMN_OVERRIDE, "Ticked: this preset sets the value. Unticked: the "
                                         "value is inherited. Changing it adds or removes the value.")
            tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            tree.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                 | QAbstractItemView.EditTrigger.EditKeyPressed)
            tree.itemChanged.connect(self._item_changed)
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            tree.customContextMenuRequested.connect(lambda point, owner=tree: self._tree_menu(owner, point))
            self.trees[key] = tree
            self.sections.addTab(tree, label)

        # Right: preview, compare, batch, textures.
        self.tools = QTabWidget()
        self.tools.setObjectName("atmosphereTools")
        self.preview = TonePreview()
        self.tools.addTab(self.preview, "Preview")
        self.tools.addTab(self._build_compare(), "Compare")
        self.tools.addTab(self._build_batch(), "Batch Apply")
        self.tools.addTab(self._build_textures(), "Textures")

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(self.sections)
        splitter.addWidget(self.tools)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 2)

        self.body = QStackedWidget()
        self.message = QLabel("Open this page to read the environment presets.")
        self.message.setObjectName("atmosphereMessage")
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        self.retry_button = QPushButton("Try Again")
        self.retry_button.clicked.connect(lambda: self.actions.reload())
        self.retry_button.hide()
        message_page = QWidget()
        message_layout = QVBoxLayout(message_page)
        message_layout.addStretch(1)
        message_layout.addWidget(self.message)
        message_layout.addWidget(self.retry_button, 0, Qt.AlignmentFlag.AlignCenter)
        message_layout.addStretch(1)
        self.body.addWidget(message_page)
        self.body.addWidget(splitter)

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addWidget(note)
        layout.addWidget(self.draft_banner)
        layout.addWidget(self.body, 1)
        layout.addWidget(self.status)
        self._set_ready(False)

    def _build_compare(self) -> QWidget:
        page = QWidget()
        self.compare_left = QComboBox()
        self.compare_left.setObjectName("atmosphereCompareLeft")
        self.compare_right = QComboBox()
        self.compare_right.setObjectName("atmosphereCompareRight")
        self.compare_only = QCheckBox("Only differences")
        self.compare_only.setChecked(True)
        self.compare_table = QTableWidget(0, 4)
        self.compare_table.setObjectName("atmosphereCompareTable")
        self.compare_table.setHorizontalHeaderLabels(["Field", "Section", "Left", "Right"])
        self.compare_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.compare_table.horizontalHeader().setStretchLastSection(True)
        for widget in (self.compare_left, self.compare_right):
            widget.currentIndexChanged.connect(lambda _index: self.refresh_compare())
        self.compare_only.toggled.connect(lambda _checked: self.refresh_compare())
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        row.addWidget(self.compare_left, 1)
        row.addWidget(QLabel("vs"))
        row.addWidget(self.compare_right, 1)
        layout.addLayout(row)
        layout.addWidget(self.compare_only)
        layout.addWidget(self.compare_table, 1)
        return page

    def _build_batch(self) -> QWidget:
        page = QWidget()
        self.batch_field = QComboBox()
        self.batch_field.setObjectName("atmosphereBatchField")
        self.batch_field.setEditable(False)
        self.batch_value = QLineEdit()
        self.batch_value.setObjectName("atmosphereBatchValue")
        self.batch_value.setPlaceholderText("New value (a number, yes/no, x, y, z or #RRGGBBAA)")
        apply = QPushButton("Apply to Checked Presets")
        apply.setObjectName("atmosphereBatchApply")
        apply.clicked.connect(self._batch_clicked)
        clean = QPushButton("Zero Film Grain, Chromatic Aberration && Vignette")
        clean.setToolTip("Sets these three to 0 in every checked preset that sets them.")
        clean.clicked.connect(lambda: self.apply_starter(catalog.STARTERS[0]))
        self.batch_results = QListWidget()
        self.batch_results.setObjectName("atmosphereBatchResults")
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Field"))
        layout.addWidget(self.batch_field)
        layout.addWidget(QLabel("Value"))
        layout.addWidget(self.batch_value)
        self.batch_options = QHBoxLayout()
        self.batch_override_box = QCheckBox("Override inherited values (add them)")
        self.batch_override_box.setObjectName("atmosphereBatchOverride")
        self.batch_override_box.setToolTip("A checked preset that inherits the field gets it added, where its "
                                           "type allows that. Without this it is left out and named.")
        self.batch_options.addWidget(self.batch_override_box)
        self.batch_options.addWidget(apply)
        self.batch_options.addStretch(1)
        layout.addLayout(self.batch_options)
        layout.addWidget(clean)
        layout.addWidget(QLabel("Result"))
        layout.addWidget(self.batch_results, 1)
        return page

    def _build_textures(self) -> QWidget:
        page = QWidget()
        self.texture_table = QTableWidget(0, 2)
        self.texture_table.setObjectName("atmosphereTextureTable")
        self.texture_table.setHorizontalHeaderLabels(["Linked texture", "Used by"])
        self.texture_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.texture_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.texture_table.horizontalHeader().setStretchLastSection(True)
        edit = QPushButton("Edit in Texture Editor")
        edit.setToolTip("Open this texture in the Texture Editor and export it from there. This page does not "
                        "ship replacement DDS files yet; it can point a preset at another game texture.")
        edit.clicked.connect(self._edit_texture)
        self.path_table = QTableWidget(0, 3)
        self.path_table.setObjectName("atmospherePathTable")
        self.path_table.setHorizontalHeaderLabels(["Texture slot", "Path", "Shipped path"])
        self.path_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.path_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.path_table.horizontalHeader().setStretchLastSection(True)
        swap = QPushButton("Swap Path…")
        swap.setToolTip("Point this slot of the selected preset at another .dds in the game.")
        swap.clicked.connect(self._swap_path)
        reset = QPushButton("Reset Path")
        reset.clicked.connect(self._reset_path)
        self.particle_list = QListWidget()
        self.particle_list.setObjectName("atmosphereParticles")
        self.particle_list.itemDoubleClicked.connect(lambda item: self.actions.browse
                                                     and self.actions.browse(item.text()))
        show = QPushButton("Show in Browse Archives")
        show.clicked.connect(self._show_particle)
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Sky & Climate Textures"))
        layout.addWidget(self.texture_table, 2)
        row = QHBoxLayout()
        row.addWidget(edit)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(QLabel("Texture paths in the selected preset"))
        layout.addWidget(self.path_table, 2)
        row = QHBoxLayout()
        row.addWidget(swap)
        row.addWidget(reset)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(QLabel("Weather particle effects (edit them in their own tools)"))
        layout.addWidget(self.particle_list, 1)
        layout.addWidget(show)
        return page

    # --- state -------------------------------------------------------------------------

    def _set_ready(self, ready: bool) -> None:
        self.body.setCurrentIndex(1 if ready else 0)
        for widget in (self.start_button, self.recipe_button, self.export_button, self.reset_button,
                       self.project_button):
            widget.setEnabled(ready)

    def show_loading(self, text: str = "") -> None:
        self.loading = True
        self.retry_button.hide()
        self.message.setText(text or "Reading the environment presets…")
        if self.library is None:
            self._set_ready(False)

    def show_load_error(self, text: str) -> None:
        self.loading = False
        self.message.setText(f"Atmosphere & Weather could not open: {text}")
        self.retry_button.show()
        if self.library is None:
            self._set_ready(False)

    def set_library(self, library: AtmosphereLibrary) -> None:
        """Show the presets the owner read (on its worker). Edits are kept where they still apply."""

        self.loading = False
        self.library = library
        self._set_ready(True)
        self._fill_presets()
        self._fill_compare_choices()
        self._fill_batch_fields()
        self._fill_textures()
        missing = len(library.missing)
        presets = len(library.presets)
        self.set_status(f"{presets} environment presets and {len(library.files) - presets} XML presets read"
                        + (f"; {missing} not found in this game's archives." if missing else "."))
        if self.preset_list.count() and not self.current_path:
            self.preset_list.setCurrentRow(0)
        else:
            self.select_file(self.current_path)
        self._offer_draft()

    def set_status(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("QLabel { color: #d05050; }" if error else "")

    def set_edits(self, edits: AtmosphereEdits, note: str = "") -> None:
        self.edits = edits.copy()
        self._edits_touched(save=True)
        if note:
            self.set_status(note)

    # --- presets -----------------------------------------------------------------------

    def _fill_presets(self) -> None:
        self.preset_list.blockSignals(True)
        checked = set(self.checked_paths())
        self.preset_list.clear()
        assert self.library is not None
        for item in self.library.files.values():
            row = QListWidgetItem(self._preset_text(item))
            row.setData(PATH_ROLE, item.path)
            row.setToolTip(self._preset_tip(item))
            if item.kind == "prefab":
                row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                row.setCheckState(Qt.CheckState.Checked if item.path in checked else Qt.CheckState.Unchecked)
            if item.state:
                row.setForeground(QBrush(QColor(160, 120, 120)))
            self.preset_list.addItem(row)
        self.preset_list.blockSignals(False)

    def _preset_text(self, item: AtmosphereFile) -> str:
        count = sum(len(part) for part in self.edits.of(item.path).values())
        marks = []
        if item.prefab is not None:
            if "WeatherComponent" in item.prefab.types:
                marks.append("weather")
            if "ScenePostProcessingComponent" in item.prefab.types:
                marks.append("post")
        if item.dlc:
            marks.append("DLC")
        text = item.label + (f"  ({', '.join(marks)})" if marks else "")
        return text + (f"  • {count} edited" if count else "")

    def _preset_tip(self, item: AtmosphereFile) -> str:
        lines = [item.path, f"Package {item.package}"]
        if item.dlc:
            lines.append("Only the DLC ships this file: a mod that edits it does nothing without the DLC.")
        if item.state:
            lines.append(f"Cannot be edited: {item.state}.")
        return "\n".join(lines)

    def _refresh_preset_labels(self) -> None:
        if self.library is None:
            return
        for index in range(self.preset_list.count()):
            row = self.preset_list.item(index)
            item = self.library.file(row.data(PATH_ROLE))
            if item is not None:
                row.setText(self._preset_text(item))

    def checked_paths(self) -> tuple[str, ...]:
        found = []
        for index in range(self.preset_list.count()):
            row = self.preset_list.item(index)
            if row.flags() & Qt.ItemFlag.ItemIsUserCheckable and row.checkState() == Qt.CheckState.Checked:
                found.append(row.data(PATH_ROLE))
        return tuple(found)

    def set_checked(self, paths: Sequence[str]) -> None:
        wanted = {catalog.normalize(path) for path in paths}
        for index in range(self.preset_list.count()):
            row = self.preset_list.item(index)
            if row.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                row.setCheckState(Qt.CheckState.Checked if row.data(PATH_ROLE) in wanted else Qt.CheckState.Unchecked)

    def _check_all(self, checked: bool) -> None:
        if self.library is None:
            return
        self.set_checked([item.path for item in self.library.presets] if checked else [])

    def _preset_chosen(self, row: Optional[QListWidgetItem]) -> None:
        if row is None:
            return
        self.current_path = row.data(PATH_ROLE)
        self._fill_sections()
        self._fill_paths()
        self._refresh_preview()
        if self.current_path == catalog.LIGHT_PRESET_XML:
            self.sections.setCurrentIndex(len(catalog.SECTIONS) - 1)

    def select_file(self, path: str) -> bool:
        """Show ``path`` (a preset or XML path); ``False`` when the studio has no such file."""

        key = catalog.normalize(path)
        for index in range(self.preset_list.count()):
            if self.preset_list.item(index).data(PATH_ROLE) == key:
                self.preset_list.setCurrentRow(index)
                return True
        return False

    @property
    def current_file(self) -> Optional[AtmosphereFile]:
        return self.library.file(self.current_path) if self.library is not None and self.current_path else None

    # --- sections ----------------------------------------------------------------------

    def _rows_for(self, item: AtmosphereFile):
        """(section, group, key, label, kind, shipped value, present, state note, presence_editable)."""

        if item.prefab is not None:
            for field in item.prefab.fields:
                group = catalog.group_for(field.owner_type, field.member)
                note = ""
                if field.check == CHECK_STORED:
                    note = "check flag stored off (00): the game may ignore this value"
                if field.material:
                    group = f"Materials ({field.material})"
                yield (catalog.section_for(field.owner_type), group, field.key,
                       catalog.field_label(field.member), field.kind, field.value, field.present, note,
                       field.presence_editable)
        elif item.xml is not None:
            for value in item.xml.values:
                if value.kind in ("text", "path"):
                    continue
                if value.key.startswith("light:"):
                    _unit, light, attribute = value.key[len("light:"):].split(".", 2)
                    yield (catalog.LIGHTS, f"{value.group} lights", value.key, f"{light} · {attribute}",
                           value.kind, value.value, True, "", False)
                else:
                    group = f"Materials ({value.group})" if value.key.startswith("material:") else "default.xml"
                    label = value.key.split(".", 1)[-1]
                    yield (catalog.POST, group, value.key, catalog.field_label(label), value.kind, value.value,
                           True, "", False)

    def _fill_sections(self) -> None:
        self._filling = True
        try:
            for tree in self.trees.values():
                tree.clear()
            item = self.current_file
            if item is None or self.library is None:
                return
            files = [item]
            light = self.library.file(catalog.LIGHT_PRESET_XML)
            if light is not None and item.path != light.path:
                files.append(light)
            for source in files:
                own = self.edits.of(source.path)
                groups: dict[tuple[str, str], QTreeWidgetItem] = {}
                for section, group, key, label, kind, shipped, present, note, presence in self._rows_for(source):
                    if source is not item and section != catalog.LIGHTS:
                        continue
                    if source is item and section == catalog.LIGHTS and source.path != catalog.LIGHT_PRESET_XML:
                        continue
                    tree = self.trees[section]
                    parent = groups.get((section, group))
                    if parent is None:
                        parent = QTreeWidgetItem([group])
                        bold = QFont(parent.font(0))
                        bold.setBold(True)
                        parent.setFont(0, bold)
                        parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
                        tree.addTopLevelItem(parent)
                        parent.setExpanded(True)
                        groups[(section, group)] = parent
                    row = QTreeWidgetItem([label, "", ""])
                    row.setData(COLUMN_FIELD, KEY_ROLE, key)
                    row.setData(COLUMN_FIELD, PATH_ROLE, source.path)
                    row.setData(COLUMN_FIELD, KIND_ROLE, kind)
                    row.setToolTip(COLUMN_FIELD, f"{key}\n{source.path}")
                    parent.addChild(row)
                    self._show_row(row, source, key, kind, shipped, present, note, presence, own)
                for tree in self.trees.values():
                    tree.resizeColumnToContents(COLUMN_VALUE)
        finally:
            self._filling = False

    def _show_row(self, row, source, key, kind, shipped, present, note, presence, own) -> None:
        edited = key in own["values"]
        value = own["values"].get(key, shipped)
        requested = own["presence"].get(key)
        effective = present if requested is None else bool(requested)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if effective and not source.state:
            flags |= Qt.ItemFlag.ItemIsEditable
        if presence and not source.state:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        row.setFlags(flags)
        row.setData(COLUMN_FIELD, PRESENCE_ROLE, bool(presence))
        switched_off = present and requested is None and bool(note) and note.startswith("check flag")
        if presence:
            state_mark = (Qt.CheckState.PartiallyChecked if switched_off
                          else Qt.CheckState.Checked if effective else Qt.CheckState.Unchecked)
            row.setCheckState(COLUMN_OVERRIDE, state_mark)
        if requested is True and not present:
            row.setText(COLUMN_VALUE, value_text(kind, value))
            row.setIcon(COLUMN_VALUE, _swatch(kind, value))
            state = "Override: added by this mod"
            note = ""
        elif requested is True and present:
            row.setText(COLUMN_VALUE, value_text(kind, value))
            row.setIcon(COLUMN_VALUE, _swatch(kind, value))
            state = "Override: switched on by this mod (its check flag removed)"
            note = ""
        elif requested is False and present:
            row.setText(COLUMN_VALUE, "—")
            state = f"Inherited: removed by this mod (shipped {value_text(kind, shipped)})"
            row.setForeground(COLUMN_FIELD, QBrush(QColor(140, 140, 140)))
        elif not present:
            row.setText(COLUMN_VALUE, "—")
            state = "Inherited / not set in this preset"
            row.setForeground(COLUMN_FIELD, QBrush(QColor(140, 140, 140)))
        else:
            row.setText(COLUMN_VALUE, value_text(kind, value))
            row.setIcon(COLUMN_VALUE, _swatch(kind, value))
            if kind in ("float", "int") and key.endswith(".ColorTemperature"):
                pixmap = QPixmap(14, 14)
                pixmap.fill(_kelvin_color(float(value)))
                row.setIcon(COLUMN_VALUE, QIcon(pixmap))
            state = f"Edited (shipped {value_text(kind, shipped)})" if edited else "Set"
        if note:
            state += f" · {note}"
        if source.state:
            state = f"Read only: {source.state}"
        row.setText(COLUMN_STATE, state)
        font = QFont(row.font(COLUMN_VALUE))
        font.setBold(edited)
        row.setFont(COLUMN_VALUE, font)

    def find_row(self, key: str, path: str = "") -> Optional[QTreeWidgetItem]:
        wanted = catalog.normalize(path) if path else ""
        for tree in self.trees.values():
            for index in range(tree.topLevelItemCount()):
                group = tree.topLevelItem(index)
                for child_index in range(group.childCount()):
                    child = group.child(child_index)
                    if child.data(COLUMN_FIELD, KEY_ROLE) == key and (
                            not wanted or child.data(COLUMN_FIELD, PATH_ROLE) == wanted):
                        return child
        return None

    def _item_changed(self, row: QTreeWidgetItem, column: int) -> None:
        if self._filling:
            return
        key = row.data(COLUMN_FIELD, KEY_ROLE)
        path = row.data(COLUMN_FIELD, PATH_ROLE)
        kind = row.data(COLUMN_FIELD, KIND_ROLE)
        if not key:
            return
        # Act one event-loop turn later: the edit refills the tree, and clearing it while the
        # cell editor is still committing would pull the item out from under the view.
        if column == COLUMN_OVERRIDE and row.data(COLUMN_FIELD, PRESENCE_ROLE):
            checked = row.checkState(COLUMN_OVERRIDE) == Qt.CheckState.Checked
            QTimer.singleShot(0, lambda: self.set_override(path, key, checked))
        elif column == COLUMN_VALUE:
            text = row.text(COLUMN_VALUE)
            QTimer.singleShot(0, lambda: self.set_value_text(path, key, kind, text))

    def _seed_value(self, key: str, kind: str) -> object:
        """A starting value for a value being added: what another preset sets, else zero."""

        if self.library is not None:
            for item in self.library.presets:
                stored = item.values().get(key)
                if stored is not None:
                    return stored
        return {"bool": False, "int": 0, "float": 0.0, "float2": (0.0, 0.0), "float3": (0.0, 0.0, 0.0),
                "float4": (0.0, 0.0, 0.0, 0.0)}.get(kind, 0.0)

    def set_override(self, path: str, key: str, present: bool) -> bool:
        """Tick (the preset sets and applies the value) or untick (remove it, so it is inherited).

        Ticking adds a value the preset omits, or switches on one whose check flag is stored
        off (00) by removing that flag. Experimental: the flag's meaning is corpus-inferred.
        """

        item = self.library.file(path) if self.library is not None else None
        field = item.prefab.field(key) if item is not None and item.prefab is not None else None
        if field is None or not field.presence_editable:
            self.set_status(f"{key} cannot be added or removed.", error=True)
            self._fill_sections()
            return False
        from cdmw.core.prefab_presence_edit import presence_preview

        problems = presence_preview(item.prefab, {key: present}) if present else ()
        if problems:
            self.set_status(problems[0], error=True)
            self._fill_sections()
            return False
        if present and field.present and field.check == CHECK_STORED:
            self.edits.set_presence(path, key, True)
            note = (f"{key} switched on in {item.label}: its stored check flag is removed "
                    "(experimental, untested in game).")
        elif present == field.present:
            self.edits.set_presence(path, key, None)
            if not present:
                self.edits.clear_value(path, key)
            note = f"{key}: back to the shipped state."
        elif present:
            self.edits.set_presence(path, key, True)
            self.edits.set_value(path, key, normalized_value(field.kind, self._seed_value(key, field.kind)))
            note = f"{key} added to {item.label}; set its value (experimental, untested in game)."
        else:
            self.edits.set_presence(path, key, False)
            self.edits.clear_value(path, key)
            note = f"{key} removed from {item.label}: the game's inherited value applies."
        self.set_status(note)
        self._edits_touched()
        return True

    def set_value_text(self, path: str, key: str, kind: str, text: str) -> bool:
        """Set ``key`` from the text a person typed; ``False`` (and the reason shown) when it does not fit."""

        try:
            value = check_value(kind, parse_value_text(kind, text), key)
        except (AtmosphereError, EnvironmentPrefabError, ValueError) as exc:
            self.set_status(f"{key}: {exc}", error=True)
            self._fill_sections()
            return False
        item = self.library.file(path) if self.library is not None else None
        shipped = item.values().get(key) if item is not None else None
        from cdmw.core.environment_prefab import same_value

        if shipped is not None and same_value(kind, shipped, value):
            self.edits.clear_value(path, key)
        else:
            self.edits.set_value(path, key, normalized_value(kind, value))
        self.set_status(f"{key} set." if key in self.edits.of(path)["values"] else f"{key} back to the shipped value.")
        self._edits_touched()
        return True

    def reset_value(self, path: str, key: str) -> None:
        self.edits.clear_value(path, key)
        if self.edits.of(path)["presence"].get(key) is True:
            self.edits.set_presence(path, key, None)  # an added value without a value is not added
        self._edits_touched()

    def _tree_menu(self, tree: QTreeWidget, point) -> None:
        row = tree.itemAt(point)
        if row is None or not row.data(COLUMN_FIELD, KEY_ROLE):
            return
        key, path = row.data(COLUMN_FIELD, KEY_ROLE), row.data(COLUMN_FIELD, PATH_ROLE)
        menu = QMenu(tree)
        reset = menu.addAction("Reset to Shipped Value")
        reset.setEnabled(key in self.edits.of(path)["values"])
        reset.triggered.connect(lambda _checked=False: self.reset_value(path, key))
        batch = menu.addAction("Use in Batch Apply")
        batch.triggered.connect(lambda _checked=False: self._use_in_batch(key))
        self._extend_tree_menu(menu, row, path, key)
        menu.exec(tree.viewport().mapToGlobal(point))

    def _extend_tree_menu(self, menu: QMenu, row: QTreeWidgetItem, path: str, key: str) -> None:
        """Hook for more row actions."""

    def _edits_touched(self, *, save: bool = True) -> None:
        self._fill_sections()
        self._refresh_preset_labels()
        self._fill_paths()
        self._fill_textures()
        self._refresh_preview()
        self.refresh_compare()
        self.edits_changed.emit()
        if save:
            self._schedule_draft()

    # --- preview -----------------------------------------------------------------------

    def _refresh_preview(self) -> None:
        item = self.current_file
        if item is None:
            return
        if item.prefab is None and item.path != catalog.POSTPROCESS_XML:
            return
        self.preview.set_values(item.values(), effective_values(item, self.edits))

    # --- compare -----------------------------------------------------------------------

    def _fill_compare_choices(self) -> None:
        assert self.library is not None
        for combo in (self.compare_left, self.compare_right):
            combo.blockSignals(True)
            combo.clear()
            for item in self.library.files.values():
                if item.path == catalog.LIGHT_PRESET_XML:
                    continue
                combo.addItem(item.label, item.path)
            combo.blockSignals(False)
        if self.compare_right.count() > 1:
            self.compare_right.setCurrentIndex(1)
        self.refresh_compare()

    def diff_rows(self):
        if self.library is None or self.compare_left.count() == 0:
            return ()
        left, right = self.compare_left.currentData(), self.compare_right.currentData()
        if not left or not right:
            return ()
        return diff_presets(self.library, left, right, self.edits, only_different=self.compare_only.isChecked())

    def refresh_compare(self) -> None:
        rows = self.diff_rows()
        self.compare_table.setRowCount(len(rows))
        section_titles = dict(catalog.SECTIONS)
        for index, row in enumerate(rows):
            left = value_text("", row.left) if row.left_set else "inherited"
            right = value_text("", row.right) if row.right_set else "inherited"
            for column, text in enumerate((row.label, section_titles.get(row.section, row.section), left, right)):
                cell = QTableWidgetItem(text)
                if column == 0:
                    cell.setToolTip(row.key)
                self.compare_table.setItem(index, column, cell)

    # --- batch apply and starters --------------------------------------------------------

    def _fill_batch_fields(self) -> None:
        assert self.library is not None
        seen: dict[str, tuple[str, str]] = {}
        for item in self.library.presets:
            for field in item.prefab.fields if item.prefab is not None else ():
                if field.key.startswith("material:") or "#" in field.key:
                    continue
                seen.setdefault(field.key, (catalog.section_for(field.owner_type), catalog.field_label(field.member)))
        titles = dict(catalog.SECTIONS)
        self.batch_field.blockSignals(True)
        self.batch_field.clear()
        for key, (section, label) in sorted(seen.items(), key=lambda pair: (pair[1][0], pair[1][1].lower())):
            self.batch_field.addItem(f"{titles.get(section, section)} › {label}  ({key})", key)
        self.batch_field.blockSignals(False)

    def _use_in_batch(self, key: str) -> None:
        index = self.batch_field.findData(key)
        if index >= 0:
            self.batch_field.setCurrentIndex(index)
            self.tools.setCurrentIndex(2)

    def _batch_clicked(self) -> None:
        key = self.batch_field.currentData()
        if not key or self.library is None:
            return
        kind = ""
        for item in self.library.presets:
            found = item.prefab.field(key) if item.prefab is not None else None
            if found is not None:
                kind = found.kind
                break
        try:
            value = parse_value_text(kind, self.batch_value.text())
        except (AtmosphereError, ValueError) as exc:
            self.set_status(str(exc), error=True)
            return
        self.apply_batch(key, value, self.checked_paths(), override=self.batch_override())

    def batch_override(self) -> bool:
        """Whether Batch Apply adds values a preset inherits (presence-mask authoring)."""
        return self.batch_override_box.isChecked()

    def apply_batch(self, key: str, value: object, paths: Sequence[str], *, override: bool = False):
        if self.library is None:
            return ()
        if not paths:
            self.set_status("Check the presets Batch Apply should change first.", error=True)
            return ()
        outcomes = batch_apply(self.library, self.edits, paths, key, value, override=override)
        self._show_outcomes(outcomes, key)
        self._edits_touched()
        return outcomes

    def apply_starter(self, starter: catalog.StarterPreset):
        if self.library is None:
            return ()
        paths = self.checked_paths() or None
        outcomes = apply_starter(self.library, self.edits, starter, paths, override=self.batch_override())
        self._show_outcomes(outcomes, starter.title)
        self._edits_touched()
        self.tools.setCurrentIndex(2)
        return outcomes

    def _show_outcomes(self, outcomes, what: str) -> None:
        self.batch_results.clear()
        changed = sum(1 for outcome in outcomes if outcome.changed)
        for outcome in outcomes:
            head, _, tail = outcome.path.partition(" (")
            label = catalog.preset_label(head) + (f" ({tail}" if tail else "")
            self.batch_results.addItem(f"{label}: {outcome.outcome}")
        self.set_status(f"{what}: {changed} of {len(outcomes)} changed (experimental, untested in game).")

    def _choose_copy_source(self) -> None:
        if self.library is None or self.current_file is None or self.current_file.kind != "prefab":
            self.set_status("Select the preset to copy values into first.", error=True)
            return
        choices = [item.label for item in self.library.presets if item.path != self.current_path]
        paths = [item.path for item in self.library.presets if item.path != self.current_path]
        label, ok = QInputDialog.getItem(self, "Copy Values from Another Preset",
                                         f"Copy values into {self.current_file.label} from:", choices, 0, False)
        if ok and label in choices:
            self.copy_from(paths[choices.index(label)])

    def copy_from(self, source: str):
        if self.library is None or not self.current_path:
            return ()
        outcomes = copy_preset_values(self.library, self.edits, source, self.current_path,
                                      override=self.batch_override())
        self._show_outcomes(tuple(outcome.__class__(f"{self.current_path} ({outcome.path})", outcome.outcome)
                                  for outcome in outcomes), f"Values from {catalog.preset_label(source)}")
        self._edits_touched()
        return outcomes

    # --- textures ------------------------------------------------------------------------

    def _fill_textures(self) -> None:
        if self.library is None:
            return
        users: dict[str, list[str]] = {}
        for item in self.library.files.values():
            paths = [texture.path for texture in item.prefab.textures] if item.prefab is not None else [
                value.text for value in (item.xml.values if item.xml is not None else ()) if value.kind == "path"]
            for path in paths:
                users.setdefault(catalog.normalize(path), []).append(item.label)
        self.texture_table.setRowCount(len(catalog.LINKED_TEXTURES))
        for index, path in enumerate(catalog.LINKED_TEXTURES):
            found = path in self.library.textures
            cells = (path + ("" if found else "  (not in this game)"),
                     ", ".join(sorted(set(users.get(path, ()))))[:200] or "—")
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setData(PATH_ROLE, path)
                self.texture_table.setItem(index, column, cell)
        self.particle_list.clear()
        for path in self.library.particles:
            self.particle_list.addItem(path)

    def _selected_texture(self) -> str:
        row = self.texture_table.currentRow()
        cell = self.texture_table.item(row, 0) if row >= 0 else None
        return cell.data(PATH_ROLE) if cell is not None else ""

    def _edit_texture(self) -> None:
        path = self._selected_texture()
        if path and self.actions.open_texture is not None:
            self.actions.open_texture(path)

    def _fill_paths(self) -> None:
        item = self.current_file
        rows = []
        if item is not None:
            own = self.edits.of(item.path)["textures"]
            if item.prefab is not None:
                rows = [(texture.key, own.get(texture.key, texture.path), texture.path) for texture in item.prefab.textures]
            elif item.xml is not None:
                rows = [(value.key, own.get(value.key, value.text), value.text)
                        for value in item.xml.values if value.kind == "path"]
        self.path_table.setRowCount(len(rows))
        for index, (key, path, shipped) in enumerate(rows):
            for column, text in enumerate((key.removeprefix("texture:"), path, shipped)):
                cell = QTableWidgetItem(text)
                cell.setData(KEY_ROLE, key)
                self.path_table.setItem(index, column, cell)

    def _selected_slot(self) -> str:
        row = self.path_table.currentRow()
        cell = self.path_table.item(row, 0) if row >= 0 else None
        return cell.data(KEY_ROLE) if cell is not None else ""

    def _swap_path(self) -> None:
        key = self._selected_slot()
        if not key or self.current_file is None:
            self.set_status("Select a texture slot of the preset first.", error=True)
            return
        current = self.edits.of(self.current_path)["textures"].get(key, "")
        text, ok = QInputDialog.getText(self, "Swap Texture Path", f"New .dds path for {key}:", text=current)
        if ok:
            self.swap_texture(self.current_path, key, text)

    def swap_texture(self, path: str, key: str, new_path: str) -> bool:
        text = str(new_path or "").replace("\\", "/").strip()
        if text and not text.lower().endswith(".dds"):
            self.set_status("A texture path ends in .dds.", error=True)
            return False
        if self.library is not None and text and catalog.normalize(text) not in self.library.textures:
            self.set_status(f"{text} is not one of the linked textures this studio found; it is used as typed.")
        self.edits.set_texture(path, key, text or None)
        self._edits_touched()
        return True

    def _reset_path(self) -> None:
        key = self._selected_slot()
        if key and self.current_path:
            self.edits.set_texture(self.current_path, key, None)
            self._edits_touched()

    def _show_particle(self) -> None:
        item = self.particle_list.currentItem()
        if item is not None and self.actions.browse is not None:
            self.actions.browse(item.text())

    # --- recipes, drafts and export --------------------------------------------------------

    def recipe_text(self) -> str:
        return recipe_to_json(self.edits, self.library)

    def import_recipe_text(self, text: str) -> tuple[str, ...]:
        edits, warnings = recipe_from_json(text, self.library)
        self.edits = edits
        self._edits_touched()
        self.set_status("Recipe imported." + (" " + " ".join(warnings) if warnings else ""),
                        error=bool(warnings))
        return warnings

    def _choose_recipe(self) -> None:
        chosen, _filter = QFileDialog.getOpenFileName(self, "Import Recipe", "", "Atmosphere recipes (*.json)")
        if not chosen:
            return
        try:
            self.import_recipe_text(Path(chosen).read_text(encoding="utf-8"))
        except (OSError, AtmosphereError) as exc:
            QMessageBox.warning(self, "Import Recipe", str(exc))

    def _save_recipe(self) -> None:
        chosen, _filter = QFileDialog.getSaveFileName(self, "Export Recipe", "atmosphere_recipe.json",
                                                      "Atmosphere recipes (*.json)")
        if not chosen:
            return
        from cdmw.core.atomic_file import atomic_write_text

        try:
            atomic_write_text(Path(chosen), self.recipe_text())
        except OSError as exc:
            QMessageBox.warning(self, "Export Recipe", str(exc))
            return
        self.set_status(f"Recipe saved: {chosen}")

    def _schedule_draft(self) -> None:
        if self.actions.draft_path is None:
            return
        self._pending_draft = self.edits.copy()
        self._draft_timer.start()

    def _save_draft_now(self) -> None:
        if self._pending_draft is None or self.actions.draft_path is None:
            return
        edits, self._pending_draft = self._pending_draft, None
        self._draft_pool.start(_DraftJob(edits, Path(self.actions.draft_path), self._draft_signals))

    def flush_draft(self, msecs: int = 2000) -> bool:
        """Write any pending draft now and wait for it (for closing and for tests)."""
        if self._draft_timer.isActive():
            self._draft_timer.stop()
            self._save_draft_now()
        return self._draft_pool.waitForDone(msecs)

    def _draft_saved(self, error: str) -> None:
        if error:
            self.set_status(f"The unsaved edits could not be kept as a draft: {error}", error=True)

    def _offer_draft(self) -> None:
        if self.actions.draft_path is None or not self.edits.is_empty:
            return
        from cdmw.services.atmosphere_service import load_draft

        draft = load_draft(self.actions.draft_path)
        if draft is None:
            return
        self._draft = draft
        self.draft_label.setText(f"Unsaved Atmosphere & Weather edits from an earlier session were found "
                                 f"({draft.count()} change(s)).")
        self.draft_banner.show()

    def recover_draft(self) -> None:
        if self._draft is None:
            return
        self.edits, self._draft = self._draft, None
        self.draft_banner.hide()
        self._edits_touched(save=False)
        self.set_status("Unsaved edits recovered.")

    def discard_draft(self) -> None:
        self._draft = None
        self.draft_banner.hide()
        if self.actions.draft_path is not None:
            try:
                Path(self.actions.draft_path).unlink()
            except OSError:
                pass

    def _discard_all(self) -> None:
        if self.edits.is_empty:
            return
        answer = QMessageBox.question(self, "Discard All Edits", "Discard every Atmosphere & Weather edit?")
        if answer == QMessageBox.StandardButton.Yes:
            self.edits = AtmosphereEdits()
            self._edits_touched()

    def _export(self) -> None:
        if self.edits.is_empty:
            self.set_status("Nothing is edited yet.", error=True)
            return
        if self.actions.export is not None:
            self.actions.export(self.edits.copy())

    def _project_edits(self):
        """The edits for Add to Active Project: (component name, prepare on the worker)."""

        from cdmw.services.studio_project_components import atmosphere_component

        if self.edits.is_empty:
            raise ValueError("Nothing is edited yet.")
        edits = self.edits.copy()
        return "Atmosphere edits", lambda _stop, _title: atmosphere_component(edits)

    def shutdown(self) -> None:
        self.flush_draft()
        self.preview.shutdown()
        self.project_action.request_shutdown()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt
        self.shutdown()
        super().closeEvent(event)


__all__ = ["AtmosphereActions", "AtmospherePage", "EXPERIMENTAL"]
