"""Guided recipe presets with explicit ingredient, requirement and output editing."""
from dataclasses import replace
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.new_item.authoring import RecipeInput, RecipeOutput, RecipeOverride
from cdmw.ui.new_item.choice_model import set_choice_rows
from cdmw.services.new_item_panel_search import item_label, recipe_choices


class RecipeEditor(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller, self.index, self._syncing = controller, None, False
        self._recipe_errors: dict[int, str] = {}
        self._wanted: int | None = None
        self._lookup = controller.create_lookup_lane()
        self._lookup.completed.connect(self._choices_ready)
        self._lookup.failed.connect(self._choices_failed)
        self._tool_lookup = controller.create_lookup_lane()
        self._tool_lookup.completed.connect(self._tools_ready)
        self._tool_lookup.failed.connect(self._choices_failed)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.load = QPushButton("Load recipes and rewards")
        self.load.clicked.connect(lambda: controller.start_authoring_index("acquisition"))
        row.addWidget(self.load)
        self.inherited = QCheckBox("Template recipes only")
        self.inherited.setChecked(True)
        self.inherited.toggled.connect(self._choices)
        row.addWidget(self.inherited)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a crafting or enhancement recipe")
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(150)
        timer.timeout.connect(self._choices)
        self.search.textChanged.connect(lambda: timer.start())
        row.addWidget(self.search, 1)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.recipe = QComboBox()
        self.recipe.setMinimumContentsLength(20)
        self.recipe.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.recipe.currentIndexChanged.connect(self._show_recipe)
        row.addWidget(self.recipe, 1)
        self.customize = QCheckBox("Customize this recipe")
        self.customize.toggled.connect(self._toggle)
        row.addWidget(self.customize)
        layout.addLayout(row)
        form = QFormLayout()
        self.tool = QComboBox()
        self.tool.currentIndexChanged.connect(self._commit)
        form.addRow("Required tool:", self.tool)
        self.knowledge = QLineEdit()
        self.knowledge.setPlaceholderText("Knowledge key; 0 removes the requirement")
        self.knowledge.textChanged.connect(self._commit)
        form.addRow("Knowledge:", self.knowledge)
        self.requirements = QLabel()
        self.requirements.setWordWrap(True)
        form.addRow("Conditions:", self.requirements)
        layout.addLayout(form)
        tabs = QTabWidget()
        inputs = QWidget()
        input_layout = QVBoxLayout(inputs)
        self.inputs = QTableWidget(0, 5)
        self.inputs.setProperty("fitRows", True)  # The buttons stand right under the rows.
        self.inputs.setHorizontalHeaderLabels(["Kind", "Item / group key", "Quantity", "Level", "Coupon amount"])
        self.inputs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.inputs.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.inputs.cellChanged.connect(self._commit)
        self.inputs.setToolTip("Item key 0 means the new item. Ingredient costs are separate from purchase prices.")
        input_layout.addWidget(self.inputs, 1)
        row = QHBoxLayout()
        self.add = QPushButton("Add ingredient")
        self.add.clicked.connect(self._add)
        row.addWidget(self.add)
        self.remove = QPushButton("Remove ingredient")
        self.remove.clicked.connect(self._remove)
        row.addWidget(self.remove)
        row.addStretch(1)
        input_layout.addLayout(row)
        tabs.addTab(inputs, "Ingredients")
        self.outputs = QTableWidget(0, 4)
        self.outputs.setProperty("fitRows", True)
        self.outputs.setHorizontalHeaderLabels(["Produce new item", "Minimum", "Maximum", "Result level"])
        self.outputs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.outputs.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.outputs.cellChanged.connect(self._commit)
        tabs.addTab(self.outputs, "Outputs")
        layout.addWidget(tabs, 1)
        row = QHBoxLayout()
        self.reset = QPushButton("Inherit all recipes")
        self.reset.clicked.connect(lambda: self._reset(None))
        row.addWidget(self.reset)
        self.clear = QPushButton("Clear recipe connections")
        self.clear.clicked.connect(lambda: self._reset(()))
        row.addWidget(self.clear)
        row.addStretch(1)
        layout.addLayout(row)
        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        controller.authoring_index_ready.connect(self._ready)
        controller.authoring_index_failed.connect(self._failed)
        controller.snapshot_ready.connect(self._snapshot)
        controller.template_changed.connect(self._choices)
        controller.busy_changed.connect(lambda busy: self.load.setEnabled(not busy))
        self._show_recipe()

    def _sync_recipe_errors(self) -> None:
        errors = self.controller.draft.authoring_errors
        if self._recipe_errors:
            errors["recipes"] = next(reversed(self._recipe_errors.values()))
        else:
            errors.pop("recipes", None)

    def _snapshot(self):
        self._tool_lookup.cancel()
        self.index = None
        self._recipe_errors.clear()
        self._sync_recipe_errors()
        self._choices()

    def _ready(self, kind, index):
        if kind == "acquisition":
            self.index = index
            def prepare_tools(stop):
                rows = []
                for position, (key, name) in enumerate(index.tools.items()):
                    if position % 128 == 0:
                        raise_if_cancelled(stop)
                    rows.append((name, key))
                return tuple(rows)
            self._tool_lookup.request(id(index), prepare_tools)
            self._choices()

    def _tools_ready(self, key, rows):
        if key != id(self.index):
            return
        self._syncing = True
        set_choice_rows(self.tool, rows)
        self._syncing = False
        self._show_recipe()

    def _failed(self, kind, message):
        if kind == "acquisition":
            self.state.setText(message)

    def _choices(self):
        old, self._wanted = self._wanted or self.recipe.currentData(), None
        snapshot, index, key = self.controller.snapshot, self.index, self.controller.draft.template_key
        if getattr(self, "_last_template_key", object()) != key:
            self._last_template_key = key
            self._recipe_errors.clear()
        inherited, query = self.inherited.isChecked(), self.search.text()
        def match_recipes(stop):
            rows = recipe_choices(snapshot, index, key, inherited, query, stop)
            selected = next((i for i, (_, value) in enumerate(rows) if value == old), 0)
            return rows, selected
        self._lookup.request((id(snapshot), id(index), key), match_recipes)

    def _choices_failed(self, _key, message):
        self.state.setText(message)

    def _choices_ready(self, request, result):
        if request != (id(self.controller.snapshot), id(self.index), self.controller.draft.template_key):
            return
        rows, selected = result
        self.recipe.blockSignals(True)
        set_choice_rows(self.recipe, rows, selected)
        self.recipe.blockSignals(False)
        self._show_recipe()

    def _source(self):
        return self.index.recipes.get(self.recipe.currentData()) if self.index else None

    def _show_recipe(self):
        self._syncing = True
        source = self._source()
        edit = next((r for r in self.controller.draft.recipes or () if r.recipe_key == self.recipe.currentData()), None)
        supported = (source is not None and all(key in self.index.rewards for key in source.reward_keys + source.additional_reward_keys)
                     and not any(i.character_key or i.gimmick_key for i in source.ingredients))
        self.customize.setEnabled(supported)
        self.customize.setChecked(edit is not None)
        self.inputs.setRowCount(0)
        self.outputs.setRowCount(0)
        if supported:
            self.tool.setCurrentIndex(self.tool.findData(source.tool_key if edit is None or edit.tool_key is None else edit.tool_key))
            knowledge = source.knowledge_key if edit is None or edit.knowledge_key is None else edit.knowledge_key
            self.knowledge.setText(str(knowledge))
            self._show_knowledge(knowledge)
            self.requirements.setToolTip(f"Elemental status references: {', '.join(str(value.key) for value in source.elemental_statuses) or '—'}\n"
                f"Consume type: {source.consume_type} · flags: {source.flags.hex(' ')}\n"
                "Condition and elemental-material arrays are empty. Source requirements and presentation are preserved.")
            inherited = self._inherited_inputs(source)
            values = inherited if edit is None or edit.inputs is None else edit.inputs
            for value in values:
                self._input_row(value)
            edits = {} if edit is None or edit.outputs is None else {(v.reward_index,v.entry_index):v for v in edit.outputs}
            for ri, key in enumerate(source.reward_keys + source.additional_reward_keys):
                for ei, product in enumerate(self.index.rewards[key].entries):
                    row = self.outputs.rowCount()
                    self.outputs.insertRow(row)
                    selected = edits.get((ri,ei))
                    label = item_label(self.controller.snapshot, product.item_key)
                    item = QTableWidgetItem(label)
                    item.setFlags((item.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsEditable)
                    item.setData(Qt.UserRole, (ri,ei))
                    item.setToolTip(f"Reward {key} · {'additional' if ri >= len(source.reward_keys) else 'primary'}\n"
                        f"Weight: {product.weight} · sub-weight: {product.sub_weight}\n"
                        f"Condition references: {product.condition_references}")
                    checked = selected is not None or ((edit is None or edit.outputs is None) and product.item_key == self.controller.draft.template_key)
                    item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                    self.outputs.setItem(row,0,item)
                    self.outputs.setItem(row,1,QTableWidgetItem(str(product.minimum if selected is None else selected.quantity)))
                    maximum = product.maximum if selected is None else (selected.quantity if selected.maximum is None else selected.maximum)
                    self.outputs.setItem(row,2,QTableWidgetItem(str(maximum)))
                    self.outputs.setItem(row,3,QTableWidgetItem(str(product.enhancement if selected is None else selected.enhancement)))
            self.state.setText("Owned copies are created when this recipe is customized.")
        else:
            self.knowledge.clear()
            self.requirements.clear()
            reason = self.index.unsupported["multichangeinfo"].get(self.recipe.currentData(), "Unsupported ingredient or output layout") if self.index else "Load the optional recipe index."
            self.state.setText(reason)
        enabled = supported and edit is not None
        for widget in (self.inputs,self.outputs,self.tool,self.knowledge,self.add,self.remove):
            widget.setEnabled(enabled)
        self._resize_tables()
        self._syncing = False

    def _show_knowledge(self, knowledge):
        self.requirements.setText(self.index.knowledge.get(knowledge, "No knowledge requirement") if knowledge else "No knowledge requirement")

    def show_draft(self):
        """List the recipes again and open one the draft changes, if it has any."""

        draft = self.controller.draft
        self._wanted = next((edit.recipe_key for edit in draft.recipes or ()), None)
        self._choices()

    def _resize_tables(self):
        self.inputs.resizeRowsToContents()
        self.outputs.resizeRowsToContents()

    def _input_row(self, value):
        row = self.inputs.rowCount()
        self.inputs.insertRow(row)
        for column, text in enumerate((value.kind,value.key,value.quantity,value.enhancement,value.coupon_quantity)):
            item = QTableWidgetItem(str(text))
            if column == 1:
                self._name_input(item, value)
            self.inputs.setItem(row,column,item)

    def _name_input(self, item, value):
        if self.controller.snapshot is None:
            return
        if value.kind == "group":
            name = next((group.name for group in self.controller.snapshot.item_groups if group.key == value.key), str(value.key))
        else:
            name = item_label(self.controller.snapshot, value.key) if value.key else "New item"
        item.setToolTip(name)

    def _read_input(self, row):
        """One ingredient as typed, or the reason it cannot be used."""

        kind, *cells = (self.inputs.item(row, column).text().strip() for column in range(5))
        try:
            key, quantity, level, coupon = (int(cell) for cell in cells)
        except ValueError:
            raise ValueError(f"Ingredient {row + 1}: every number has to be a whole number.") from None
        value = RecipeInput(key, quantity, level, kind, coupon)
        if kind not in ("item", "group"):
            raise ValueError(f"Ingredient {row + 1}: the kind is item or group.")
        if quantity < 1 or key < 0 or not 0 <= level <= 65535 or coupon < 0:
            raise ValueError(f"Ingredient {row + 1}: the quantity starts at 1 and no number can be negative.")
        return value

    def _read_output(self, row):
        """One ticked output as typed, or the reason it cannot be used."""

        ri, ei = self.outputs.item(row, 0).data(Qt.UserRole)
        try:
            minimum, maximum, level = (int(self.outputs.item(row, column).text().strip()) for column in (1, 2, 3))
        except ValueError:
            raise ValueError(f"Output {row + 1}: every number has to be a whole number.") from None
        if not 1 <= minimum <= maximum <= 0xffffffffffffffff:
            raise ValueError(f"Output {row + 1}: the minimum starts at 1 and the maximum cannot be lower.")
        if not -1 <= level <= 32767:
            raise ValueError(f"Output {row + 1}: the result level goes from -1 to 32767.")
        return RecipeOutput(ri, ei, minimum, level, maximum)

    def _read_knowledge(self):
        text = self.knowledge.text().strip()
        if not text:
            return 0  # an emptied field asks for nothing, as 0 does
        if not text.isdigit() or (int(text) and int(text) not in self.index.knowledge):
            raise ValueError("There is no knowledge with this key; 0 removes the requirement.")
        return int(text)

    def _inherited_inputs(self, source):
        # Zero-filled alternative-material placeholders are not ingredients.
        items = tuple(RecipeInput(0 if i.item_key == self.controller.draft.template_key else i.item_key,
            i.quantity, i.enhancement, "item", i.coupon_quantity) for i in source.ingredients
            if i.item_key or i.quantity or i.coupon_quantity)
        return items + tuple(RecipeInput(i.group_key, i.quantity, i.enhancement, "group") for i in source.group_ingredients)

    def _toggle(self, checked):
        if self._syncing:
            return
        if checked:
            draft = self.controller.draft
            # Keep the controls editable while an unrelated crafting preset is
            # waiting for the user to choose which output becomes the new item.
            draft.recipes = tuple(value for value in draft.recipes or () if value.recipe_key != self.recipe.currentData()) + (RecipeOverride(self.recipe.currentData()),)
            self._show_recipe()
            self._commit()
        else:
            draft = self.controller.draft
            key = self.recipe.currentData()
            draft.recipes = tuple(value for value in draft.recipes or () if value.recipe_key != key) or None
            if key is not None:
                self._recipe_errors.pop(int(key), None)
            self._sync_recipe_errors()
            self.controller.invalidate_plan()
            self._show_recipe()

    def _commit(self, *_):
        if self._syncing or not self.customize.isChecked() or self._source() is None:
            return
        draft = self.controller.draft
        try:
            inputs = []
            for row in range(self.inputs.rowCount()):
                value = self._read_input(row)
                self._syncing = True
                self._name_input(self.inputs.item(row, 1), value)
                self._syncing = False
                inputs.append(value)
            outputs = []
            for row in range(self.outputs.rowCount()):
                if self.outputs.item(row,0).checkState() == Qt.Checked:
                    outputs.append(self._read_output(row))
            if not outputs:
                raise ValueError("Select an output that produces the new item")
            knowledge = self._read_knowledge()
            self._show_knowledge(knowledge)
            source = self._source()
            inherited_outputs = tuple(RecipeOutput(ri, ei, product.minimum, product.enhancement, product.maximum)
                for ri, key in enumerate(source.reward_keys + source.additional_reward_keys)
                for ei, product in enumerate(self.index.rewards[key].entries) if product.item_key == draft.template_key)
            recipe_key = int(self.recipe.currentData())
            edit = RecipeOverride(recipe_key,
                None if tuple(inputs) == self._inherited_inputs(source) else tuple(inputs),
                None if self.tool.currentData() == source.tool_key else self.tool.currentData(),
                None if knowledge == source.knowledge_key else knowledge,
                None if tuple(outputs) == inherited_outputs else tuple(outputs))
            draft.recipes = tuple(value for value in draft.recipes or () if value.recipe_key != edit.recipe_key) + (edit,)
            self._recipe_errors.pop(recipe_key, None)
            self._sync_recipe_errors()
            self.state.setText("Customized recipe · shared source preserved")
        except (ValueError,AttributeError) as exc:
            key = self.recipe.currentData()
            if key is not None:
                self._recipe_errors[int(key)] = str(exc)
            else:
                draft.authoring_errors["recipes"] = str(exc)
            self._sync_recipe_errors()
            self.state.setText(str(exc))
        self.controller.invalidate_plan()

    def _add(self):
        self._syncing = True
        self._input_row(RecipeInput(1,1))
        self._syncing = False
        self._resize_tables()
        self._commit()

    def _remove(self):
        if self.inputs.currentRow() >= 0:
            self.inputs.removeRow(self.inputs.currentRow())
            self._resize_tables()
            self._commit()

    def _reset(self, value):
        self.controller.draft.recipes = value
        self._recipe_errors.clear()
        self._sync_recipe_errors()
        self.controller.invalidate_plan()
        self._show_recipe()
