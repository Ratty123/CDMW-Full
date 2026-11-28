"""Friendly-first Event Inspector for `Moves & Animation > Event`.

Shows plain-English controls at the top (Timing start/end, contextual Speed/Guard/Parry/
Hitstop/CameraShake/Rotate/Socket/VFX/Wwise Sound controls, Copy-on-Edit scope, Duplicate/Delete,
and sound Audition), with unproven raw `float +N / int +N` fields folded inside an
expandable `Advanced / Raw fields` section.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .combat_tracks import field_edit, retime_edit

_WINDOW_KEYS = {"animationSpeedInfoArray": "speed", "justTimeFrameTagInfo": "parry", "defenceInfoArray": "defence"}
_NO_MIRROR = "Timing edits apply only to the current chart (use Set Speed to mirror speed ratios)."


class CombatInspectorMixin:
    """Friendly Event Inspector and bar editing. Mixed into `PlacementStudioWindow`."""

    def _build_combat_inspector_page(self) -> QWidget:
        from . import ui_kit as kit

        page = kit.InspectorPage()
        page.setObjectName("combatInspectorPage")
        page.add(self._build_combat_inspector())
        self._combat_inspector_page = page
        return page

    def _build_combat_inspector(self) -> QWidget:
        from . import ui_kit as kit
        from .layout_util import let_header_shrink

        panel = QWidget()
        panel.setObjectName("combatInspector")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        header_box = QWidget()
        header_layout = QVBoxLayout(header_box)
        header_layout.setContentsMargins(8, 4, 8, 2)
        header_layout.setSpacing(2)
        self._combat_title = QLabel("Select a bar on the timeline below to inspect or edit it.")
        self._combat_title.setObjectName("SectionTitle")
        self._combat_title.setWordWrap(True)
        header_layout.addWidget(self._combat_title)

        self._combat_shared = kit.AutoHideHint("")
        header_layout.addWidget(self._combat_shared)
        layout.addWidget(header_box)

        # ── Timing (Start / End) ────────────────────────────────────
        timing_form = kit.Form()
        self._combat_start_spin = QDoubleSpinBox()
        self._combat_start_spin.setRange(0.0, 3600.0)
        self._combat_start_spin.setDecimals(3)
        self._combat_start_spin.setSingleStep(0.01)
        self._combat_start_spin.setSuffix(" s")
        self._combat_start_spin.setKeyboardTracking(False)

        self._combat_end_spin = QDoubleSpinBox()
        self._combat_end_spin.setRange(0.0, 3600.0)
        self._combat_end_spin.setDecimals(3)
        self._combat_end_spin.setSingleStep(0.01)
        self._combat_end_spin.setSuffix(" s")
        self._combat_end_spin.setKeyboardTracking(False)

        self._combat_apply_timing_button = QPushButton("Apply timing")
        self._combat_apply_timing_button.clicked.connect(self._apply_combat_timing)
        timing_form.add("Start / End", kit.row(self._combat_start_spin, self._combat_end_spin,
                                               self._combat_apply_timing_button))
        timing_section = kit.Section("Timing", timing_form)
        timing_section.header.setToolTip(_NO_MIRROR + " Speed and timeline changes preview live in playback above.")
        layout.addWidget(timing_section)

        # ── Friendly contextual fields ──────────────────────────────
        friendly_widget = QWidget()
        self._combat_friendly_layout = QVBoxLayout(friendly_widget)
        self._combat_friendly_layout.setContentsMargins(0, 0, 0, 0)
        self._combat_friendly_layout.setSpacing(4)
        self._combat_friendly_widgets: list[QWidget] = []
        self._combat_friendly_apply_fn = None

        # Searchable Wwise Sound Picker (created once, shown for SoundEvent/VoiceSound/KillSound).
        self._combat_sound_picker = QWidget()
        sp_layout = QVBoxLayout(self._combat_sound_picker)
        sp_layout.setContentsMargins(0, 0, 0, 0)
        sp_layout.setSpacing(4)
        self._combat_sound_search = QLineEdit()
        self._combat_sound_search.setPlaceholderText("Search Wwise sound name…")
        self._combat_sound_search.setClearButtonEnabled(True)
        self._combat_sound_search.textChanged.connect(self._refresh_sound_picker_choices)
        self._combat_sound_combo = QComboBox()
        self._combat_sound_combo.setToolTip("Matching Wwise events from .pasound.")
        let_header_shrink(combos=(self._combat_sound_combo,))
        self._combat_sound_apply_button = QPushButton("Set sound")
        self._combat_sound_apply_button.clicked.connect(self._apply_selected_sound_picker)
        sp_layout.addWidget(self._combat_sound_search)
        sound_row = QHBoxLayout()
        sound_row.setContentsMargins(0, 0, 0, 0)
        sound_row.setSpacing(4)
        sound_row.addWidget(self._combat_sound_combo, 1)
        sound_row.addWidget(self._combat_sound_apply_button)
        sp_layout.addLayout(sound_row)
        self._combat_sound_picker.setVisible(False)
        self._combat_friendly_layout.addWidget(self._combat_sound_picker)

        self._combat_friendly_apply_button = QPushButton("Apply settings to Your mod")
        self._combat_friendly_apply_button.clicked.connect(self._apply_friendly_controls)
        self._combat_friendly_apply_button.setVisible(False)
        self._combat_friendly_layout.addWidget(kit.row(self._combat_friendly_apply_button, stretch=True))

        self._combat_friendly_box = kit.Section("Properties", friendly_widget)
        layout.addWidget(self._combat_friendly_box)

        # ── Scope & Structural / Audition Actions ───────────────────
        actions_box = QWidget()
        actions_col = QVBoxLayout(actions_box)
        actions_col.setContentsMargins(8, 2, 8, 2)
        actions_col.setSpacing(3)
        self._combat_only_this = QRadioButton("Only this move")
        self._combat_only_this.setChecked(True)
        self._combat_only_this.setToolTip("Creates an independent copy of this event for this move only.")
        self._combat_apply_all = QRadioButton("Apply to all")
        self._combat_apply_all.setToolTip("Edits the shared record so every move using it updates together.")
        group = QButtonGroup(panel)
        group.addButton(self._combat_only_this)
        group.addButton(self._combat_apply_all)
        actions_col.addWidget(kit.row(self._combat_only_this, self._combat_apply_all, stretch=True))

        self._combat_play_button = QPushButton("Play")
        self._combat_play_button.setToolTip("Play the sound this event starts (or chosen above).")
        self._combat_play_button.clicked.connect(self._play_inspector_sound)
        self._combat_duplicate_button = QPushButton("Duplicate")
        self._combat_duplicate_button.setToolTip("Add a copy of this event or window to the current move.")
        self._combat_duplicate_button.clicked.connect(lambda: self._structure_selected("duplicate"))
        self._combat_delete_button = QPushButton("Delete")
        self._combat_delete_button.setToolTip("Remove this event or window from the current move.")
        self._combat_delete_button.clicked.connect(lambda: self._structure_selected("delete"))
        actions_col.addWidget(kit.row(
            self._combat_play_button, self._combat_duplicate_button, self._combat_delete_button, stretch=True
        ))
        layout.addWidget(actions_box)

        # ── Advanced / Raw fields (collapsed by default) ────────────
        raw_widget = QWidget()
        raw_layout = QVBoxLayout(raw_widget)
        raw_layout.setContentsMargins(0, 0, 0, 0)
        raw_layout.setSpacing(4)
        self._combat_form = QFormLayout()
        raw_layout.addLayout(self._combat_form)
        self._combat_field_box = QComboBox()
        self._combat_field_box.setToolTip("Editable raw or typed fields for the selected timeline event.")
        self._combat_value_edit = QLineEdit()
        self._combat_value_edit.setPlaceholderText("Decimal number, text, or 0x... hex key")
        self._combat_form.addRow("Field", self._combat_field_box)
        self._combat_form.addRow("Value", self._combat_value_edit)
        self._combat_field_hint = QLabel("")
        self._combat_field_hint.setObjectName("HintLabel")
        self._combat_field_hint.setWordWrap(True)
        raw_layout.addWidget(self._combat_field_hint)
        self._combat_apply_button = QPushButton("Add to Your mod")
        self._combat_apply_button.clicked.connect(self._apply_combat_field)
        raw_layout.addWidget(kit.row(self._combat_apply_button, stretch=True))
        self._combat_field_box.currentIndexChanged.connect(self._on_combat_field_chosen)
        self._combat_raw_section = kit.Section("Advanced / Raw fields", raw_widget, expanded=False)
        layout.addWidget(self._combat_raw_section)

        self._combat_mirror = QLabel(_NO_MIRROR + " Speed and timeline changes preview live in playback above.")
        self._combat_mirror.setObjectName("HintLabel")
        self._combat_mirror.setWordWrap(True)
        self._combat_mirror.setVisible(False)
        layout.addWidget(self._combat_mirror)
        self._combat_status = kit.AutoHideHint("")
        status_holder = QWidget()
        status_layout = QVBoxLayout(status_holder)
        status_layout.setContentsMargins(8, 0, 8, 2)
        status_layout.setSpacing(0)
        status_layout.addWidget(self._combat_status)
        layout.addWidget(status_holder)
        self._audition_panel = None
        layout.addStretch(1)
        self._show_combat_bar(None)
        return panel

    def _clear_friendly_widgets(self) -> None:
        self._combat_friendly_apply_fn = None
        self._combat_friendly_apply_button.setVisible(False)
        self._combat_sound_picker.setVisible(False)
        for widget in self._combat_friendly_widgets:
            self._combat_friendly_layout.removeWidget(widget)
            widget.setParent(None)
            widget.deleteLater()
        self._combat_friendly_widgets.clear()

    def _rebuild_friendly_controls(self, bar) -> None:
        from . import ui_kit as kit
        from .layout_util import let_header_shrink

        self._clear_friendly_widgets()
        if bar is None:
            return

        def add_form(form, apply_fn) -> None:
            from PySide6.QtWidgets import QLayout

            if isinstance(form, QLayout):
                holder = QWidget()
                holder.setLayout(form)
            else:
                holder = form
            self._combat_friendly_layout.insertWidget(0, holder)
            self._combat_friendly_widgets.append(holder)
            self._combat_friendly_apply_fn = apply_fn
            self._combat_friendly_apply_button.setVisible(True)

        fields = dict(bar.fields)
        # 1. Sound events (searchable Wwise picker)
        if bar.is_sound:
            if bar.kind_name == "SoundEvent":
                search = self.__dict__.get("_combat_sound_search")
                if search is not None and search.text():
                    search.blockSignals(True)
                    search.clear()
                    search.blockSignals(False)
                self._combat_sound_picker.setVisible(True)
                self._refresh_sound_picker_choices()
            elif bar.kind_name == "VoiceSound":
                note = kit.hint("VoiceSound selects a switch group/switch per speaker; use Advanced / Raw fields for raw switch keys.")
                self._combat_friendly_layout.insertWidget(0, note)
                self._combat_friendly_widgets.append(note)
            return

        # 2. Speed window
        if bar.source == "animationSpeedInfoArray" and "speed.rate" in fields:
            form = kit.Form()
            spin = QDoubleSpinBox()
            spin.setRange(0.05, 100.0)
            spin.setSingleStep(0.05)
            spin.setDecimals(2)
            spin.setSuffix("x")
            spin.setValue(float(fields["speed.rate"]))
            form.add("Speed factor", spin)
            add_form(form, lambda: self._queue_combat_edits((field_edit(bar, "speed.rate", round(spin.value(), 4)),)))
            return

        # 3. Guard / Defence window
        if bar.source == "defenceInfoArray" and "defence.type" in fields:
            form = kit.Form()
            type_spin = QSpinBox()
            type_spin.setRange(0, 65535)
            type_spin.setValue(int(fields["defence.type"]))
            min_spin = QDoubleSpinBox()
            min_spin.setRange(-360.0, 360.0)
            min_spin.setDecimals(2)
            min_spin.setValue(float(fields.get("defence.angle_min", 0.0)))
            max_spin = QDoubleSpinBox()
            max_spin.setRange(-360.0, 360.0)
            max_spin.setDecimals(2)
            max_spin.setValue(float(fields.get("defence.angle_max", 0.0)))
            form.add("Guard type", type_spin)
            form.add("Angle min / max", kit.row(min_spin, max_spin))

            def apply_guard() -> None:
                self._queue_combat_edits((
                    field_edit(bar, "defence.type", int(type_spin.value())),
                    field_edit(bar, "defence.angle_min", float(min_spin.value())),
                    field_edit(bar, "defence.angle_max", float(max_spin.value())),
                ))

            add_form(form, apply_guard)
            return

        # 4. Reference-carrying events (Effect, ModelAttachmentSocket, Prefab, ShowPart, HidePart, Sequencer)
        refs = getattr(bar, "references", ()) or ()
        if refs:
            form = kit.Form()
            combos: list[tuple[str, QComboBox]] = []
            chart = getattr(self, "_combat_chart", None)
            for role, table_idx, current_val in refs:
                combo = QComboBox()
                combo.setEditable(True)
                let_header_shrink(combos=(combo,))
                values = list(chart.tables[table_idx].values) if (chart is not None and 0 <= table_idx < len(chart.tables)) else []
                if current_val and current_val not in values:
                    values.insert(0, current_val)
                combo.addItem("", "")
                for v in sorted(dict.fromkeys(values), key=str.casefold):
                    if v:
                        combo.addItem(v, v)
                combo.setCurrentText(str(current_val or ""))
                form.add(role.title(), combo)
                combos.append((role, combo))

            mode_combo = None
            blend_spin = None
            if bar.kind_name == "ModelAttachmentSocket":
                mode_combo = QComboBox()
                for val, label in ((0, "0 · Stow / In"), (1, "1 · Draw / Out"), (2, "2 · Explicit sockets")):
                    mode_combo.addItem(label, val)
                cur_mode = int(fields.get("mode", 0))
                idx = mode_combo.findData(cur_mode)
                if idx >= 0:
                    mode_combo.setCurrentIndex(idx)
                blend_spin = QDoubleSpinBox()
                blend_spin.setRange(0.0, 60.0)
                blend_spin.setDecimals(3)
                blend_spin.setSingleStep(0.02)
                blend_spin.setSuffix(" s")
                blend_spin.setValue(float(fields.get("blend time", 0.0)))
                form.add("Hand-off mode", mode_combo)
                form.add("Blend time", blend_spin)

            def apply_refs() -> None:
                to_all = self._combat_apply_all.isChecked()
                edits = [field_edit(bar, role, combo.currentText().strip(), apply_to_all=to_all) for role, combo in combos]
                if mode_combo is not None and blend_spin is not None:
                    edits.append(field_edit(bar, "mode", int(mode_combo.currentData()), apply_to_all=to_all))
                    edits.append(field_edit(bar, "blend time", float(blend_spin.value()), apply_to_all=to_all))
                self._queue_combat_edits(tuple(edits))

            add_form(form, apply_refs)
            return

        # 5. Hinted numeric combat events (TimeScale, CameraShake, Rotate)
        from cdmw.core.action_chart_binary import FRAME_EVENT_FIELD_HINTS

        hints = FRAME_EVENT_FIELD_HINTS.get(bar.kind, {})
        if hints:
            form = kit.Form()
            spins: list[tuple[str, QDoubleSpinBox, float]] = []
            for fname, label in hints.items():
                if fname not in fields:
                    continue
                spin = QDoubleSpinBox()
                spin.setRange(-1e9, 1e9)
                spin.setDecimals(3)
                spin.setSingleStep(0.05)
                spin.setValue(float(fields[fname]))
                form.add(label.capitalize(), spin)
                spins.append((fname, spin, float(spin.value())))
            if spins:
                note = kit.hint("Inferred field meanings (experimental — not proven in game).")
                self._combat_friendly_layout.insertWidget(0, note)
                self._combat_friendly_widgets.append(note)

                def apply_hinted() -> None:
                    to_all = self._combat_apply_all.isChecked()
                    changed_edits = tuple(
                        field_edit(bar, fname, float(spin.value()), apply_to_all=to_all)
                        for fname, spin, initial_val in spins
                        if abs(float(spin.value()) - initial_val) > 1e-6
                    )
                    if not changed_edits:
                        return
                    self._queue_combat_edits(changed_edits)

                add_form(form, apply_hinted)
                return

        # 6. Attack / IllusionEffect summary
        if bar.kind_name == "Attack" and "attack id" in fields:
            val = int(fields["attack id"])
            note = kit.hint(
                f"Attack ID: {val} (0x{val:08X}). Crimson Desert stores hit geometry outside .paac, so no hitbox shape is drawn."
            )
            self._combat_friendly_layout.insertWidget(0, note)
            self._combat_friendly_widgets.append(note)
        elif bar.kind_name == "IllusionEffect" and "illusion id" in fields:
            val = int(fields["illusion id"])
            note = kit.hint(f"Illusion ID: {val} (0x{val:08X}).")
            self._combat_friendly_layout.insertWidget(0, note)
            self._combat_friendly_widgets.append(note)

    def _sound_event_catalog(self) -> tuple[tuple[str, int], ...]:
        names = getattr(self, "_combat_names", None)
        if names is None:
            return ()
        cached = getattr(self, "_combat_sound_catalog_cache", None)
        if cached is not None and cached[0] is names:
            return cached[1]
        events_fn = getattr(names, "events", None)
        rows: list[tuple[str, int]] = []
        if callable(events_fn):
            seen: set[int] = set()
            for _root, event in events_fn():
                if event.key not in seen:
                    seen.add(event.key)
                    rows.append((event.name, int(event.key)))
            rows.sort(key=lambda item: item[0].casefold())
        catalog = tuple(rows)
        self._combat_sound_catalog_cache = (names, catalog)
        return catalog

    def _refresh_sound_picker_choices(self) -> None:
        combo = self.__dict__.get("_combat_sound_combo")
        search = self.__dict__.get("_combat_sound_search")
        if combo is None or search is None:
            return
        catalog = self._sound_event_catalog()
        needle = search.text().strip().lower()
        bar = self._combat_timeline.selected() if "_combat_timeline" in self.__dict__ else None
        combo.blockSignals(True)
        combo.clear()
        if not catalog:
            if bar is not None and bar.event_key:
                combo.addItem(bar.label or f"0x{bar.event_key:08X}", int(bar.event_key))
            else:
                combo.addItem("(Load CDMW archives to search Wwise sounds)", 0)
            combo.blockSignals(False)
            return
        matches = [(name, key) for name, key in catalog if not needle or needle in name.lower()]
        for name, key in matches[:120]:
            combo.addItem(name, key)
        if bar is not None and bar.event_key:
            idx = combo.findData(int(bar.event_key))
            if idx >= 0:
                combo.setCurrentIndex(idx)
            elif not needle:
                current_name = next((n for n, k in catalog if k == int(bar.event_key)), "")
                combo.insertItem(0, current_name or bar.label or f"0x{bar.event_key:08X}", int(bar.event_key))
                combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _apply_selected_sound_picker(self) -> None:
        bar = self._combat_timeline.selected() if "_combat_timeline" in self.__dict__ else None
        key = self._combat_sound_combo.currentData()
        if bar is None or not key:
            return
        target_field = "event key" if "event key" in dict(bar.fields) else ("switch key" if "switch key" in dict(bar.fields) else "")
        if not target_field:
            self._combat_say("This sound bar has no editable event key field.")
            return
        self._queue_combat_edits((
            field_edit(bar, target_field, int(key), apply_to_all=self._combat_apply_all.isChecked()),
        ))

    def _apply_friendly_controls(self) -> None:
        fn = getattr(self, "_combat_friendly_apply_fn", None)
        if callable(fn):
            fn()

    def _apply_combat_timing(self) -> None:
        bar = self._combat_timeline.selected() if "_combat_timeline" in self.__dict__ else None
        if bar is None or not bar.begin_field:
            return
        new_begin = float(self._combat_start_spin.value())
        if bar.instant or not bar.end_field:
            self._queue_combat_edits((retime_edit(bar, "begin", new_begin),))
            return
        new_end = float(self._combat_end_spin.value())
        if new_end < new_begin and bar.source != "defenceInfoArray":
            self._combat_say("End time cannot be earlier than start time.")
            return
        begin_changed = abs(new_begin - bar.begin) > 1e-6
        end_changed = abs(new_end - float(bar.end)) > 1e-6
        edits = []
        if begin_changed and end_changed:
            if new_begin > float(bar.end):
                edits = [
                    {"type": "value", "field": bar.end_field, "value": round(new_end, 4),
                     "animation": bar.animation, "item": bar.item},
                    {"type": "value", "field": bar.begin_field, "value": round(new_begin, 4),
                     "animation": bar.animation, "item": bar.item},
                ]
            else:
                edits = [
                    {"type": "value", "field": bar.begin_field, "value": round(new_begin, 4),
                     "animation": bar.animation, "item": bar.item},
                    {"type": "value", "field": bar.end_field, "value": round(new_end, 4),
                     "animation": bar.animation, "item": bar.item},
                ]
        elif begin_changed:
            edits = [
                {"type": "value", "field": bar.begin_field, "value": round(new_begin, 4),
                 "animation": bar.animation, "item": bar.item},
            ]
        elif end_changed:
            edits = [
                {"type": "value", "field": bar.end_field, "value": round(new_end, 4),
                 "animation": bar.animation, "item": bar.item},
            ]
        if edits:
            self._queue_combat_edits(tuple(edits))

    def _play_inspector_sound(self) -> None:
        bar = self._combat_timeline.selected() if "_combat_timeline" in self.__dict__ else None
        if bar is None:
            return
        if self._combat_sound_picker.isVisible() and self._combat_sound_combo.currentData():
            chosen_key = int(self._combat_sound_combo.currentData())
            chosen_label = self._combat_sound_combo.currentText()
            if chosen_key and chosen_key != bar.event_key:
                self._audition_key(chosen_key, chosen_label)
                return
        self._audition_bar(bar)

    def _show_combat_bar(self, bar) -> None:
        self._combat_field_box.blockSignals(True)
        self._combat_field_box.clear()
        if bar is None:
            self._combat_title.setText("Select a bar on the timeline below to inspect or edit it.")
            self._combat_shared.setText("")
            self._combat_start_spin.setValue(0.0)
            self._combat_end_spin.setValue(0.0)
            self._combat_start_spin.setEnabled(False)
            self._combat_end_spin.setEnabled(False)
            self._combat_apply_timing_button.setEnabled(False)
        else:
            end = "instant" if bar.end is None else f"{bar.end:.3f} s"
            kind = bar.kind_name or bar.source
            headline = (
                bar.label
                if kind and bar.label and bar.label.lower() == kind.lower()
                else (f"{kind}: {bar.label}" if kind else bar.label)
            )
            self._combat_title.setText(f"{headline}\n{bar.begin:.3f} s → {end}")
            users = len(bar.shared_by)
            self._combat_shared.setText(
                f"Shared by {users} moves — 'Only this move' copies it first." if users > 1 else ""
            )
            self._combat_apply_all.setText(f"Apply to all ({users})" if users > 1 else "Apply to all")
            self._combat_start_spin.setMinimum(-1.0 if bar.source == "event" else 0.0)
            self._combat_end_spin.setMinimum(-1.0 if bar.source == "event" else 0.0)
            self._combat_start_spin.setEnabled(bool(bar.begin_field))
            self._combat_start_spin.setValue(float(bar.begin))
            has_end = bool(bar.end_field and bar.end is not None)
            self._combat_end_spin.setEnabled(has_end)
            self._combat_end_spin.setValue(float(bar.end) if has_end else float(bar.begin))
            self._combat_apply_timing_button.setEnabled(bool(bar.begin_field))

            from cdmw.core.action_chart_binary import FRAME_EVENT_FIELD_HINTS

            kind_hints = FRAME_EVENT_FIELD_HINTS.get(bar.kind, {})
            for idx, (name, value) in enumerate(bar.fields):
                self._combat_field_box.addItem(name, value)
                hint = kind_hints.get(name, "")
                if hint:
                    self._combat_field_box.setItemData(idx, f"Inferred meaning: {hint}", Qt.ItemDataRole.ToolTipRole)
        self._combat_field_box.blockSignals(False)
        self._rebuild_friendly_controls(bar)

        editable = bar is not None and bool(bar.fields)
        for widget in (self._combat_field_box, self._combat_value_edit, self._combat_apply_button):
            widget.setEnabled(editable)
        is_event = bar is not None and bar.source == "event"
        self._combat_only_this.setEnabled(is_event and editable)
        self._combat_apply_all.setEnabled(is_event and editable)
        is_sound = bar is not None and bar.is_sound and bar.kind_name != "KillSound"
        self._combat_play_button.setVisible(is_sound)
        self._combat_play_button.setEnabled(
            is_sound and bool(bar.event_key)
            and callable(getattr(self._services(), "audition", None))
        )
        structural = bar is not None and (bar.source == "event" or bar.source in _WINDOW_KEYS)
        self._combat_duplicate_button.setEnabled(structural)
        self._combat_delete_button.setEnabled(structural)
        self._on_combat_field_chosen()

    def _on_combat_field_chosen(self, _index: int = 0) -> None:
        value = self._combat_field_box.currentData()
        name = self._combat_field_box.currentText()
        bar = self._combat_timeline.selected() if hasattr(self, "_combat_timeline") else None
        self._combat_value_edit.setText(
            "" if value is None else (f"{value:.6g}" if isinstance(value, float) else str(value))
        )
        hint_label = self.__dict__.get("_combat_field_hint")
        if hint_label is None:
            return
        if bar is None or not name:
            hint_label.setText("")
            return
        from cdmw.core.action_chart_binary import FRAME_EVENT_FIELD_HINTS

        parts = []
        hint = FRAME_EVENT_FIELD_HINTS.get(bar.kind, {}).get(name, "")
        if hint:
            parts.append(f"Field meaning: {hint}")
        if isinstance(value, int) and ("key" in name.lower() or "id" in name.lower()):
            sound_name = next(
                (sname for _role, skey, sname in getattr(bar, "sounds", ()) if skey == value and sname),
                "",
            )
            hex_text = f"0x{value & 0xFFFFFFFF:08X}"
            parts.append(f"Hex: {hex_text} ({sound_name})" if sound_name else f"Hex: {hex_text}")
        hint_label.setText(" · ".join(parts))

    def _apply_combat_field(self) -> None:
        bar = self._combat_timeline.selected()
        name = self._combat_field_box.currentText()
        old = self._combat_field_box.currentData()
        if bar is None or not name:
            return
        text = self._combat_value_edit.text().strip()
        try:
            if isinstance(old, str):
                value = text
            elif isinstance(old, float):
                value = float(text)
            else:
                value = int(text, 0)
        except ValueError:
            self._combat_say(f"{text!r} is not a number.")
            return
        try:
            edit = field_edit(bar, name, value, apply_to_all=self._combat_apply_all.isChecked())
        except ValueError as exc:
            self._combat_say(str(exc))
            return
        self._queue_combat_edit(edit)

    def _structure_selected(self, action: str) -> None:
        """Queue a Tier B edit for the selected bar: duplicate or delete its event or window."""

        bar = self._combat_timeline.selected()
        if bar is None:
            return
        if bar.source == "event":
            edit = {"type": "structure", "op": f"{action}_event", "animation": bar.animation, "item": bar.item}
        elif bar.source in _WINDOW_KEYS:
            edit = {"type": "structure", "op": f"{action}_window", "animation": bar.animation, "item": bar.item,
                    "window": _WINDOW_KEYS[bar.source]}
        else:
            self._combat_say("Only frame events and speed, parry and defence windows can be added or removed.")
            return
        self._queue_combat_edit(edit)

    def _audition_bar(self, bar) -> None:
        if bar is None or not bar.is_sound:
            return
        if not bar.event_key:
            self._combat_say("This sound event names no Wwise event (a voice switch plays per speaker).")
            return
        self._audition_key(bar.event_key, bar.label)

    def _audition_key(self, event_key: int, label: str = "") -> None:
        factory = getattr(self._services(), "audition", None)
        if not callable(factory):
            self._combat_say("Playing sounds needs CDMW's game archives.")
            return
        job = factory(int(event_key))
        self._combat_say(f"Decoding {label or hex(event_key)}…")

        def work(cancelled, _progress):
            return None if cancelled() else job()

        self._run_combat_job("_audition_task", "combat_audition", work, self._audition_ready)

    def _audition_ready(self, result, error) -> None:
        if error or result is None:
            self._combat_say(f"Cannot play it: {error}" if error else "")
            return
        panel = self._audition_panel
        if panel is None:
            from cdmw.ui.audio_studio.audition import AuditionPanel

            layout = self._combat_inspector_layout()
            panel = self._audition_panel = AuditionPanel()
            panel.play_requested.connect(panel.play)
            if layout is not None:
                layout.insertWidget(max(0, layout.count() - 1), panel)
        panel.show_result(result, autoplay=True)
        self._combat_say(f"Playing {result.source_path}.")

    def _combat_inspector_layout(self):
        container = self.findChild(QWidget, "combatInspector")
        return container.layout() if container is not None else None


__all__ = ["CombatInspectorMixin", "NO_MIRROR"]
NO_MIRROR = _NO_MIRROR
