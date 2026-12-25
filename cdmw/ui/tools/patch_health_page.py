"""Mod Management's After a game update page (Patch Health, plan `#6` M3).

Audit gives every `.cdmwproj` workspace and every DMM mod one of five tiers against the
installed game. Review-First Batch Rebase then previews exactly what rebuilding the
ticked, CDMW-owned Auto-Rebasable entries would write, and only Apply writes it. Mods
CDMW did not write are listed as Unverified Third-Party with labelled heuristics; they
cannot be ticked and are never written. All work runs on `ProjectJobRunner`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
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

_KIND = {"project": "Project", "cdmw_mod": "Made with CDMW", "third_party_mod": "From others"}
#: The page's words for the health tiers; the tier's own name is the tooltip.
_STATE = {
    "verified_healthy": "Up to date",
    "auto_rebasable": "CDMW can update it",
    "stale_review_needed": "Needs your check",
    "incompatible": "Does not fit this game version",
    "unverified_third_party": "Unknown",
}


class PatchHealthPage(QWidget):
    activity = Signal(str)
    #: A project folder to open in Drafts & Mods (Open Failing Component).
    open_project_requested = Signal(object)

    def __init__(self, parent: Optional[QWidget] = None, *, get_game_root: Callable[[], str] = lambda: "",
                 get_dmm_folder: Callable[[], str] = lambda: "",
                 get_draft_root: Callable[[], object] = lambda: "") -> None:
        super().__init__(parent)
        self.setObjectName("mod_management_patch_health")
        self._get_game_root = get_game_root
        self._get_dmm_folder = get_dmm_folder
        self._get_draft_root = get_draft_root
        self.audit = None
        self.context = None
        self.rebase_plan = None
        #: `loadout_stamp` of the last audit; None before the first one.
        self._audited_for: Optional[tuple] = None
        self.jobs = ProjectJobRunner(self, name="cdmw-patch-health")
        self.jobs.finished.connect(self._job_finished)
        self.jobs.failed.connect(lambda _g, _n, message: self._set_status(message, True))
        self.jobs.log.connect(self.show_progress)
        self.jobs.cancelled.connect(lambda _g, _n: self._set_status(self.tr("Cancelled.")))
        self.jobs.busy_changed.connect(lambda _busy: self._sync_buttons())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(6)
        self.banner = QLabel("", self)
        self.banner.setObjectName("PatchHealthBanner")
        self.banner.setWordWrap(True)
        self.banner.setProperty("warningBanner", True)
        self.banner.hide()
        layout.addWidget(self.banner)
        self.experimental_label = QLabel(self.tr(
            "Experimental: checked against the game's files only. Test updated mods in game."
        ), self)
        self.experimental_label.setObjectName("HintLabel")
        self.experimental_label.setWordWrap(True)
        layout.addWidget(self.experimental_label)
        row = QHBoxLayout()
        self.audit_button = QPushButton(self.tr("Check My Mods"), self)
        self.audit_button.setToolTip(self.tr("Compare every project and DMM mod with the installed game version."))
        self.audit_button.setObjectName("PatchHealthAudit")
        self.preview_button = QPushButton(self.tr("Preview Update"), self)
        self.preview_button.setObjectName("PatchHealthPreview")
        self.preview_button.setToolTip(self.tr("Show what rebuilding the ticked mods for this game version would "
                                               "write (a rebase). Nothing is written until Update Mods."))
        self.apply_button = QPushButton(self.tr("Update Mods"), self)
        self.apply_button.setToolTip(self.tr("Write the update you previewed."))
        self.apply_button.setObjectName("PatchHealthApply")
        self.open_button = QPushButton(self.tr("Open the Project"), self)
        self.open_button.setToolTip(self.tr("Show the project in Drafts & Mods, to review the part that needs work."))
        self.open_button.setObjectName("PatchHealthOpen")
        self.cancel_button = QPushButton(self.tr("Cancel"), self)
        self.cancel_button.setObjectName("PatchHealthCancel")
        self.export_button = QPushButton(self.tr("Export Report..."), self)
        self.export_button.setObjectName("PatchHealthExport")
        for widget in (self.audit_button, self.preview_button, self.apply_button, self.open_button):
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.export_button)
        layout.addLayout(row)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        self.tree = QTreeWidget(split)
        self.tree.setObjectName("PatchHealthTree")
        self.tree.setHeaderLabels([self.tr("Project or mod"), self.tr("State"), self.tr("Kind")])
        self.tree.setAccessibleDescription(self.tr("No projects or DMM mods found."))
        self.tree.currentItemChanged.connect(lambda _current, _previous: self._show_details())
        self.tree.itemChanged.connect(lambda _item, _column: self._ticks_changed())
        self.details = QPlainTextEdit(split)
        self.details.setObjectName("PatchHealthDetails")
        self.details.setReadOnly(True)
        self.details.setPlaceholderText(self.tr("Select a mod to see what the update changes for it."))
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        self.status = QLabel("", self)
        self.status.setObjectName("PatchHealthStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.audit_button.clicked.connect(self.start_audit)
        self.preview_button.clicked.connect(self.start_preview)
        self.apply_button.clicked.connect(self.start_apply)
        self.open_button.clicked.connect(self._open_failing)
        self.cancel_button.clicked.connect(self.jobs.cancel)
        self.export_button.clicked.connect(self._export)
        self._sync_buttons()

    def show_progress(self, message: str) -> None:
        if self.jobs.busy:
            self.status.setText(message)

    def _set_status(self, message: str, error: bool = False) -> None:
        set_tone(self.status, "error" if error else "")
        self.status.setText(message)
        if message:
            self.activity.emit(message)

    def ticked(self) -> list[str]:
        keys = []
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.checkState(0) == Qt.CheckState.Checked:
                keys.append(str(item.data(0, Qt.ItemDataRole.UserRole)))
        return keys

    def _selected_verdict(self):
        item = self.tree.currentItem()
        if item is None or self.audit is None:
            return None
        return self.audit.verdict(str(item.data(0, Qt.ItemDataRole.UserRole)))

    def _sync_buttons(self) -> None:
        busy = self.jobs.busy
        verdict = self._selected_verdict()
        is_project = verdict is not None and verdict.subject_kind == "project"
        can_apply = self.rebase_plan is not None and any(step.can_apply for step in self.rebase_plan.steps)
        ticked = bool(self.ticked())
        self.audit_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.preview_button.setEnabled(ticked and not busy)
        self.apply_button.setEnabled(can_apply and not busy)
        self.open_button.setEnabled(is_project and not busy)
        self.export_button.setEnabled(self.audit is not None and not busy)
        # Buttons appear when they have something to work on.
        self.cancel_button.setVisible(busy)
        self.preview_button.setVisible(self.audit is not None and any(item.rebasable for item in self.audit.verdicts))
        self.apply_button.setVisible(can_apply)
        self.open_button.setVisible(is_project)
        self.export_button.setVisible(self.audit is not None)
        highlight_next_step(
            (self.audit_button, self.preview_button, self.apply_button),
            self.apply_button if can_apply else self.preview_button if ticked else self.audit_button,
        )

    def _ticks_changed(self) -> None:
        self.rebase_plan = None  # the preview no longer matches the selection
        self._sync_buttons()

    def _stamp(self) -> tuple:
        from cdmw.services.dmm_inventory_service import loadout_stamp

        return loadout_stamp(self._get_game_root(), self._get_dmm_folder())

    def refresh_if_needed(self) -> None:
        """Audit on the first visit, and again after the folders, DMM's settings or its mount changed."""

        if self.jobs.busy:
            return
        if not str(self._get_game_root() or "").strip():
            self._set_status(self.tr("Choose the Crimson Desert game folder."))
        elif self._audited_for != self._stamp():
            self.start_audit()

    def start_audit(self) -> None:
        game = str(self._get_game_root() or "").strip()
        dmm = str(self._get_dmm_folder() or "").strip()
        draft_root = str(self._get_draft_root() or "")
        self._audited_for = self._stamp()
        self.rebase_plan = None

        def job(stop, log):
            from cdmw.services.dmm_inventory_service import read_dmm_inventory
            from cdmw.services.patch_health_service import audit_loadout, health_context

            from cdmw.services.cdmwproj_service import list_workspaces

            projects = [item.folder for item in list_workspaces(draft_root) if item.available] if draft_root else []
            log("Reading the game build...")
            context = health_context(game or None, stop_event=stop)
            inventory = read_dmm_inventory(game or None, dmm_folder=dmm, stop_event=stop)
            return "audit", (context, audit_loadout(context, inventory=inventory, project_dirs=projects,
                                                    stop_event=stop, on_log=log))

        self._set_status(self.tr("Checking your mods..."))
        self.jobs.start("audit", job)

    def start_preview(self) -> None:
        if self.audit is None or self.context is None:
            return
        audit, context, keys = self.audit, self.context, tuple(self.ticked())

        def job(stop, _log):
            from cdmw.services.patch_health_service import plan_batch_rebase

            return "preview", plan_batch_rebase(audit, context, keys, stop_event=stop)

        self._set_status(self.tr("Preparing the preview..."))
        self.jobs.start("preview", job)

    def start_apply(self) -> None:
        if self.rebase_plan is None or self.context is None:
            return
        plan, context = self.rebase_plan, self.context

        def job(stop, log):
            from cdmw.services.patch_health_service import apply_batch_rebase

            return "applied", apply_batch_rebase(plan, context, stop_event=stop, on_log=log)

        self._set_status(self.tr("Rebuilding..."))
        self.jobs.start("apply", job, commits=True)

    def _job_finished(self, _generation: int, _name: str, result: object) -> None:
        kind, payload = result
        if kind == "audit":
            self.context, self.audit = payload
            self._populate()
            counts = self.audit.counts()
            self._set_status(self.tr("{healthy} up to date, {rebasable} CDMW can update, {stale} to check, {broken} "
                                     "that do not fit, {third} from others.").format(
                healthy=counts["verified_healthy"], rebasable=counts["auto_rebasable"],
                stale=counts["stale_review_needed"], broken=counts["incompatible"],
                third=counts["unverified_third_party"]))
        elif kind == "preview":
            self.rebase_plan = payload
            lines = []
            for step in payload.steps:
                lines.append(f"{step.name}:")
                lines.extend(f"  {status}: {path}" for path, status in step.files if status != "same")
                lines.extend(f"  ! {reason}" for reason in step.reasons)
            lines.extend(f"Skipped {name}: {why}" for name, why in payload.skipped)
            self.details.setPlainText("\n".join(lines))
            self._set_status(self.tr("Review the changes, then click Update Mods."))
        elif kind == "applied":
            self.rebase_plan = None
            self.details.setPlainText("\n".join(f"{item.name}: {item.message}" for item in payload))
            failed = [item.name for item in payload if not item.ok]
            if failed:
                self._set_status(self.tr("Not updated: {names}. The details say why.").format(
                    names=", ".join(failed)), True)
            else:
                self._set_status(self.tr("Update finished. Click Check My Mods to confirm."))
        self._sync_buttons()

    def _populate(self) -> None:
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            banners = list(self.audit.banners)
            self.banner.setText("\n".join(banners))
            self.banner.setVisible(bool(banners))
            for verdict in self.audit.verdicts:
                item = QTreeWidgetItem([verdict.name, self.tr(_STATE.get(verdict.tier, verdict.label)),
                                        self.tr(_KIND.get(verdict.subject_kind, verdict.subject_kind))])
                item.setToolTip(1, self.tr(verdict.label))
                item.setData(0, Qt.ItemDataRole.UserRole, verdict.key)
                if verdict.rebasable:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(0, Qt.CheckState.Unchecked)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                self.tree.addTopLevelItem(item)
        finally:
            self.tree.blockSignals(False)

    def _show_details(self) -> None:
        verdict = self._selected_verdict()
        if verdict is None:
            self._sync_buttons()
            return
        lines = [f"{self.tr(_STATE.get(verdict.tier, verdict.label))} ({self.tr(verdict.label)})", *verdict.reasons]
        if verdict.heuristics:
            lines += ["", self.tr("Signs CDMW saw, not a verdict:"), *verdict.heuristics]
        self.details.setPlainText("\n".join(lines))
        self._sync_buttons()

    def _open_failing(self) -> None:
        verdict = self._selected_verdict()
        if verdict is not None and verdict.folder:
            self.open_project_requested.emit(Path(verdict.folder))

    def report(self) -> dict:
        from cdmw.services.patch_health_service import health_report

        return health_report(self.audit, game_root=str(self._get_game_root() or ""),
                             dmm_root=str(self._get_dmm_folder() or ""))

    def _export(self) -> None:
        if self.audit is None:
            return
        target, _chosen = QFileDialog.getSaveFileName(self, self.tr("Export the report"),
                                                      "cdmw-patch-health.md",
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


__all__ = ["PatchHealthPage"]
