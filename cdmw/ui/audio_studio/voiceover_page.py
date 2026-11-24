"""Voiceover & Script (filled in by milestone M2)."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from cdmw.ui.audio_studio.audition import AuditionPanel


class VoiceoverPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioVoiceoverPage")
        layout = QVBoxLayout(self)
        label = QLabel("Voiceover & Script lists the game's voice lines with their subtitles.")
        label.setObjectName("HintLabel")
        label.setWordWrap(True)
        layout.addWidget(label)
        layout.addStretch(1)
        self.audition = AuditionPanel(self)
        layout.addWidget(self.audition)

    def open_wem(self, path: str) -> None:
        from cdmw.services.audio_studio_service import AuditionRequest

        self.studio.audition_request(self, AuditionRequest(wem_path=path), path.rsplit("/", 1)[-1])


__all__ = ["VoiceoverPage"]
