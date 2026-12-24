"""Texture workflow setup overview section construction."""

from __future__ import annotations

from PySide6.QtWidgets import QGroupBox, QPushButton, QVBoxLayout, QWidget

from cdmw.ui.widgets import CollapsibleSection
from cdmw.ui.wrapping_layout import WrappingLayout


class TextureWorkflowSetupOverviewPanelMixin:
    """Build first-run setup controls."""

    def _build_texture_workflow_setup_overview_section(self) -> None:
        self.setup_section = CollapsibleSection("Setup", expanded=False)
        setup_group = QWidget()
        setup_layout = QVBoxLayout(setup_group)
        setup_layout.setContentsMargins(0, 0, 0, 0)
        setup_layout.setSpacing(8)

        setup_workspace_group = QGroupBox("Workspace")
        setup_workspace_layout = WrappingLayout(setup_workspace_group)
        setup_workspace_layout.setContentsMargins(10, 10, 10, 10)
        setup_workspace_layout.setSpacing(8)
        self.init_workspace_button = QPushButton("Init Workspace")
        self.init_workspace_button.setToolTip(
            "Recommended first run: put the portable EXE in its own folder, set the game folder under Settings > Paths, "
            "then click Init Workspace. The bundled DirectXTex/native DDS tools need no setup."
        )
        self.create_folders_button = QPushButton("Create Folders")
        self.create_folders_button.setToolTip("Make the texture folders set under Settings > Paths that do not exist yet.")
        self.open_texture_editor_button = QPushButton("Open in Textures")
        for button in (self.init_workspace_button, self.create_folders_button, self.open_texture_editor_button):
            setup_workspace_layout.addWidget(button)

        setup_tools_group = QGroupBox("External Tools")
        setup_tools_layout = WrappingLayout(setup_tools_group)
        setup_tools_layout.setContentsMargins(10, 10, 10, 10)
        setup_tools_layout.setSpacing(8)
        self.download_chainner_button = QPushButton("Open chaiNNer Download Page")
        self.download_chainner_button.setToolTip("Open the official chaiNNer download page in your default browser.")
        self.download_ncnn_button = QPushButton("Open Real-ESRGAN NCNN Download Page")
        self.download_ncnn_button.setToolTip("Open the official Real-ESRGAN NCNN releases page in your default browser.")
        self.import_ncnn_models_button = QPushButton("Import NCNN Models")
        self.import_ncnn_models_button.setToolTip(
            "Import NCNN models from a folder, zip, or files that contain matching .param + .bin pairs."
        )
        for button in (self.download_chainner_button, self.download_ncnn_button, self.import_ncnn_models_button):
            setup_tools_layout.addWidget(button)

        setup_layout.addWidget(setup_workspace_group)
        setup_layout.addWidget(setup_tools_group)

        self.setup_section.body_layout.addWidget(setup_group)


__all__ = ["TextureWorkflowSetupOverviewPanelMixin"]
