"""Batch & Configs: the batch replacer (milestone M2) and the read-only sound config viewer."""

from __future__ import annotations

from PySide6.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from cdmw.ui.audio_studio.config_page import SoundConfigPage


class BatchAndConfigsPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioBatchPage")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.inner_tabs = QTabWidget(self)
        self.inner_tabs.setObjectName("audioStudioBatchTabs")
        self.config_page = SoundConfigPage(studio)
        self.inner_tabs.addTab(self.config_page, "Sound Configs")
        layout.addWidget(self.inner_tabs)


__all__ = ["BatchAndConfigsPage"]
