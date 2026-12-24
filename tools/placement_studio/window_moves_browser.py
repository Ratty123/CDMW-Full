"""Unified Moves browser (`Moves & Animation > Moves`).

Brings together:
- Playable movesets (filtered by the active character or weapon chart),
- All 558 action charts (bosses & NPCs included, auto-resolving their `.pab` skeleton),
- Raw `.paa` clips (standalone and archive clip search).

Selecting any move immediately loads its combat timeline and auto-previews it in 3D when
the viewport is visible.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.active_ui_translation import translate_active_ui_text

_PLAYABLE_ANIM_ROLE = Qt.ItemDataRole.UserRole + 8


class MovesBrowserMixin:
    """Unified move, chart, and clip picker. Mixed into `PlacementStudioWindow`."""

    def _init_moves_browser_state(self) -> None:
        self._playable_chart_path = ""
        self._playable_just_changed = None

    def _build_moves_browser_page(self) -> QWidget:
        from . import ui_kit as kit

        page = QWidget()
        page.setObjectName("movesBrowserPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)

        has_archives = callable(getattr(self._services(), "chart_catalog", None))
        default_source = "playable" if has_archives else "clips"
        self._moves_source_switch = kit.Segmented((
            ("playable", "Playable sets", "Browse moves for playable characters and weapons."),
            ("charts", "All charts", "Every action chart in the game, bosses and NPCs included."),
            ("clips", "Raw .paa clips", "Search and play any .paa motion clip directly."),
        ), value=default_source)
        self._moves_source_switch.changed.connect(self._on_moves_source_changed)
        layout.addWidget(kit.row(self._moves_source_switch, stretch=True))

        self._moves_source_stack = QStackedWidget()
        self._moves_source_stack.addWidget(self._build_playable_moves_page())
        self._moves_source_stack.addWidget(self._build_charts_page())
        self._moves_source_stack.addWidget(self._build_clip_browser())
        layout.addWidget(self._moves_source_stack, 1)

        self._moves_source_stack.setCurrentIndex({"playable": 0, "charts": 1, "clips": 2}[default_source])
        return page

    def _build_playable_moves_page(self) -> QWidget:
        from . import ui_kit as kit
        from .layout_util import let_header_shrink

        page = QWidget()
        page.setObjectName("playableMovesPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(4)

        self._playable_chart_box = QComboBox()
        self._playable_chart_box.setToolTip(
            "Choose a playable character or weapon action chart to browse its moves."
        )
        self._playable_chart_box.currentIndexChanged.connect(self._on_playable_chart_chosen)
        let_header_shrink(combos=(self._playable_chart_box,))
        moveset_row = QHBoxLayout()
        moveset_row.setContentsMargins(0, 0, 0, 0)
        moveset_row.setSpacing(6)
        moveset_row.addWidget(kit.caption("Moveset"))
        moveset_row.addWidget(self._playable_chart_box, 1)
        layout.addLayout(moveset_row)

        self._playable_move_filter = QLineEdit()
        self._playable_move_filter.setPlaceholderText("Filter moves (e.g. slash, parry, dodge)…")
        self._playable_move_filter.setClearButtonEnabled(True)
        self._playable_move_filter.textChanged.connect(self._filter_playable_moves)
        layout.addWidget(self._playable_move_filter)

        self._playable_move_list = QListWidget()
        self._playable_move_list.setObjectName("playableMoveList")
        self._playable_move_list.setUniformItemSizes(True)
        self._playable_move_list.currentItemChanged.connect(
            lambda item, _old: self._on_playable_current_changed(item)
        )
        self._playable_move_list.itemClicked.connect(self._on_playable_item_clicked)
        layout.addWidget(self._playable_move_list, 1)

        self._playable_status = QLabel("")
        self._playable_status.setObjectName("HintLabel")
        self._playable_status.setWordWrap(True)
        if not callable(getattr(self._services(), "chart_catalog", None)):
            self._playable_status.setText(translate_active_ui_text(
                "Playable movesets need CDMW's game archives. Use Raw .paa clips here or open Motion & Combat inside CDMW."
            ))
        layout.addWidget(self._playable_status)
        return page

    def _on_moves_source_changed(self, value: str) -> None:
        index = {"playable": 0, "charts": 1, "clips": 2}.get(value, 0)
        stack = self.__dict__.get("_moves_source_stack")
        if stack is not None:
            stack.setCurrentIndex(index)
        if value in ("playable", "charts"):
            self._charts_page_shown()
        elif value == "clips":
            self._ensure_clip_index()

    def _show_moves_source(self, source: str) -> None:
        if source not in ("playable", "charts", "clips"):
            source = "playable"
        switch = self.__dict__.get("_moves_source_switch")
        if switch is not None and switch.value() != source:
            switch.set_value(source)
        self._on_moves_source_changed(source)

    def _show_character_movesets(self) -> None:
        """After another character was picked: list their sets first and open one of theirs.

        A chart opened under All charts stays, and so does a set this character already plays.
        """

        box = self.__dict__.get("_playable_chart_box")
        model = str(self._model_box.currentData() or "").lower()
        if box is None or not model or not box.count():
            return
        opened = str(box.currentData() or "").lower()
        entry = self._catalog_entry(opened)
        if entry is None or not entry.playable or f"/{model}/" in opened \
                or opened != str(getattr(self, "_combat_path", "") or "").lower() \
                or not any(f"/{model}/" in str(item.path).lower() for item in self._catalog):
            return
        self._refresh_playable_sets(keep=False)

    def _refresh_playable_sets(self, *, keep: bool = True) -> None:
        """Populate the Playable sets dropdown from the loaded chart catalog."""

        box = self.__dict__.get("_playable_chart_box")
        if box is None:
            return
        catalog = getattr(self, "_catalog", ())
        playable = [entry for entry in catalog if getattr(entry, "playable", "") or getattr(entry, "characters", ())]
        if not playable:
            playable = list(catalog)
        # The picked character, not the loaded one: the body is still being read after a switch.
        current_model = str(self._model_box.currentData()
                            or getattr(getattr(self, "_session", None), "model", "") or "").lower()
        # The character's own folder first: Damiane's pistol legs play on Kliff's skeleton, so the
        # skeleton alone put `sub_pistol_lower` at the top of Kliff's list.
        playable.sort(key=lambda entry: (
            0 if (current_model and f"/{current_model}/" in str(entry.path).lower()) else 1,
            0 if getattr(entry, "playable", "") else 1,
            str(getattr(entry, "playable", "") or ""),
            str(getattr(entry, "label", "")),
        ))
        previous = str(box.currentData() or self._playable_chart_path or "") if keep else ""
        box.blockSignals(True)
        box.clear()
        for entry in playable:
            who = entry.playable or (", ".join(entry.characters) if entry.characters else entry.group)
            text = f"{entry.label} · {who}" if who else entry.label
            box.addItem(text, entry.path)
            box.setItemData(box.count() - 1, entry.path, Qt.ItemDataRole.ToolTipRole)
        restored = box.findData(previous) if previous else -1
        if restored < 0:
            # First visit: open on sword or rapier moves rather than on whatever sorts first.
            restored = next((row for row, entry in enumerate(playable)
                             if entry.label in ("sword_upper", "rapier_upper")), -1)
        if restored >= 0:
            box.setCurrentIndex(restored)
        box.blockSignals(False)
        if box.count() == 0:
            status = self.__dict__.get("_playable_status")
            if status is not None and callable(getattr(self._services(), "chart_catalog", None)):
                status.setText(translate_active_ui_text("No action charts found in the current archives."))
            return
        status = self.__dict__.get("_playable_status")
        if status is not None:
            status.setText(translate_active_ui_text(
                f"{len(playable)} moveset chart(s). Click any move to inspect its timeline and preview in 3D."
            ))
        chosen = str(box.currentData() or "")
        if chosen and chosen.lower() != str(getattr(self, "_combat_path", "") or "").lower():
            self._on_playable_chart_chosen()
        elif getattr(self, "_combat_chart", None) is not None:
            self._refresh_playable_move_list(self._combat_chart, self._combat_current_animation())

    def _on_playable_chart_chosen(self, _index: int = 0) -> None:
        box = self.__dict__.get("_playable_chart_box")
        if box is None:
            return
        path = str(box.currentData() or "")
        if not path:
            return
        self._playable_chart_path = path
        entry = self._catalog_entry(path)
        label = entry.label if entry is not None else path.rsplit("/", 1)[-1]
        self.load_combat_chart(path, label=label)

    def _refresh_playable_move_list(self, chart, active_animation: Optional[int] = None) -> None:
        listing = self.__dict__.get("_playable_move_list")
        if listing is None or chart is None:
            return
        box = self.__dict__.get("_playable_chart_box")
        combat_path = str(getattr(self, "_combat_path", "") or "").lower()
        if box is not None and combat_path and str(box.currentData() or "").lower() != combat_path:
            matched_idx = next(
                (i for i in range(box.count()) if str(box.itemData(i) or "").lower() == combat_path),
                -1,
            )
            if matched_idx < 0:
                return
            box.blockSignals(True)
            box.setCurrentIndex(matched_idx)
            box.blockSignals(False)
            self._playable_chart_path = str(box.currentData() or "")
        from .clip_names import trimmed

        listing.blockSignals(True)
        listing.clear()
        for info in chart.animations:
            clip = chart.clip_name(info)
            clip_tail = clip.rsplit("/", 1)[-1].removesuffix(".paa")
            display = trimmed(clip_tail) if clip_tail else f"Animation {info.index}"
            dur = max(0.0, float(getattr(info, "end_time", 0.0) or 0.0) - float(getattr(info, "start_time", 0.0) or 0.0))
            label = f"{info.index:03d} · {display}" + (f"  ({dur:.2f} s)" if dur > 0 else "")
            item = QListWidgetItem(label)
            item.setData(_PLAYABLE_ANIM_ROLE, int(info.index))
            item.setToolTip(f"Animation {info.index}\n{clip}")
            listing.addItem(item)
            if active_animation is not None and int(info.index) == int(active_animation):
                listing.setCurrentItem(item)
        listing.blockSignals(False)
        self._filter_playable_moves(self._playable_move_filter.text() if "_playable_move_filter" in self.__dict__ else "")

    def _filter_playable_moves(self, text: str) -> None:
        listing = self.__dict__.get("_playable_move_list")
        if listing is None:
            return
        needle = text.strip().lower()
        for row in range(listing.count()):
            item = listing.item(row)
            tip_text = str(item.toolTip() or "").lower()
            item.setHidden(bool(needle) and needle not in item.text().lower() and needle not in tip_text)

    def _on_playable_current_changed(self, item: Optional[QListWidgetItem]) -> None:
        from PySide6.QtCore import QTimer

        self._playable_just_changed = item
        QTimer.singleShot(0, lambda: setattr(self, "_playable_just_changed", None))
        self._on_playable_move_chosen(item)

    def _on_playable_item_clicked(self, item: Optional[QListWidgetItem]) -> None:
        if item is not None and self._playable_just_changed is item:
            self._playable_just_changed = None
            return
        self._on_playable_move_chosen(item)

    def _on_playable_move_chosen(self, item: Optional[QListWidgetItem]) -> None:
        if item is None:
            return
        anim = item.data(_PLAYABLE_ANIM_ROLE)
        if anim is None:
            return
        self._show_combat_animation(int(anim))
        graph = getattr(self, "_combo_graph", None)
        if graph is not None:
            graph.select_animation(int(anim))
        if not self._viewport.isHidden():
            path = str(getattr(self, "_combat_path", "") or "")
            if path:
                self._play_chart_path_in_3d(path)


__all__ = ["MovesBrowserMixin"]
