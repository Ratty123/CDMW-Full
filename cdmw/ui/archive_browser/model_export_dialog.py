"""One window for exporting models from Browse Archives: which models, and as what."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

FORMAT_SETTING = "archive/model_export_format"
FORMATS = (
    ("glb", "GLB", "For Blender and most 3D programs. Includes the skeleton when the game has one for this model."),
    ("fbx", "FBX", "For programs that do not open GLB. Includes the skeleton when the game has one for this model."),
    ("obj", "OBJ", "Shape and textures only, with the mesh's original vertex positions."),
)


@dataclass(frozen=True, slots=True)
class ModelExportChoice:
    export_format: str
    selected_models: bool = False
    neutral_appearance: bool = False


class ModelExportDialog(QDialog):
    """Asks the format, one model or every selected one, and OBJ's neutral appearance."""

    def __init__(self, model_name: str, *, selected_count: int = 0, selected_more: bool = False,
                 can_bake_neutral: bool = False, export_format: str = "glb", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ArchiveModelExportDialog")
        self.setWindowTitle("Export Model")
        self.setMinimumWidth(420)
        self._can_bake_neutral = bool(can_bake_neutral)
        layout = QVBoxLayout(self)

        self.models_group = QGroupBox("What")
        models = QVBoxLayout(self.models_group)
        self.one_radio = QRadioButton(model_name)
        self.one_radio.setObjectName("modelExportOneRadio")
        self.all_radio = QRadioButton(
            "All selected models" if selected_more else f"All selected models ({selected_count:,})")
        self.all_radio.setObjectName("modelExportSelectedRadio")
        self.all_radio.setToolTip("Each model goes into its own folder, with a report at the end.")
        models.addWidget(self.one_radio)
        models.addWidget(self.all_radio)
        several = selected_more or selected_count > 1
        self.models_group.setVisible(several)
        (self.all_radio if several else self.one_radio).setChecked(True)
        layout.addWidget(self.models_group)

        format_group = QGroupBox("Format")
        formats = QVBoxLayout(format_group)
        self.format_buttons = QButtonGroup(self)
        self.format_radios: dict[str, QRadioButton] = {}
        for key, label, tooltip in FORMATS:
            radio = QRadioButton(label)
            radio.setObjectName(f"modelExport{label.title()}Radio")
            radio.setToolTip(tooltip)
            self.format_buttons.addButton(radio)
            self.format_radios[key] = radio
            formats.addWidget(radio)
        self.format_radios.get(export_format, self.format_radios["glb"]).setChecked(True)
        self.neutral_checkbox = QCheckBox("Use the character's neutral appearance")
        self.neutral_checkbox.setObjectName("modelExportNeutralCheck")
        self.neutral_checkbox.setToolTip("Bake the character's neutral appearance into the OBJ.")
        formats.addWidget(self.neutral_checkbox)
        layout.addWidget(format_group)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.export_button = buttons.addButton("Export...", QDialogButtonBox.ButtonRole.AcceptRole)
        self.export_button.setObjectName("modelExportButton")
        self.export_button.setProperty("primaryAction", True)
        self.export_button.setToolTip("Choose a folder and export.")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setAutoDefault(False)
        self.export_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.format_buttons.buttonToggled.connect(lambda *_: self._sync())
        self.one_radio.toggled.connect(lambda _checked: self._sync())
        self._sync()

    def _sync(self) -> None:
        # Only an OBJ of one character model has a neutral appearance to choose.
        self.neutral_checkbox.setVisible(
            self._can_bake_neutral and self.format_radios["obj"].isChecked() and not self.all_radio.isChecked())

    def choice(self) -> ModelExportChoice:
        export_format = next(key for key, radio in self.format_radios.items() if radio.isChecked())
        everything = self.all_radio.isChecked()
        return ModelExportChoice(
            export_format, everything,
            self._can_bake_neutral and export_format == "obj" and not everything and self.neutral_checkbox.isChecked())


__all__ = ["FORMAT_SETTING", "ModelExportChoice", "ModelExportDialog"]
