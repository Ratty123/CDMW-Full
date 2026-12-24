"""Archive workspace layout assembly."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSplitter

from cdmw.ui.page_header import page_layout


class ArchiveWorkspaceLayoutMixin:
    """Build the archive workspace in its owning widget."""


    def _build_archive_browser_shell_tab(self, pump_startup_splash: Callable[[str], None]) -> None:
        self.shell.archive_browser_tab = self
        archive_tab_layout = page_layout(self)
        pump_startup_splash("Preparing archive browser...")

        self.archive_splitter = QSplitter(Qt.Horizontal)
        self.archive_splitter.setChildrenCollapsible(False)

        self._build_archive_warmup_overlay(archive_tab_layout)
        self._build_archive_controls_panel(pump_startup_splash)
        self._build_archive_files_panel()
        self._build_archive_preview_panel()

        self.archive_splitter.setStretchFactor(0, 0)
        self.archive_splitter.setStretchFactor(1, 0)
        self.archive_splitter.setStretchFactor(2, 1)
        from cdmw.ui.archive_browser.command_strip import build_archive_command_strip
        build_archive_command_strip(self, self)
        from cdmw.ui.archive_browser.list_sizing import ArchiveListSizer

        self.archive_list_sizer = ArchiveListSizer(
            self, self.archive_splitter, self.archive_tree,
            measure=self.shell._measure_archive_tree_content_widths,
        )
        self.archive_list_sizer.fit_pane()
        # Its action buttons are registry commands as well (P12).
        from cdmw.ui.archive_browser.browse_commands import install_browse_commands

        install_browse_commands(self)
        # Remove What an Older CDMW Installed... and Restore Backup..., both user-only commands.
        from cdmw.ui.archive_browser.old_install_removal import install_old_install_removal

        install_old_install_removal(self)
        # Speed Tuning (experimental) as a command, so the palette and AI tools reach it.
        from cdmw.ui.archive_browser.speed_tuning_actions import install_speed_tuning_command

        install_speed_tuning_command(self)


__all__ = ["ArchiveWorkspaceLayoutMixin"]
