"""Mod Management's Conflicts page (Conflict Inspector, plan `#6` M2).

Layer 1 (scan): every game path two or more of DMM's mods write, the winner DMM's
manifest serves (or the one its order predicts), shadowed losers, files DMM merges,
identical copies and sibling mistakes; optionally the disabled mods too, and an open
`.cdmwproj` as a Pre-Send Dry-Run. Layer 2 then runs on its own over the colliding paths
(or every path with Deep Scan), cached by each copy's size and time. Layer 3 hands a
finding to Combine, the UI & HUD Studio, the Mesh Editor or the project's priority rules;
DMM's own settings are never changed, so DMM steps are given as a copyable list.

All reading runs on `ProjectJobRunner`; DMM, the game and the mods are only read.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.ui.next_step import highlight_next_step
from cdmw.ui.page_header import set_tone
from cdmw.workers.project_jobs import ProjectJobRunner

_OUTCOME = {"shadowed": "One mod wins", "identical": "Same file in each", "dmm_merged": "Merged by DMM",
            "disabled_only": "Only disabled mods lose"}


class ConflictInspectorPage(QWidget):
    activity = Signal(str)
    #: A Layer-3 handoff (`dmm_conflict_service.Handoff`) for Mod Management to carry out.
    handoff_requested = Signal(object)

    def __init__(self, parent: Optional[QWidget] = None, *, get_game_root: Callable[[], str] = lambda: "",
                 get_dmm_folder: Optional[Callable[[], str]] = None) -> None:
        super().__init__(parent)
        self.setObjectName("mod_management_conflicts")
        from cdmw.services.dmm_conflict_service import SemanticCache

        self._get_game_root = get_game_root
        self._get_dmm_folder = get_dmm_folder or (lambda: "")
        self.scan = None
        self.semantics = None
        self.dry_run_dir: Optional[Path] = None
        self._reader = None
        self._reader_root = ""
        #: `loadout_stamp` of the last scan; None before the first one.
        self._scanned_for: Optional[tuple] = None
        self.cache = SemanticCache()
        self.jobs = ProjectJobRunner(self, name="cdmw-conflicts")
        self.jobs.finished.connect(self._job_finished)
        self.jobs.failed.connect(lambda _g, _n, message: self._set_status(message, True))
        self.jobs.log.connect(self.show_progress)
        self.jobs.cancelled.connect(lambda _g, _n: self._set_status(self.tr("Cancelled."), False))
        self.jobs.busy_changed.connect(lambda _busy: self._sync_buttons())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(6)
        self.banner = QLabel("", self)
        self.banner.setObjectName("ConflictInspectorBanner")
        self.banner.setWordWrap(True)
        self.banner.setTextFormat(Qt.TextFormat.PlainText)
        self.banner.setProperty("warningBanner", True)
        self.banner.hide()
        layout.addWidget(self.banner)
        self.experimental_label = QLabel(self.tr(
            "Experimental: worked out from DMM's files only. The load order in game is not verified."
        ), self)
        self.experimental_label.setObjectName("HintLabel")
        self.experimental_label.setWordWrap(True)
        layout.addWidget(self.experimental_label)
        row = QHBoxLayout()
        self.scan_button = QPushButton(self.tr("Find Conflicts"), self)
        self.scan_button.setToolTip(self.tr("List every game file that two or more of DMM's mods change."))
        self.scan_button.setObjectName("ConflictInspectorScan")
        self.include_disabled = QCheckBox(self.tr("Include disabled mods"), self)
        self.include_disabled.setObjectName("ConflictInspectorIncludeDisabled")
        self.deep_scan = QCheckBox(self.tr("Check every file"), self)
        self.deep_scan.setObjectName("ConflictInspectorDeepScan")
        self.deep_scan.setToolTip(self.tr("Also look for DLC copies and companion files outside the conflicts. "
                                          "Slower."))
        self.dry_run_label = QLabel("", self)
        self.dry_run_label.setObjectName("ConflictInspectorDryRun")
        self.clear_dry_run_button = QPushButton(self.tr("Leave It Out"), self)
        self.clear_dry_run_button.setObjectName("ConflictInspectorClearDryRun")
        self.cancel_button = QPushButton(self.tr("Cancel"), self)
        self.cancel_button.setObjectName("ConflictInspectorCancel")
        self.export_button = QPushButton(self.tr("Export Report..."), self)
        self.export_button.setObjectName("ConflictInspectorExport")
        self.export_button.setToolTip(self.tr("Save a Markdown or JSON report with every path on this PC replaced "
                                              "by a placeholder, for sharing in a bug report."))
        for widget in (self.scan_button, self.include_disabled, self.deep_scan, self.dry_run_label,
                       self.clear_dry_run_button):
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.export_button)
        layout.addLayout(row)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        self.tree = QTreeWidget(split)
        self.tree.setObjectName("ConflictInspectorTree")
        self.tree.setHeaderLabels([self.tr("Game file"), self.tr("What happens"), self.tr("Mod that wins"),
                                   self.tr("Decided by")])
        self.tree.setUniformRowHeights(True)
        self.tree.setAccessibleDescription(self.tr("No two mods change the same file."))
        self.tree.currentItemChanged.connect(lambda _current, _previous: self._show_details())
        details = QWidget(split)
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(0, 0, 0, 0)
        self.details = QPlainTextEdit(details)
        self.details.setObjectName("ConflictInspectorDetails")
        self.details.setReadOnly(True)
        details_layout.addWidget(self.details, 1)
        handoff_row = QHBoxLayout()
        self.handoff_combo = QComboBox(details)
        self.handoff_combo.setObjectName("ConflictInspectorHandoffs")
        self.handoff_button = QPushButton(self.tr("Open"), details)
        self.handoff_button.setObjectName("ConflictInspectorHandoff")
        self.handoff_button.setToolTip(self.tr("Carry the selected step out in CDMW; its result is a separate mod, "
                                               "the mods themselves are never changed."))
        handoff_row.addWidget(self.handoff_combo, 1)
        handoff_row.addWidget(self.handoff_button)
        details_layout.addLayout(handoff_row)
        self.copy_steps_button = QPushButton(self.tr("Copy DMM Steps"), details)
        self.copy_steps_button.setObjectName("ConflictInspectorCopySteps")
        details_layout.addWidget(self.copy_steps_button)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        self.status = QLabel("", self)
        self.status.setObjectName("ConflictInspectorStatus")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)

        self.scan_button.clicked.connect(self.start_scan)
        self.cancel_button.clicked.connect(self.jobs.cancel)
        self.clear_dry_run_button.clicked.connect(self.clear_dry_run)
        self.export_button.clicked.connect(self._export)
        self.handoff_button.clicked.connect(self._handoff)
        self.copy_steps_button.clicked.connect(self._copy_steps)
        highlight_next_step((self.scan_button,), self.scan_button)
        self._sync_buttons()

    # ------------------------------------------------------------ state

    def show_progress(self, message: str) -> None:
        if self.jobs.busy:
            self.status.setText(message)

    def _set_status(self, message: str, error: bool = False) -> None:
        set_tone(self.status, "error" if error else "")
        self.status.setText(message)
        if message:
            self.activity.emit(message)

    def _sync_buttons(self) -> None:
        busy = self.jobs.busy
        self.scan_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.export_button.setEnabled(self.scan is not None and not busy)
        has_steps = self.scan is not None and bool(self.scan.guidance())
        has_handoffs = self.handoff_combo.count() > 0
        self.copy_steps_button.setEnabled(has_steps)
        self.handoff_button.setEnabled(has_handoffs and not busy)
        # Buttons appear when they have something to work on.
        self.cancel_button.setVisible(busy)
        self.export_button.setVisible(self.scan is not None)
        self.copy_steps_button.setVisible(has_steps)
        self.handoff_combo.setVisible(has_handoffs)
        self.handoff_button.setVisible(has_handoffs)
        self.dry_run_label.setVisible(self.dry_run_dir is not None)
        self.clear_dry_run_button.setVisible(self.dry_run_dir is not None)
        self.dry_run_label.setText(self.tr("Shown as if sent: {name}").format(name=self.dry_run_dir.name)
                                   if self.dry_run_dir is not None else "")

    def set_game_root(self, root: str) -> None:
        from cdmw.services.dmm_conflict_service import SemanticCache

        if self._reader is not None and str(root or "").strip() == self._reader_root:
            return  # called on every visit; the game's file list takes seconds to read again
        self._reader = None
        self.cache = SemanticCache()

    def _stamp(self) -> tuple:
        from cdmw.services.dmm_inventory_service import loadout_stamp

        return loadout_stamp(self._get_game_root(), self._get_dmm_folder())

    def _game_reader(self, game: str):
        from cdmw.services.cdmwproj_build import ArchiveGameReader

        if not game:
            return None
        if self._reader is None or self._reader_root != game:
            self._reader, self._reader_root = ArchiveGameReader(game), game
        return self._reader

    def refresh_if_needed(self) -> None:
        """Scan on the first visit, and again after the folders, DMM's settings or its mount changed."""

        if self.jobs.busy:
            return
        if not str(self._get_game_root() or "").strip():
            self._set_status(self.tr("Choose the Crimson Desert game folder."))
        elif self._scanned_for != self._stamp():
            self.start_scan()

    # ------------------------------------------------------------ scanning

    def dry_run_project(self, project_dir: Path | str) -> None:
        """Pre-Send Dry-Run: scan the loadout with the project's planned mod added last."""

        self.dry_run_dir = Path(project_dir)
        self._sync_buttons()
        self.start_scan()

    def clear_dry_run(self) -> None:
        self.dry_run_dir = None
        self._sync_buttons()
        self.start_scan()

    def start_scan(self) -> None:
        game = str(self._get_game_root() or "").strip()
        dmm = str(self._get_dmm_folder() or "").strip()
        include = self.include_disabled.isChecked()
        project = self.dry_run_dir
        self._scanned_for = self._stamp()

        def job(stop, log):
            from cdmw.services.cdmwproj_build import default_build_context
            from cdmw.services.dmm_conflict_service import project_dry_run, scan_conflicts
            from cdmw.services.dmm_inventory_service import read_dmm_inventory

            log("Reading DMM's loadout...")
            inventory = read_dmm_inventory(game or None, dmm_folder=dmm, include_disabled=include, stop_event=stop)
            dry = None
            if project is not None:
                log("Planning the project's unified mod...")
                dry = project_dry_run(project, default_build_context(game or None, stop_event=stop), stop_event=stop)
            return "scan", scan_conflicts(inventory, dry_run=dry, include_disabled=include, stop_event=stop)

        self._set_status(self.tr("Looking for conflicts..."))
        self.jobs.start("scan", job)

    def _start_semantics(self) -> None:
        scan, cache = self.scan, self.cache
        reader = self._game_reader(str(self._get_game_root() or "").strip())
        deep = self.deep_scan.isChecked()

        def job(stop, _log):
            from cdmw.services.cdmwproj_build import _in_dlc
            from cdmw.services.dmm_conflict_service import analyze_semantics

            dlc = ()
            entries = getattr(reader, "entries", None)
            if callable(entries):
                try:
                    dlc = tuple(path for path, entry in entries().items() if _in_dlc(entry))
                except (OSError, ValueError):
                    dlc = ()
            return "semantics", (scan, analyze_semantics(scan, read_game=reader, dlc_paths=dlc, cache=cache,
                                                         deep=deep, stop_event=stop))

        self._set_status(self.tr("Checking the files in conflict..."))
        self.jobs.start("semantics", job)

    def _job_finished(self, _generation: int, _name: str, result: object) -> None:
        kind, payload = result
        if kind == "scan":
            self.scan, self.semantics = payload, None
            self._populate()
            if payload.conflicts or payload.dry_run is not None:
                self._start_semantics()
            else:
                self._set_status(self.tr("No conflicts: no two enabled mods change the same file."))
        elif kind == "merge":
            outcome, lines = payload
            self.details.setPlainText("\n".join(lines))
            if outcome == "written":
                self._set_status(self.tr("The merged recipes were written as a new mod; enable it in DMM."))
            else:
                self._set_status(self.tr("The recipes conflict; see the details."), True)
        elif kind == "semantics":
            scan, semantics = payload
            if scan is self.scan:
                self.semantics = semantics
                self._show_details()
                self._set_status(self.tr("{count} conflicting file(s), {findings} detail(s).").format(
                    count=len(scan.conflicts), findings=len(semantics.findings)))
        self._sync_buttons()

    def _populate(self) -> None:
        scan = self.scan
        self.tree.clear()
        banners = list(scan.banners)
        if scan.dry_run is not None and scan.dry_run.blocked:
            banners.append(self.tr("The project cannot be built yet. This shows what would be sent once it can."))
        self.banner.setText("\n".join(banners))
        self.banner.setVisible(bool(banners))
        for warning in scan.siblings:
            item = QTreeWidgetItem([warning.package, self.tr("Variants enabled together"), ", ".join(warning.members), ""])
            item.setData(0, Qt.ItemDataRole.UserRole, ("sibling", warning.package))
            self.tree.addTopLevelItem(item)
        for conflict in scan.conflicts:
            winner = conflict.winner.name if conflict.winner is not None else self.tr("DMM")
            basis = self.tr("DMM's manifest") if conflict.basis == "manifest" else self.tr("Predicted from DMM's order")
            item = QTreeWidgetItem([conflict.path, self.tr(_OUTCOME.get(conflict.kind, conflict.kind)), winner, basis])
            item.setData(0, Qt.ItemDataRole.UserRole, ("path", conflict.path))
            for loser in conflict.losers:
                label = self.tr("loses") if loser.enabled else self.tr("disabled, would lose")
                child = QTreeWidgetItem(["", label, loser.name, ""])
                child.setData(0, Qt.ItemDataRole.UserRole, ("path", conflict.path))
                item.addChild(child)
            self.tree.addTopLevelItem(item)
        self.tree.resizeColumnToContents(0)

    def _selected(self) -> tuple[str, str]:
        item = self.tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        return tuple(data) if data else ("", "")

    def _show_details(self) -> None:
        from cdmw.services.dmm_conflict_service import handoffs

        self.details.clear()
        self.handoff_combo.clear()
        scan = self.scan
        if scan is None:
            self._sync_buttons()
            return
        kind, key = self._selected()
        lines: list[str] = []
        if kind == "sibling":
            warning = next((item for item in scan.siblings if item.package == key), None)
            if warning is not None:
                lines.extend([warning.reason, "", *warning.guidance()])
        elif kind == "path":
            conflict = next((item for item in scan.conflicts if item.path == key), None)
            if conflict is not None:
                if conflict.winner is not None:
                    lines.append(self.tr("Wins: {name}").format(name=conflict.winner.name))
                for loser in conflict.losers:
                    lines.append(self.tr("Loses: {name}").format(name=loser.name))
            if self.semantics is None:
                lines.append(self.tr("Checking this file..."))
            else:
                for finding in self.semantics.for_path(key):
                    lines.append(f"[{finding.severity}] {finding.message}")
                    for handoff in handoffs(finding, scan):
                        self.handoff_combo.addItem(self.tr(handoff.label), handoff)
        else:
            lines.extend(scan.guidance())
            if self.semantics is not None:
                lines.extend(f"[{item.severity}] {item.message}" for item in self.semantics.findings if not item.path)
        self.details.setPlainText("\n".join(lines))
        self._sync_buttons()

    # ------------------------------------------------------------ layer 3 and the report

    def _handoff(self) -> None:
        handoff = self.handoff_combo.currentData()
        if handoff is not None:
            self.handoff_requested.emit(handoff)

    def merge_recipes(self, handoff) -> None:
        """The `#5` handoff: merge the table recipes of several mods into a new mod (the
        mods themselves are only read)."""

        if self.scan is None or not str(self._get_game_root() or "").strip():
            self._set_status(self.tr("Set the game folder first: recipes are merged on its tables."), True)
            return
        parent = QFileDialog.getExistingDirectory(self, self.tr("Choose where the merged recipe mod goes"))
        if not parent:
            return
        title, ok = QInputDialog.getText(self, self.tr("Merge the table recipes"),
                                         self.tr("Name the compatibility mod:"), text=self.tr("Merged table recipes"))
        if not ok or not title.strip():
            return
        scan, game = self.scan, str(self._get_game_root() or "").strip()
        keys = [mod.key for mod in scan.inventory.mods if mod.folder is not None and str(mod.folder) in handoff.targets]

        def job(stop, log):
            from cdmw.services.cdpatch_integration import read_installed_mod
            from cdmw.services.cdpatch_service import export_dmm_mod, game_table_layers
            from cdmw.services.dmm_conflict_service import check_merge_output, recipe_merge

            mods = [read_installed_mod(mod.folder) for mod in scan.inventory.mods if mod.key in keys]
            tables = set().union(*(recipe.tables() for mod in mods for recipe in mod.recipes))
            layers = game_table_layers(game, tables, stop_event=stop)
            combined = recipe_merge(scan, keys, layers, stop_event=stop)
            if combined.blocked:
                return "merge", ("blocked", tuple(combined.problems()))
            export = export_dmm_mod(list(combined.combined.recipes), layers, parent=Path(parent), title=title,
                                    game_root=Path(game), stop_event=stop, on_log=log, require_new=True,
                                    validate_output=lambda path: check_merge_output(path, handoff.targets))
            return "merge", ("written", (str(export.result.folder),))

        self._set_status(self.tr("Merging the table recipes..."))
        self.jobs.start("merge", job, commits=True)

    def merge_ship_recipes(self, handoff) -> None:
        """Merge shipped/mod ship-part overrides from several DMM mods into one new mod."""

        if self.scan is None or not str(self._get_game_root() or "").strip():
            self._set_status(self.tr("Set the game folder first: ship parts are merged against its catalogue."), True)
            return
        parent = QFileDialog.getExistingDirectory(self, self.tr("Choose where the merged ship-part mod goes"))
        if not parent:
            return
        title, ok = QInputDialog.getText(self, self.tr("Merge Ship-Part Mods"),
                                         self.tr("Name the compatibility mod:"), text=self.tr("Merged ship parts"))
        if not ok or not title.strip():
            return
        scan, game = self.scan, str(self._get_game_root() or "").strip()
        keys = [mod.key for mod in scan.inventory.mods if mod.folder is not None and str(mod.folder) in handoff.targets]

        def job(stop, log):
            from cdmw.services.dmm_conflict_service import check_merge_output, ship_recipe_merge
            from cdmw.services.ship_parts_service import export_ship_mod, open_ship_catalog, plan_ship_mod

            merged = ship_recipe_merge(scan, keys)
            if merged.conflicts:
                return "merge", ("blocked", tuple(c.text for c in merged.conflicts))
            source, catalog = open_ship_catalog(Path(game), stop_event=stop, on_progress=log)
            plan = plan_ship_mod(source, catalog, merged.recipe, stop_event=stop)
            export = export_ship_mod(plan, source, parent=Path(parent), title=title,
                                     game_root=Path(game), stop_event=stop, on_log=log, require_new=True,
                                     validate_output=lambda path: check_merge_output(path, handoff.targets))
            return "merge", ("written", (str(export.folder),))

        self._set_status(self.tr("Merging the ship-part recipes..."))
        self.jobs.start("merge", job, commits=True)

    def _copy_steps(self) -> None:
        if self.scan is not None:
            QApplication.clipboard().setText("\n".join(self.scan.guidance()))
            self._set_status(self.tr("DMM steps copied."))

    def report(self) -> dict:
        from cdmw.services.dmm_conflict_service import conflict_report

        return conflict_report(self.scan, self.semantics)

    def _export(self) -> None:
        if self.scan is None:
            return
        target, chosen = QFileDialog.getSaveFileName(self, self.tr("Export the Conflict Report"),
                                                     "cdmw-conflict-report.md",
                                                     self.tr("Markdown (*.md);;JSON (*.json)"))
        if not target:
            return
        from cdmw.core.atomic_file import atomic_write_text
        from cdmw.domain.conflicts.dmm_conflict_rules import report_markdown

        document = self.report()
        text = (json.dumps(document, indent=2, ensure_ascii=False) + "\n" if target.lower().endswith(".json")
                else report_markdown(document))
        try:
            atomic_write_text(Path(target), text)
        except OSError as exc:
            self._set_status(self.tr("Could not save {name}: {reason}").format(name=Path(target).name, reason=exc), True)
            return
        self._set_status(self.tr("Report saved: {name}").format(name=Path(target).name))

    def request_shutdown(self) -> None:
        self.jobs.request_shutdown()


__all__ = ["ConflictInspectorPage"]
