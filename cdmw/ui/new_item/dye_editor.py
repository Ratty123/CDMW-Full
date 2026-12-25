"""Explicit dye presets and RGB channel-to-slot bindings for the current variant."""
from PySide6.QtWidgets import (
    QComboBox,QFileDialog,QFormLayout,QGroupBox,QHBoxLayout,QLabel,QLineEdit,
    QListWidget,QPushButton,QSpinBox,QVBoxLayout,QWidget,
)
from cdmw.domain.new_item.authoring import DyeAssignment


class DyeEditor(QGroupBox):
    def __init__(self,controller,panel):
        super().__init__("Dye assignments",panel)
        self.controller,self.panel,self.index = controller,panel,None
        self._context = None
        self.setCheckable(True)
        self.setChecked(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 0, 4, 0)
        self.contents = QWidget()
        outer.addWidget(self.contents)
        layout = QVBoxLayout(self.contents)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        self.contents.setVisible(False)
        self.toggled.connect(self.contents.setVisible)
        self.toggled.connect(lambda checked:self._set(None if checked else ()))
        self.load = QPushButton("Load dye presets")
        self.load.clicked.connect(lambda:controller.start_authoring_index("dyes"))
        from PySide6.QtCore import Qt
        layout.addWidget(self.load,0,Qt.AlignmentFlag.AlignLeft)
        form = QFormLayout()
        form.setHorizontalSpacing(6)
        form.setVerticalSpacing(4)
        self.source = QComboBox()
        self.source.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.source.setMinimumContentsLength(10)
        self.source.currentIndexChanged.connect(self._preset)
        form.addRow("Template part:",self.source)
        self.target = QComboBox()
        self.target.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.target.setMinimumContentsLength(10)
        self.target.setEditable(True)
        # Typed text is never added as if it were an exported name.
        self.target.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.target.setToolTip("Use the exact exported submesh name. Names are never matched approximately.")
        form.addRow("Target part:",self.target)
        row = QHBoxLayout()
        self.slots = tuple(QSpinBox() for _ in range(3))
        for channel,box in zip("RGB",self.slots):
            box.setRange(-1,11)
            box.setSpecialValueText("None")
            row.addWidget(QLabel(channel))
            row.addWidget(box)
        form.addRow(row)
        self.mask = QLineEdit()
        self.mask.setPlaceholderText("Optional RGB mask DDS for this part's UVs")
        button = QPushButton("DDS…")
        button.clicked.connect(self._mask)
        row = QHBoxLayout()
        row.addWidget(self.mask,1)
        row.addWidget(button)
        form.addRow("Mask:",row)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.add = QPushButton("Set mapping")
        self.add.clicked.connect(self._add)
        row.addWidget(self.add)
        self.remove = QPushButton("Remove mapping")
        self.remove.clicked.connect(self._remove)
        row.addWidget(self.remove)
        layout.addLayout(row)
        self.mappings = QListWidget()
        self.mappings.setMaximumHeight(64)
        layout.addWidget(self.mappings)
        row = QHBoxLayout()
        self.inherit = QPushButton("Inherit template dyes")
        self.inherit.clicked.connect(lambda:self._set(None))
        row.addWidget(self.inherit)
        self.clear = QPushButton("Clear dyes")
        self.clear.clicked.connect(lambda:self._set(()))
        row.addWidget(self.clear)
        layout.addLayout(row)
        self.preview = QPushButton("Preview dye material")
        self.preview.setCheckable(True)
        self.preview.toggled.connect(lambda _checked:panel.refresh_preview())
        layout.addWidget(self.preview)
        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        # Exact exported submesh names only (exact_pac safety): the match is shown and
        # Set mapping waits for one.
        self.target_status = QLabel()
        self.target_status.setObjectName("new_item_dye_target_status")
        self.target_status.setWordWrap(True)
        layout.insertWidget(layout.indexOf(self.mappings), self.target_status)
        self.target.currentTextChanged.connect(self._validate_target)
        from cdmw.ui.new_item.appearance_studio import PAINT_DYE_HINT, DyeTestStudio

        # Test dyes are a viewport aid, usable without customizing assignments: outside
        # the folding contents, and kept enabled when this checkable group is off.
        self.test_dyes = DyeTestStudio(lambda: getattr(getattr(panel, "preview", None), "host", None), self)
        self.layout().addWidget(self.test_dyes)
        self.test_dyes.setEnabled(True)
        self.toggled.connect(lambda _checked: self.test_dyes.setEnabled(True))
        self.test_dyes.paint_requested.connect(lambda: self._handoff(PAINT_DYE_HINT))
        from cdmw.ui.new_item.authoring_autoload import authoring_autoloader

        self.autoloader = authoring_autoloader(controller)
        self.autoloader.bind_retry_button("dyes", self.load)
        # The test dyes show the game's palettes, which come with the dye index.
        self.test_dyes.palette_wanted.connect(lambda: self.autoloader.want("step3-dye-palette", ("dyes",)))
        self.test_dyes.palette_released.connect(lambda: self.autoloader.release("step3-dye-palette"))
        # Opening the dye assignments loads the presets off-thread; no Load click.
        self.toggled.connect(self._autoload)
        layout.addStretch(1)
        controller.authoring_index_ready.connect(self._ready)
        controller.authoring_index_failed.connect(self._failed)
        controller.snapshot_ready.connect(self._snapshot)
        controller.template_changed.connect(self.refresh)
        controller.variant_changed.connect(self.refresh)
        controller.model_import_changed.connect(self.refresh)
        controller.model_changed.connect(self.refresh)
        controller.busy_changed.connect(lambda busy:self.load.setEnabled(not busy))
        self.refresh()

    def _row(self):
        identity = self.controller.current_variant_identity()
        return self.index.rows.get(identity[1]) if self.index and identity else None

    def _values(self):
        identity = self.controller.current_variant_identity()
        state = self.controller._variant_states.get(identity)
        return state.appearance.dyes if state else ()

    def exported_names(self):
        return tuple(self.target.itemText(i) for i in range(self.target.count()))

    def _validate_target(self, *_args):
        from cdmw.domain.new_item.appearance import dye_target_status

        ok, message = dye_target_status(self.target.currentText(), self.exported_names())
        self.target_status.setText(message)
        self.add.setEnabled(ok)
        return ok

    def _autoload(self, checked):
        if checked:
            self.autoloader.want("step3-dyes", ("dyes",))
        else:
            self.autoloader.release("step3-dyes")

    def _handoff(self, hint):
        self.controller.status_message.emit(hint, False)
        signal = getattr(self.panel, "part_editor_open_requested", None)
        if signal is not None:
            signal.emit()

    def _ready(self,kind,index):
        if kind=="dyes":
            self.index=index
            from cdmw.domain.new_item.appearance import dye_color_groups
            self.test_dyes.set_color_groups(dye_color_groups(index))
            self.refresh()

    def _failed(self,kind,message):
        if kind=="dyes":
            self.state.setText(message)

    def _snapshot(self):
        from cdmw.domain.new_item.appearance import dye_color_groups

        self.index = None
        self.test_dyes.set_color_groups(dye_color_groups(None))
        self.refresh()

    def refresh(self,*_):
        identity = self.controller.current_variant_identity()
        state = self.controller._variant_states.get(identity)
        context = (identity,id(state.source) if state and state.source is not None
                   else id(state.result) if state else None)
        values = self._values()
        enabled = values != ()
        self.blockSignals(True)
        self.setChecked(enabled)
        self.blockSignals(False)
        self.test_dyes.setEnabled(True)
        self.contents.setVisible(enabled)
        if context != self._context:
            self.mask.clear()
            chosen = None
        else:
            # Setting or removing one mapping leaves the part being worked on selected.
            chosen = (self.source.currentData(), self.target.currentText(), tuple(box.value() for box in self.slots))
        if context != self._context or not enabled:
            self.preview.blockSignals(True)
            self.preview.setChecked(False)
            self.preview.blockSignals(False)
        self._context = context
        row = self._row()
        self.source.clear()
        self.target.clear()
        if row:
            for part in row.submeshes:
                self.source.addItem(part.name,part.name)
                self.target.addItem(part.name)
            result = self.controller.model_result
            # Read the applied builder's small in-memory material document. Its
            # exact exported names are authoritative, unlike preview labels.
            payloads = dict(getattr(result,"side_files",{}) or {})
            for supplemental in getattr(result,"supplemental_file_specs",()) or ():
                data = getattr(supplemental,"payload_data",b"")
                if data:
                    payloads[str(supplemental.target_path)] = data
            from cdmw.services.new_item_dyes import material_dye_bindings
            names = set()
            for path,data in payloads.items():
                if str(path).casefold().endswith(".pac_xml") and isinstance(data,bytes):
                    try:
                        names.update(name for _index,name in material_dye_bindings(data))
                    except ValueError:
                        continue
            for name in sorted(names):
                if self.target.findText(name)<0:
                    self.target.addItem(name)
        if chosen is not None and (at := self.source.findData(chosen[0])) >= 0:
            self.source.setCurrentIndex(at)
            self._preset()
            self.target.setCurrentText(chosen[1])
            for box, value in zip(self.slots, chosen[2]):
                box.setValue(value)
        else:
            self._preset()
        self.mappings.clear()
        for value in values or ():
            self.mappings.addItem(f"{value.target_submesh} ← {value.source_submesh} · RGB {value.slots}")
        self._validate_target()
        if row is None:
            self.add.setEnabled(False)
        self.state.setText("Template assignments inherited." if values is None else f"{len(values)} explicit dye mapping(s).")

    def _preset(self):
        row=self._row()
        part=next((part for part in row.submeshes if part.name==self.source.currentData()),None) if row else None
        if part:
            self.target.setCurrentText(part.name)
            for box,value in zip(self.slots,part.slots):
                box.setValue(value)
            self.source.setToolTip(f"Materials: {', '.join(part.default.tags)}; property overrides: {len(part.overrides)}")

    def _mask(self):
        path,_=QFileDialog.getOpenFileName(self,"Choose a dye RGB mask",self.mask.text(),"DDS masks (*.dds)")
        if path:
            self.mask.setText(path)

    def _set(self,values):
        try:
            self.controller.set_variant_dyes(values)
            self.controller.draft.authoring_errors.pop("dyes",None)
            self.refresh()
            if self.preview.isChecked():
                self.panel.refresh_preview()
        except ValueError as exc:
            self.state.setText(str(exc))

    def _add(self):
        if self.source.currentData() is None or not self.target.currentText().strip() or not self._validate_target():
            return
        assignment=DyeAssignment(self.target.currentText().strip(),self.source.currentData(),tuple(box.value() for box in self.slots),self.mask.text().strip())
        values=self._values()
        if values is None:
            values=tuple(DyeAssignment(part.name,part.name,part.slots) for part in self._row().submeshes)
        self._set(tuple(value for value in values if value.target_submesh!=assignment.target_submesh)+(assignment,))

    def _remove(self):
        values=list(self._values() or ())
        at=self.mappings.currentRow()
        if 0<=at<len(values):
            values.pop(at)
            self._set(tuple(values))
