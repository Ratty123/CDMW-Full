from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Dict

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPalette, QPen

from cdmw.constants import (
    DEFAULT_UI_DATA_FONT_SIZE,
    DEFAULT_UI_DENSITY,
    DEFAULT_UI_FONT_SIZE,
    DEFAULT_UI_THEME,
)

from cdmw.ui.theme_schemes import UI_THEME_SCHEMES


def get_theme(key: str) -> Dict[str, str]:
    return UI_THEME_SCHEMES.get(key, UI_THEME_SCHEMES[DEFAULT_UI_THEME])


def build_app_palette(theme_key: str) -> QPalette:
    theme = get_theme(theme_key)
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(theme["window"]))
    palette.setColor(QPalette.WindowText, QColor(theme["text"]))
    palette.setColor(QPalette.Base, QColor(theme["field"]))
    palette.setColor(QPalette.AlternateBase, QColor(theme["field_alt"]))
    palette.setColor(QPalette.Light, QColor(theme["surface_alt"]))
    palette.setColor(QPalette.Midlight, QColor(theme["border"]))
    palette.setColor(QPalette.Mid, QColor(theme["border"]))
    palette.setColor(QPalette.Dark, QColor(theme["border_strong"]))
    palette.setColor(QPalette.ToolTipBase, QColor(theme["surface"]))
    palette.setColor(QPalette.ToolTipText, QColor(theme["text_strong"]))
    palette.setColor(QPalette.Text, QColor(theme["text"]))
    palette.setColor(QPalette.Button, QColor(theme["button"]))
    palette.setColor(QPalette.ButtonText, QColor(theme["text_strong"]))
    palette.setColor(QPalette.BrightText, QColor(theme["accent_text"]))
    palette.setColor(QPalette.Highlight, QColor(theme["accent"]))
    palette.setColor(QPalette.HighlightedText, QColor(theme["accent_text"]))
    palette.setColor(QPalette.PlaceholderText, QColor(theme["text_muted"]))
    palette.setColor(QPalette.Link, QColor(theme["accent"]))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(theme["button_disabled_text"]))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(theme["button_disabled_text"]))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor(theme["button_disabled_text"]))
    return palette


def _settings_navigation_stylesheet(theme: Dict[str, str]) -> str:
    return f"""
    QWidget#SettingsSectionNavPanel {{
        background: {theme["field_alt"]};
        border: none;
        border-right: 1px solid {theme["border"]};
    }}
    QListWidget#SettingsSectionNav {{
        background: transparent;
        border: none;
        border-radius: 0px;
        padding: 6px 6px;
        outline: 0;
    }}
    QListWidget#SettingsSectionNav::item {{
        background: transparent;
        color: {theme["text"]};
        border: 1px solid transparent;
        border-radius: 4px;
        margin: 1px 0px;
        padding: 5px 8px;
    }}
    QListWidget#SettingsSectionNav::item:hover {{
        background: {theme["button_hover"]};
        border-color: {theme["border"]};
        color: {theme["text_strong"]};
    }}
    QListWidget#SettingsSectionNav::item:selected {{
        background: {theme["accent_soft"]};
        border: 1px solid {theme["accent"]};
        color: {theme["text_strong"]};
        font-weight: 600;
    }}
    QListWidget#SettingsSectionNav::item:selected:!active {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
    }}
    """


def _app_shell_stylesheet(theme: Dict[str, str], metrics: Dict[str, int]) -> str:
    return f"""
    QWidget {{
        color: {theme["text"]};
    }}
    QMainWindow, QWidget#AppRoot {{
        background: {theme["window"]};
    }}
    QMenuBar {{
        background: {theme["surface"]};
        color: {theme["text"]};
        border-bottom: 1px solid {theme["border"]};
        padding: 0 4px;
    }}
    QMenuBar::item {{
        background: transparent;
        padding: {metrics["menu_pad_y"]}px {metrics["menu_pad_x"]}px;
        border-radius: 4px;
    }}
    QMenuBar::item:selected {{
        background: {theme["button_hover"]};
    }}
    QMenu {{
        background: {theme["surface"]};
        color: {theme["text"]};
        border: 1px solid {theme["border_strong"]};
        padding: 4px;
    }}
    QMenu::item {{
        padding: {metrics["menu_item_pad_y"]}px 16px {metrics["menu_item_pad_y"]}px {metrics["menu_item_pad_x"]}px;
        border-radius: 4px;
    }}
    QMenu::item:selected {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
    }}
    QMenu::item:disabled {{
        color: {theme["button_disabled_text"]};
        background: transparent;
    }}
    QMenu::item:!enabled {{
        color: {theme["button_disabled_text"]};
        background: transparent;
    }}
    QMenu::item:selected:disabled {{
        color: {theme["button_disabled_text"]};
        background: {theme["surface_alt"]};
    }}
    QMenu::item:disabled:selected {{
        color: {theme["button_disabled_text"]};
        background: {theme["surface_alt"]};
    }}
    QMenu::item:selected:!enabled {{
        color: {theme["button_disabled_text"]};
        background: {theme["surface_alt"]};
    }}
    QMenu::item:!enabled:selected {{
        color: {theme["button_disabled_text"]};
        background: {theme["surface_alt"]};
    }}
    QLabel, QCheckBox, QToolButton {{
        background: transparent;
    }}
    QFrame#MeshEditorActionBar QToolButton:checked {{
        color: {theme["accent_text"]};
        background: {theme["accent"]};
        border: 1px solid {theme["accent"]};
    }}
    QFrame#MeshEditorActionBar QToolButton:checked:hover:enabled {{
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
        border-color: {theme["accent"]};
    }}
    QToolButton#ArchiveActionMenuButton,
    QToolButton#MeshEditorRunValidationReportButton,
    QToolButton#MeshEditorExportMeshFileButton,
    QToolButton#MeshEditorBuildModButton,
    QToolButton#MeshEditorInstallOverlayButton,
    QToolButton#MeshEditorRestoreOverlayButton,
    QToolButton#MeshEditorCloseSessionButton {{
        background: {theme["button"]};
        color: {theme["text"]};
        border: 1px solid {theme["button_border"]};
        border-radius: 4px;
        padding: {metrics["button_pad_y"]}px {metrics["button_pad_x"]}px;
    }}
    QToolButton#ArchiveActionMenuButton:hover,
    QToolButton#MeshEditorRunValidationReportButton:hover,
    QToolButton#MeshEditorExportMeshFileButton:hover,
    QToolButton#MeshEditorBuildModButton:hover,
    QToolButton#MeshEditorInstallOverlayButton:hover,
    QToolButton#MeshEditorRestoreOverlayButton:hover,
    QToolButton#MeshEditorCloseSessionButton:hover {{
        background: {theme["button_hover"]};
    }}
    QToolButton#ArchiveActionMenuButton:pressed,
    QToolButton#MeshEditorRunValidationReportButton:pressed,
    QToolButton#MeshEditorExportMeshFileButton:pressed,
    QToolButton#MeshEditorBuildModButton:pressed,
    QToolButton#MeshEditorInstallOverlayButton:pressed,
    QToolButton#MeshEditorRestoreOverlayButton:pressed,
    QToolButton#MeshEditorCloseSessionButton:pressed {{
        background: {theme["button_pressed"]};
    }}
    QToolButton#ArchiveActionMenuButton:disabled,
    QToolButton#MeshEditorRunValidationReportButton:disabled,
    QToolButton#MeshEditorExportMeshFileButton:disabled,
    QToolButton#MeshEditorBuildModButton:disabled,
    QToolButton#MeshEditorInstallOverlayButton:disabled,
    QToolButton#MeshEditorRestoreOverlayButton:disabled,
    QToolButton#MeshEditorCloseSessionButton:disabled {{
        color: {theme["button_disabled_text"]};
        background: {theme["button_disabled"]};
        border-color: {theme["border"]};
    }}
    QFrame#MeshEditorEntryBar {{
        border-radius: 0px;
        border: none;
        border-bottom: 1px solid {theme["border"]};
    }}
    QFrame#MeshEditorEntryBar QPushButton,
    QFrame#MeshEditorEntryBar QPushButton:checked,
    QFrame#MeshEditorEntryBar QToolButton,
    QToolButton#MeshEditorCloseSessionButton,
    QPushButton#MeshEditorHairMenu {{
        border-radius: 4px;
        padding: 2px 8px;
        min-height: 18px;
    }}
    QFrame#MeshEditorDraftChoiceCard QPushButton {{
        border-radius: 4px;
        padding: {metrics["button_pad_y"]}px {metrics["button_pad_x"]}px;
    }}
    QPushButton#MeshEditorHairMenu {{
        font-weight: 600;
    }}
    """


def _app_section_stylesheet(theme: Dict[str, str], metrics: Dict[str, int]) -> str:
    return f"""
    QWidget#FlatSectionPanel {{
        background: {theme["surface"]};
    }}
    QWidget#FlatSectionHeader {{
        background: transparent;
    }}
    QLabel#FlatSectionTitle {{
        color: {theme["text_strong"]};
        font-weight: 600;
        background: transparent;
        padding: 0px {metrics["group_title_pad_x"] + 2}px 1px {metrics["group_title_pad_x"] + 2}px;
        border: none;
    }}
    QFrame#FlatSectionBody {{
        background: {theme["surface"]};
        border: 1px solid {theme["border"]};
        border-radius: 5px;
    }}
    QWidget#EmptyStatePanel {{
        background: {theme["preview_bg"]};
        border: 1px dashed {theme["border_strong"]};
        border-radius: 5px;
    }}
    QLabel#EmptyStateTitle {{
        color: {theme["text_strong"]};
        font-weight: 600;
        background: transparent;
    }}
    QLabel#EmptyStateDetail {{
        color: {theme["text_muted"]};
        background: transparent;
    }}
    QGroupBox {{
        border: 1px solid {theme["border"]};
        border-radius: 5px;
        margin-top: {max(18, metrics["group_margin_top"] + 5)}px;
        padding-top: {max(10, metrics["group_pad_top"] + 1)}px;
        font-weight: 600;
        background: {theme["surface"]};
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 14px;
        top: 0px;
        margin: 0px;
        padding: 0px {metrics["group_title_pad_x"] + 2}px 1px {metrics["group_title_pad_x"] + 2}px;
        color: {theme["text_strong"]};
        background: transparent;
    }}
    QToolButton#SectionToggle {{
        text-align: left;
        background: {theme["surface_alt"]};
        color: {theme["text_strong"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
        padding: {metrics["section_pad_y"]}px {metrics["section_pad_x"]}px;
        font-weight: 600;
    }}
    QToolButton#SectionToggle:hover {{
        background: {theme["button_hover"]};
    }}
    QToolButton#SectionToggle:checked {{
        background: {theme["button"]};
    }}
    QToolButton#EditorToolButton {{
        background: {theme["button"]};
        color: {theme["text"]};
        border: 1px solid {theme["button_border"]};
        border-radius: 4px;
    }}
    QToolButton#EditorToolButton:hover:enabled {{
        background: {theme["button_hover"]};
        border-color: {theme["accent"]};
    }}
    QToolButton#EditorToolButton:checked {{
        background: {theme["accent"]};
        color: {theme["accent_text"]};
        border-color: {theme["accent"]};
    }}
    QToolButton#EditorToolButton:checked:hover {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
        border-color: {theme["accent"]};
    }}
    QToolButton#EditorToolButton:disabled {{
        background: {theme["button_disabled"]};
        color: {theme["button_disabled_text"]};
        border-color: {theme["border"]};
    }}
    QFrame#SectionBody {{
        border: 1px solid {theme["border"]};
        border-radius: 5px;
        background: {theme["surface"]};
    }}
    """


def _app_workflow_stylesheet(theme: Dict[str, str], role_text: Dict[str, str]) -> str:
    return f"""
    QFrame#WorkflowProfilePanel {{
        background: {theme["field_alt"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
    }}
    QFrame#WorkflowProfilePanel[profileRole="identity"] {{
        border-left: 3px solid #38bdf8;
    }}
    QFrame#WorkflowProfilePanel[profileRole="dds"] {{
        border-left: 3px solid #22c55e;
    }}
    QFrame#WorkflowProfilePanel[profileRole="ncnn"] {{
        border-left: 3px solid #a78bfa;
    }}
    QFrame#WorkflowProfilePanel[profileRole="correction"] {{
        border-left: 3px solid #f59e0b;
    }}
    QLabel#WorkflowProfilePanelTitle {{
        font-weight: 700;
        background: transparent;
    }}
    QLabel#WorkflowProfilePanelTitle[profileRole="identity"] {{
        color: {role_text["identity"]};
    }}
    QLabel#WorkflowProfilePanelTitle[profileRole="dds"] {{
        color: {role_text["dds"]};
    }}
    QLabel#WorkflowProfilePanelTitle[profileRole="ncnn"] {{
        color: {role_text["ncnn"]};
    }}
    QLabel#WorkflowProfilePanelTitle[profileRole="correction"] {{
        color: {role_text["correction"]};
    }}
    QLabel#WorkflowProfileFieldLabel {{
        color: {theme["text_strong"]};
        background: transparent;
        font-weight: 600;
    }}
    QFrame#DdsFlowPanel {{
        background: {theme["field_alt"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 5px;
    }}
    QFrame#DdsFlowRow {{
        background: {theme["surface"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
    }}
    QLabel#DdsFlowChip {{
        border-radius: 5px;
        background: {theme["text_muted"]};
    }}
    QLabel#DdsFlowChip[flowRole="source"] {{
        background: #38bdf8;
    }}
    QLabel#DdsFlowChip[flowRole="final"] {{
        background: #22c55e;
    }}
    QLabel#DdsFlowChip[flowRole="dds"] {{
        background: #f59e0b;
    }}
    QLabel#DdsFlowChip[flowRole="note"] {{
        background: #f87171;
    }}
    QLabel#DdsFlowTitle {{
        color: {theme["text_strong"]};
        background: transparent;
        font-weight: 700;
    }}
    QLabel#DdsFlowValue {{
        color: {theme["text"]};
        background: {theme["field"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
        padding: 4px 6px;
    }}
    QFrame#GuidancePanel {{
        background: transparent;
        border: 1px solid {theme["border"]};
        border-radius: 4px;
    }}
    QFrame#GuidanceRow {{
        background: transparent;
        border: none;
        border-radius: 0px;
    }}
    QFrame#GuidanceRow[guidanceRole="warning"],
    QFrame#GuidanceRow[guidanceRole="override"] {{
        background: {theme["warning_bg"]};
        border: 1px solid {theme["warning_border"]};
        border-radius: 4px;
    }}
    QLabel#GuidanceChip {{
        border-radius: 5px;
        background: {theme["text_muted"]};
    }}
    QLabel#GuidanceChip[guidanceRole="summary"],
    QLabel#GuidanceChip[guidanceRole="scope"] {{
        background: #38bdf8;
    }}
    QLabel#GuidanceChip[guidanceRole="upscaled"],
    QLabel#GuidanceChip[guidanceRole="scale"] {{
        background: #22c55e;
    }}
    QLabel#GuidanceChip[guidanceRole="copied"],
    QLabel#GuidanceChip[guidanceRole="tile"] {{
        background: #a78bfa;
    }}
    QLabel#GuidanceChip[guidanceRole="rules"],
    QLabel#GuidanceChip[guidanceRole="correction"] {{
        background: #f59e0b;
    }}
    QLabel#GuidanceChip[guidanceRole="override"],
    QLabel#GuidanceChip[guidanceRole="warning"] {{
        background: #f87171;
    }}
    QLabel#GuidanceTitle {{
        color: {theme["text_strong"]};
        background: transparent;
        font-weight: 700;
    }}
    QLabel#GuidanceValue {{
        color: {theme["text"]};
        background: transparent;
        border: none;
        padding: 1px 0px;
    }}
    QFrame#GuidanceRow[guidanceRole="warning"] QLabel#GuidanceValue,
    QFrame#GuidanceRow[guidanceRole="override"] QLabel#GuidanceValue {{
        color: {theme["warning_text"]};
        background: transparent;
        border: none;
    }}
    """


def _app_controls_stylesheet(theme: Dict[str, str], metrics: Dict[str, int]) -> str:
    return f"""
    QLineEdit, QPlainTextEdit, QTextBrowser, QComboBox, QSpinBox,
    QAbstractSpinBox[cleanField="true"] {{
        background: {theme["field"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 4px;
        padding: {metrics["field_pad_y"]}px {metrics["field_pad_x"]}px;
        selection-background-color: {theme["accent"]};
        selection-color: {theme["accent_text"]};
    }}
    QAbstractSpinBox[cleanField="true"] {{
        padding: 2px 8px;
    }}
    QAbstractSpinBox[cleanField="true"]::up-button,
    QAbstractSpinBox[cleanField="true"]::down-button {{
        width: 0px;
        border: none;
    }}
    QAbstractSpinBox[cleanField="true"][inCell="true"] {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 3px;
        margin: 0px 6px;
    }}
    QAbstractSpinBox[cleanField="true"][inCell="true"]:hover {{
        border: 1px solid {theme["border_strong"]};
        background: {theme["field"]};
    }}
    QAbstractSpinBox[cleanField="true"][inCell="true"]:focus {{
        border: 1px solid {theme["accent"]};
        background: {theme["field"]};
    }}
    QSlider[cleanSlider="true"]::groove:horizontal {{
        height: 4px;
        border-radius: 2px;
        background: {theme["field"]};
        border: 1px solid {theme["border_strong"]};
    }}
    QSlider[cleanSlider="true"]::sub-page:horizontal {{
        height: 4px;
        border-radius: 2px;
        background: {theme["accent"]};
    }}
    QSlider[cleanSlider="true"]::handle:horizontal {{
        width: 12px;
        height: 12px;
        margin: -5px 0px;
        border-radius: 7px;
        background: {theme["text_strong"]};
        border: 1px solid {theme["border_strong"]};
    }}
    QSlider[cleanSlider="true"]::handle:horizontal:hover {{
        background: {theme["accent"]};
    }}
    QSlider[cleanSlider="true"]::sub-page:horizontal:disabled,
    QSlider[cleanSlider="true"]::handle:horizontal:disabled {{
        background: {theme["button_disabled_text"]};
    }}
    QComboBox {{
        padding-right: 24px;
        combobox-popup: 0;
    }}
    QComboBox::drop-down {{
        border: none;
        width: 22px;
    }}
    QComboBox QAbstractItemView {{
        background: {theme["field"]};
        color: {theme["text"]};
        border: 1px solid {theme["border_strong"]};
        selection-background-color: {theme["accent_soft"]};
        selection-color: {theme["text_strong"]};
    }}
    QListWidget, QTreeWidget {{
        background: {theme["field"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 4px;
        padding: 2px;
    }}
    {_settings_navigation_stylesheet(theme)}
    QScrollArea {{
        border: none;
        background: transparent;
    }}
    QAbstractScrollArea {{
        background: transparent;
    }}
    QScrollArea#ArchiveControlsScroll,
    QWidget#ArchiveControlsViewport,
    QWidget#ArchiveControlsWrapper {{
        background: {theme["surface"]};
    }}
    QListWidget::item {{
        padding: {metrics["list_pad_y"] + 1}px {metrics["list_pad_x"]}px;
    }}
    QListWidget::item:selected,
    QTreeWidget::item:selected,
    QToolButton#MeshEditorRunValidationReportButton:pressed,
    QToolButton#MeshEditorExportMeshFileButton:pressed,
    QToolButton#MeshEditorBuildModButton:pressed,
    QToolButton#MeshEditorInstallOverlayButton:pressed,
    QToolButton#MeshEditorRestoreOverlayButton:pressed,
    QToolButton#MeshEditorCloseSessionButton:pressed {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
    }}
    QTreeWidget::item {{
        padding: {metrics["list_pad_y"]}px {metrics["list_pad_x"]}px;
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextBrowser:focus, QComboBox:focus, QSpinBox:focus,
    QAbstractSpinBox[cleanField="true"]:focus,
    QListWidget:focus,
    QTreeWidget:focus,
    QToolButton#MeshEditorRunValidationReportButton:hover:enabled,
    QToolButton#MeshEditorExportMeshFileButton:hover:enabled,
    QToolButton#MeshEditorBuildModButton:hover:enabled,
    QToolButton#MeshEditorInstallOverlayButton:hover:enabled,
    QToolButton#MeshEditorRestoreOverlayButton:hover:enabled,
    QToolButton#MeshEditorCloseSessionButton:hover:enabled,
    QToolButton#MeshEditorRunValidationReportButton:pressed,
    QToolButton#MeshEditorExportMeshFileButton:pressed,
    QToolButton#MeshEditorBuildModButton:pressed,
    QToolButton#MeshEditorInstallOverlayButton:pressed,
    QToolButton#MeshEditorRestoreOverlayButton:pressed,
    QToolButton#MeshEditorCloseSessionButton:pressed {{
        border: 1px solid {theme["accent"]};
    }}
    QHeaderView::section {{
        background: {theme["surface_alt"]};
        color: {theme["text_muted"]};
        border: none;
        border-right: 1px solid {theme["border"]};
        padding: {metrics["header_pad_y"]}px {metrics["header_pad_x"]}px;
    }}
    QPushButton {{
        background: {theme["button"]};
        border: 1px solid {theme["button_border"]};
        border-radius: 4px;
        padding: {metrics["button_pad_y"]}px {metrics["button_pad_x"]}px;
        min-height: {metrics["button_min_h"]}px;
    }}
    QPushButton:hover {{
        background: {theme["button_hover"]};
    }}
    QPushButton:pressed {{
        background: {theme["button_pressed"]};
    }}
    QPushButton:checked {{
        color: {theme["accent_text"]};
        background: {theme["accent"]};
        border-color: {theme["accent"]};
        font-weight: 600;
    }}
    QPushButton:checked:hover {{
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
        border-color: {theme["accent"]};
    }}
    QPushButton#EditorPrimaryButton, QPushButton[primaryAction="true"] {{
        color: {theme["accent_text"]};
        background: {theme["accent"]};
        border-color: {theme["accent"]};
        font-weight: 400;
    }}
    QPushButton#EditorPrimaryButton:hover:enabled, QPushButton[primaryAction="true"]:hover:enabled {{
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
        border-color: {theme["accent"]};
    }}
    QPushButton:disabled,
    QPushButton#EditorPrimaryButton:disabled,
    QPushButton[primaryAction="true"]:disabled {{
        color: {theme["button_disabled_text"]};
        background: {theme["button_disabled"]};
        border-color: {theme["border"]};
    }}
    """


def _settings_performance_stylesheet(theme: Dict[str, str], metrics: Dict[str, int]) -> str:
    return f"""
    QLabel#SettingsPerformanceOverview {{
        color: {theme["text_strong"]};
        background: {theme["field_alt"]};
        border: 1px solid {theme["border_strong"]};
        border-left: 3px solid {theme["accent"]};
        border-radius: 6px;
        padding: 9px 12px;
        font-weight: 600;
    }}
    QGroupBox#SettingsPerformanceCard {{
        color: {theme["text"]};
        background: {theme["surface"]};
        border: 1px solid {theme["border"]};
        border-radius: 6px;
        margin-top: 0px;
        padding: 22px 6px 6px 6px;
        font-weight: 400;
    }}
    QGroupBox#SettingsPerformanceCard::title {{
        subcontrol-origin: padding;
        subcontrol-position: top left;
        left: 10px;
        top: 5px;
        margin: 0px;
        padding: 0px 2px;
        color: {theme["text_muted"]};
        background: transparent;
        font-weight: 600;
    }}
    QFrame#SettingsPerformanceRow {{
        background: transparent;
        border: none;
        border-top: 1px solid {theme["border"]};
    }}
    QFrame#SettingsPerformanceRow[firstRow="true"] {{
        border-top: none;
    }}
    QLabel#SettingsPerformanceField {{
        color: {theme["text_strong"]};
        background: transparent;
        font-weight: 600;
    }}
    QLabel#SettingsPerformanceNote {{
        color: {theme["text_muted"]};
        background: transparent;
        font-weight: 400;
    }}
    """


_MARK_FOLDER = Path(tempfile.gettempdir()) / "cdmw-theme-marks"


def _draw_mark(kind: str, color: str, size: int) -> QImage:
    """One indicator mark on a transparent square, drawn in a 12-unit box scaled to `size`."""

    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.scale(size / 12.0, size / 12.0)
        if kind == "dot":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawEllipse(QPointF(6.0, 6.0), 2.6, 2.6)
        else:
            pen = QPen(QColor(color), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            if kind == "dash":
                path.moveTo(3.0, 6.0)
                path.lineTo(9.0, 6.0)
            else:
                path.moveTo(2.6, 6.3)
                path.lineTo(5.0, 8.7)
                path.lineTo(9.5, 3.5)
            painter.drawPath(path)
    finally:
        painter.end()
    return image


def _indicator_mark(kind: str, color: str) -> str:
    """Path of a check, dash or dot image in `color` for style sheets, with a @2x copy for HiDPI.

    Style sheets only take images from files, and the colour follows the theme, so the marks
    are drawn once per colour into a temp folder; a missing or unwritable file just leaves the
    indicator as a filled box, as before.
    """

    mark_folder = Path(tempfile.gettempdir()) / "cdmw-theme-marks"
    name = f"{kind}-{QColor(color).name(QColor.NameFormat.HexArgb).lstrip('#')}"
    path = mark_folder / f"{name}.png"
    try:
        if not path.is_file() or not (mark_folder / f"{name}@2x.png").is_file():
            mark_folder.mkdir(parents=True, exist_ok=True)
            _draw_mark(kind, color, 12).save(str(path), "PNG")
            _draw_mark(kind, color, 24).save(str(mark_folder / f"{name}@2x.png"), "PNG")
    except OSError:
        return ""
    return path.as_posix()


def _image_rule(kind: str, color: str) -> str:
    mark = _indicator_mark(kind, color)
    return f'image: url("{mark}");' if mark else ""


def _app_status_stylesheet(theme: Dict[str, str], metrics: Dict[str, int]) -> str:
    return f"""
    QLabel#ArchiveCacheStatusChip {{
        color: {theme["text"]};
        background: {theme["field_alt"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
        padding: 3px 6px;
    }}
    QPushButton#LiveLinkStatusChip {{
        color: {theme["text"]};
        background: {theme["field_alt"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
        padding: 3px 8px;
    }}
    QPushButton#LiveLinkStatusChip[healthState="healthy"],
    QPushButton#LiveLinkStatusChip[healthState="building"] {{
        color: {theme["accent"]};
        border-color: {theme["accent"]};
        font-weight: 600;
    }}
    QPushButton#LiveLinkStatusChip[healthState="unhealthy"] {{
        color: {theme["error"]};
        border-color: {theme["error"]};
        font-weight: 700;
    }}
    QLabel#HintLabel[healthState="healthy"] {{
        color: {theme["accent"]};
        border-color: {theme["accent"]};
        font-weight: 700;
    }}
    QLabel#HintLabel[healthState="building"] {{
        color: {theme["accent"]};
        border-color: {theme["accent"]};
        font-weight: 600;
    }}
    QLabel#HintLabel[healthState="missing"],
    QLabel#HintLabel[healthState="stale"] {{
        color: {theme["warning_text"]};
        border-color: {theme["warning_border"]};
        font-weight: 600;
    }}
    QLabel#HintLabel[healthState="unhealthy"] {{
        color: {theme["error"]};
        border-color: {theme["error"]};
        font-weight: 700;
    }}
    QCheckBox, QRadioButton {{
        spacing: 8px;
    }}
    QCheckBox::indicator, QGroupBox::indicator, QRadioButton::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 2px solid {theme["border_strong"]};
        background: {theme["field"]};
    }}
    QRadioButton::indicator {{
        border-radius: 10px;
    }}
    QCheckBox::indicator:checked, QGroupBox::indicator:checked, QRadioButton::indicator:checked {{
        background: {theme["accent"]};
        border: 2px solid {theme["accent"]};
    }}
    QCheckBox::indicator:checked, QGroupBox::indicator:checked {{
        {_image_rule("check", theme["accent_text"])}
    }}
    QRadioButton::indicator:checked {{
        {_image_rule("dot", theme["accent_text"])}
    }}
    QCheckBox::indicator:indeterminate {{
        background: {theme["accent"]};
        border: 2px solid {theme["accent"]};
        {_image_rule("dash", theme["accent_text"])}
    }}
    QCheckBox::indicator:hover, QGroupBox::indicator:hover, QRadioButton::indicator:hover,
    QCheckBox::indicator:focus, QGroupBox::indicator:focus, QRadioButton::indicator:focus {{
        border-color: {theme["text_strong"]};
    }}
    QCheckBox::indicator:disabled, QGroupBox::indicator:disabled, QRadioButton::indicator:disabled {{
        background: {theme["button_disabled"]};
        border-color: {theme["button_disabled_text"]};
    }}
    QCheckBox::indicator:checked:disabled, QGroupBox::indicator:checked:disabled,
    QRadioButton::indicator:checked:disabled {{
        background: {theme["button_disabled_text"]};
    }}
    QCheckBox::indicator:checked:disabled, QGroupBox::indicator:checked:disabled {{
        {_image_rule("check", theme["button_disabled"])}
    }}
    QRadioButton::indicator:checked:disabled {{
        {_image_rule("dot", theme["button_disabled"])}
    }}
    QTreeWidget#ScenePanelTree::indicator {{
        width: 12px;
        height: 12px;
        margin: 2px 4px 2px 0px;
        border-radius: 3px;
        border: 2px solid {theme["border_strong"]};
        background: {theme["field"]};
    }}
    QTreeWidget#ScenePanelTree::indicator:checked {{
        background: {theme["accent"]};
        border: 2px solid {theme["accent"]};
        {_image_rule("check", theme["accent_text"])}
    }}
    QTreeWidget#ScenePanelTree::indicator:indeterminate {{
        background: {theme["accent_soft"]};
        border: 2px solid {theme["accent"]};
    }}
    QTreeWidget#ScenePanelTree::indicator:hover {{
        border-color: {theme["text_strong"]};
    }}
    QProgressBar {{
        border: 1px solid {theme["border_strong"]};
        border-radius: 4px;
        background: {theme["field"]};
        font-weight: 600;
        text-align: center;
        min-height: {metrics["progress_min_h"]}px;
    }}
    QProgressBar::chunk {{
        border-radius: 3px;
        background: {theme["accent"]};
    }}
    QLabel#HintLabel {{
        color: {theme["text_muted"]};
        background: transparent;
    }}
    """ + _settings_performance_stylesheet(theme, metrics) + f"""
    QLabel#ArchivePreviewHealthLabel {{
        color: {theme["text_muted"]};
        background: transparent;
    }}
    QLabel#ArchivePreviewHealthLabel[working="true"] {{
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
        padding: 2px 6px;
        font-weight: 600;
    }}
    QLabel#ArchivePreviewHealthLabel[attention="true"] {{
        color: {theme["warning_text"]};
        background: {theme["warning_bg"]};
        border: 1px solid {theme["warning_border"]};
        border-radius: 4px;
        padding: 2px 6px;
        font-weight: 600;
    }}
    QLabel#WarningBadge {{
        color: {theme["warning_text"]};
        background: {theme["warning_bg"]};
        border: 1px solid {theme["warning_border"]};
        border-radius: 4px;
        padding: 4px 8px;
        font-weight: 600;
    }}
    QLabel#ActiveBadge {{
        color: {theme["accent_text"]};
        background: {theme["accent"]};
        border: 1px solid {theme["accent"]};
        border-radius: 4px;
        padding: 4px 8px;
        font-weight: 600;
    }}
    QLabel#WarningText {{
        color: {theme["warning_text"]};
        background: transparent;
    }}
    QLabel#WarningLabel {{
        color: {theme["warning_text"]};
        background: transparent;
    }}
    QLabel#CompactPathValue {{
        color: {theme["text_strong"]};
        background: transparent;
    }}
    """


def _app_feedback_stylesheet(theme: Dict[str, str]) -> str:
    return f"""
    QLabel#MetricChip {{
        color: {theme["text_strong"]};
        background: {theme["field_alt"]};
        border: 1px solid {theme["border"]};
        border-radius: 4px;
        padding: 3px 8px;
        font-weight: 600;
    }}
    QLabel#MetricChip[chipRole="format"],
    QLabel#MetricChip[chipRole="info"] {{
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
        border-color: {theme["accent"]};
    }}
    QLabel#MetricChip[chipRole="ready"] {{
        color: {theme["accent_text"]};
        background: {theme["accent"]};
        border-color: {theme["accent"]};
    }}
    QLabel#MetricChip[chipRole="warn"] {{
        color: {theme["warning_text"]};
        background: {theme["warning_bg"]};
        border-color: {theme["warning_border"]};
    }}
    QLabel#MetricChip[chipRole="block"] {{
        color: {theme["error"]};
        background: {theme["warning_bg"]};
        border-color: {theme["warning_border"]};
    }}
    QLabel#ItemFinderIconPreview,
    QLabel#DDSDetailThumbnail {{
        color: {theme["text_muted"]};
        background: {theme["preview_bg"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 6px;
    }}
    QPlainTextEdit#HkxLineNumbers {{
        color: {theme["text_muted"]};
        background: {theme["field_alt"]};
        border: 1px solid {theme["border"]};
    }}
    QFrame#AssignmentSummary {{
        background: {theme["surface_alt"]};
        border: 1px solid {theme["border"]};
        border-radius: 6px;
    }}
    QLabel#AssignmentTitle {{
        color: {theme["accent"]};
        background: transparent;
        font-weight: 600;
    }}
    QLabel#AssignmentWarning {{
        color: {theme["warning_text"]};
        background: transparent;
        font-weight: 600;
    }}
    QFrame#ArchiveSwapBanner {{
        background: {theme["warning_bg"]};
        border: 1px solid {theme["warning_border"]};
        border-radius: 4px;
    }}
    QLabel#ArchiveSwapBannerLabel {{
        color: {theme["warning_text"]};
        background: transparent;
    }}
    QLabel#StatusLabel {{
        color: {theme["text_muted"]};
        background: transparent;
    }}
    QLabel#StatusLabel[error="true"] {{
        color: {theme["error"]};
    }}
    QLabel#PreviewLabel {{
        border: 1px solid {theme["border_strong"]};
        border-radius: 5px;
        background: {theme["preview_bg"]};
        color: {theme["text_muted"]};
        padding: 8px;
    }}
    QFrame#MeshEditorDraftChoiceCard {{
        background: {theme["surface"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 6px;
    }}
    QFrame#MeshEditorDraftChoiceCard QLabel {{
        background: transparent;
        border: none;
    }}
    """


def _app_navigation_stylesheet(theme: Dict[str, str], metrics: Dict[str, int]) -> str:

    return f"""
    QTabWidget::pane {{
        border: 1px solid {theme["border"]};
        border-radius: 4px;
        background: {theme["surface"]};
        top: 0px;
    }}
    QTabBar::tab {{
        background: {theme["surface_alt"]};
        color: {theme["text_muted"]};
        padding: {metrics["tab_pad_top"]}px {metrics["tab_pad_x"]}px {metrics["tab_pad_bottom"]}px {metrics["tab_pad_x"]}px;
        min-height: {metrics["tab_min_h"]}px;
        border: 1px solid {theme["border"]};
        border-bottom: none;
        border-top-left-radius: 4px;
        border-top-right-radius: 4px;
        margin-right: 1px;
    }}
    QTabBar::tab:selected {{
        background: {theme["surface"]};
        color: {theme["text_strong"]};
        border-color: {theme["border_strong"]};
    }}
    QTabBar::tab:hover:!selected {{
        background: {theme["button_hover"]};
    }}
    QTabBar#MeshEditorDocumentTabs::tab {{
        padding: 3px 10px;
        min-height: 18px;
    }}
    QSplitter::handle {{
        background: transparent;
        border: none;
    }}
    QAbstractScrollArea::corner,
    QWidget#qt_scrollarea_hcontainer,
    QWidget#qt_scrollarea_vcontainer {{
        background: transparent;
        border: none;
    }}
    QScrollBar:vertical {{
        background: transparent;
        border: none;
        border-radius: 0px;
        width: 8px;
        margin: 2px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: {theme["border_strong"]};
        border: none;
        min-height: 28px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {theme["border_strong"]};
        border: none;
    }}
    QScrollBar::handle:vertical:pressed {{
        background: {theme["accent"]};
        border: none;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        border: none;
        border-radius: 0px;
        height: 8px;
        margin: 1px 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {theme["border_strong"]};
        border: none;
        min-width: 28px;
        border-radius: 3px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {theme["border_strong"]};
        border: none;
    }}
    QScrollBar::handle:horizontal:pressed {{
        background: {theme["accent"]};
        border: none;
    }}
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
        border: none;
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{
        background: transparent;
        border: none;
        width: 0px;
        height: 0px;
    }}
    QToolTip {{
        background: {theme["surface_alt"]};
        color: {theme["text_strong"]};
        border: 1px solid {theme["border"]};
        padding: 6px 8px;
    }}
    """


def _problem_report_stylesheet(theme: Dict[str, str]) -> str:
    return f"""
    QDialog#ProblemReportDialog, QWidget#ProblemReportPage {{
        background: {theme["window"]};
    }}
    QDialog#ProblemReportDialog QLineEdit,
    QDialog#ProblemReportDialog QPlainTextEdit,
    QDialog#ProblemReportDialog QComboBox {{
        background: {theme["field"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 6px;
        padding: 8px 10px;
    }}
    QDialog#ProblemReportDialog QComboBox {{
        padding-right: 24px;
    }}
    QDialog#ProblemReportDialog QComboBox::down-arrow {{
        image: none;
    }}
    QDialog#ProblemReportDialog QLineEdit:focus,
    QDialog#ProblemReportDialog QPlainTextEdit:focus,
    QDialog#ProblemReportDialog QComboBox:focus {{
        border-color: {theme["accent"]};
    }}
    QDialog#ProblemReportDialog QPushButton {{
        min-height: 18px;
        padding: 7px 12px;
        border-radius: 5px;
    }}
    QDialog#ProblemReportDialog QPushButton#EditorPrimaryButton {{
        background: {theme["accent"]};
        color: {theme["accent_text"]};
        border: 1px solid {theme["accent"]};
        font-weight: 600;
    }}
    QDialog#ProblemReportDialog QPushButton#EditorPrimaryButton:hover:enabled {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
    }}
    QDialog#ProblemReportDialog QPushButton#EditorPrimaryButton:disabled {{
        background: {theme["button_disabled"]};
        color: {theme["button_disabled_text"]};
        border-color: {theme["border"]};
    }}
    QDialog#ProblemReportDialog QPushButton#ProblemReportQuietButton {{
        background: transparent;
        color: {theme["text_muted"]};
        border: none;
    }}
    QDialog#ProblemReportDialog QPushButton#ProblemReportQuietButton:hover {{
        background: {theme["button_hover"]};
        color: {theme["text_strong"]};
    }}
    QLabel#ProblemReportTitle, QLabel#ProblemReportFieldLabel {{
        color: {theme["text_strong"]};
    }}
    QLabel#ProblemReportFieldLabel {{
        font-weight: 600;
    }}
    QTextBrowser#ProblemReportSummary {{
        background: {theme["window"]};
        border: none;
        padding: 0px;
    }}
    QFrame#ProblemReportHeader {{
        background: {theme["window"]};
        border-bottom: 1px solid {theme["border"]};
    }}
    QFrame#ProblemReportRail {{
        background: {theme["surface"]};
        border-right: 1px solid {theme["border"]};
    }}
    QDialog#ProblemReportDialog QPushButton#ProblemReportStep {{
        text-align: left;
        padding: 8px 10px;
        background: transparent;
        border: none;
        border-radius: 5px;
    }}
    QDialog#ProblemReportDialog QPushButton#ProblemReportStep:checked,
    QDialog#ProblemReportDialog QPushButton#ProblemReportStep:checked:hover {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
        font-weight: 600;
    }}
    QDialog#ProblemReportDialog QPushButton#ProblemReportStep:hover {{
        background: {theme["button_hover"]};
    }}
    QLabel#ProblemReportMuted {{
        color: {theme["text_muted"]};
        background: transparent;
    }}
    QToolButton#ProblemReportHelp {{
        color: {theme["text_muted"]};
        background: transparent;
        border: 1px solid {theme["border_strong"]};
        border-radius: 9px;
        min-width: 18px;
        min-height: 18px;
        padding: 0px;
    }}
    QToolButton#ProblemReportHelp:hover {{
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
    }}
    QFrame#ProblemReportFooter {{
        border-top: 1px solid {theme["border"]};
        background: {theme["window"]};
    }}
    QLabel#ProblemReportStatus {{
        padding: 8px 24px;
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
    }}
    QLabel#ProblemReportReference {{
        padding: 18px;
        color: {theme["text_strong"]};
        background: {theme["surface"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 5px;
        font-weight: 600;
    }}
    """


def _error_report_stylesheet(theme: Dict[str, str]) -> str:
    return f"""
    QDialog#ErrorReportDialog {{
        background: {theme["window"]};
    }}
    QFrame#ErrorReportHeader {{
        background: {theme["surface"]};
        border-bottom: 1px solid {theme["border"]};
    }}
    QFrame#ErrorReportCard,
    QFrame#ErrorReportContextCard {{
        background: {theme["surface"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 6px;
    }}
    QFrame#ErrorReportGuidance {{
        background: {theme["warning_bg"]};
        border: 1px solid {theme["warning_border"]};
        border-radius: 6px;
    }}
    QLabel#ErrorReportGuidanceText {{
        color: {theme["warning_text"]};
        background: transparent;
    }}
    QLabel#ErrorReportTitle {{
        color: {theme["text_strong"]};
        font-weight: 700;
    }}
    QLabel#ErrorReportFieldLabel {{
        color: {theme["text_muted"]};
        font-weight: 600;
    }}
    QLabel#ErrorReportFieldValue {{
        color: {theme["text_strong"]};
    }}
    QLabel#ErrorReportMessage {{
        color: {theme["text_strong"]};
    }}
    QLabel#ErrorReportMeta {{
        color: {theme["text_muted"]};
    }}
    QLabel#ErrorReportSeverityBadge {{
        background: {theme["error"]};
        color: {theme["window"]};
        border-radius: 4px;
        padding: 2px 8px;
        font-weight: 700;
    }}
    QLabel#ErrorReportSeverityBadge[severity="warning"] {{
        background: {theme["warning_bg"]};
        color: {theme["warning_text"]};
        border: 1px solid {theme["warning_border"]};
    }}
    QLabel#ErrorReportSeverityBadge[severity="info"] {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
    }}
    QLabel#ErrorReportCodeBadge {{
        background: {theme["surface_alt"]};
        color: {theme["text_strong"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 4px;
        padding: 2px 8px;
        font-weight: 600;
    }}
    QDialog#ErrorReportDialog QPlainTextEdit {{
        background: {theme["field"]};
        color: {theme["text"]};
        border: 1px solid {theme["border_strong"]};
        border-radius: 5px;
        padding: 8px;
    }}
    QFrame#ErrorReportFooter {{
        background: {theme["surface"]};
        border-top: 1px solid {theme["border"]};
    }}
    QLabel#ErrorReportStatus {{
        padding: 6px 14px;
        color: {theme["text_strong"]};
        background: {theme["accent_soft"]};
        border-top: 1px solid {theme["border"]};
    }}
    QDialog#ErrorReportDialog QPushButton {{
        min-height: 20px;
        padding: 6px 12px;
        border-radius: 5px;
    }}
    QDialog#ErrorReportDialog QPushButton#ErrorReportPrimaryButton {{
        background: {theme["accent"]};
        color: {theme["accent_text"]};
        border: 1px solid {theme["accent"]};
        font-weight: 600;
    }}
    QDialog#ErrorReportDialog QPushButton#ErrorReportPrimaryButton:hover:enabled {{
        background: {theme["accent_soft"]};
        color: {theme["text_strong"]};
    }}
    QDialog#ErrorReportDialog QPushButton#ErrorReportPrimaryButton:disabled {{
        background: {theme["button_disabled"]};
        color: {theme["button_disabled_text"]};
        border-color: {theme["border"]};
    }}
    QDialog#ErrorReportDialog QPushButton#ErrorReportQuietButton {{
        background: transparent;
        color: {theme["text_muted"]};
        border: 1px solid transparent;
    }}
    QDialog#ErrorReportDialog QPushButton#ErrorReportQuietButton:hover {{
        background: {theme["button_hover"]};
        color: {theme["text_strong"]};
    }}
    QPushButton#CompactErrorsToggle {{
        color: {theme["error"]};
        background: transparent;
        border: 1px solid transparent;
        border-radius: 4px;
        padding: 2px 8px;
        font-weight: 600;
    }}
    QPushButton#CompactErrorsToggle:hover {{
        background: {theme["button_hover"]};
        border-color: {theme["border_strong"]};
    }}
    """


def _motion_combat_inspector_stylesheet(theme: Dict[str, str], _metrics: Dict[str, int]) -> str:
    return f"""
    QFrame#PlacementHeaderBar QPushButton,
    QFrame#PlacementHeaderBar QComboBox {{
        padding: 2px 8px;
        min-height: 18px;
    }}
    QTabWidget#MotionCombatInspectorTabs > QTabBar::tab {{
        padding: 3px 10px;
        min-height: 20px;
    }}
    QTabWidget#MotionCombatInspectorTabs QPushButton {{
        padding: 2px 8px;
        min-height: 18px;
    }}
    QTabWidget#MotionCombatInspectorTabs QPushButton#EditorPrimaryButton {{
        padding: 2px 10px;
        min-height: 19px;
    }}
    QTabWidget#MotionCombatInspectorTabs QToolButton#SectionToggle {{
        background: {theme["surface_alt"]};
        color: {theme["text_strong"]};
        border: none;
        border-bottom: 1px solid {theme["border"]};
        border-radius: 3px;
        padding: 2px 6px;
        min-height: 20px;
        text-align: left;
        font-weight: 600;
    }}
    QTabWidget#MotionCombatInspectorTabs QToolButton#SectionToggle:hover {{
        background: {theme["button_hover"]};
    }}
    QTabWidget#MotionCombatInspectorTabs QToolButton#SectionToggle:checked {{
        background: {theme["surface_alt"]};
    }}
    QTabWidget#MotionCombatInspectorTabs QToolButton#EditorToolButton {{
        padding: 2px 8px;
        min-height: 18px;
    }}
    QTabWidget#MotionCombatInspectorTabs QComboBox,
    QTabWidget#MotionCombatInspectorTabs QLineEdit,
    QTabWidget#MotionCombatInspectorTabs QSpinBox,
    QTabWidget#MotionCombatInspectorTabs QDoubleSpinBox {{
        padding: 2px 6px;
        min-height: 18px;
    }}
    QTabWidget#MotionCombatInspectorTabs QCheckBox,
    QTabWidget#MotionCombatInspectorTabs QRadioButton {{
        spacing: 5px;
    }}
    QTabWidget#MotionCombatInspectorTabs QCheckBox::indicator,
    QTabWidget#MotionCombatInspectorTabs QRadioButton::indicator {{
        width: 14px;
        height: 14px;
    }}
    QTabWidget#MotionCombatInspectorTabs QGroupBox {{
        margin-top: 12px;
        padding-top: 6px;
    }}
    """


def _game_table_dialog_stylesheet(_theme: Dict[str, str], metrics: Dict[str, int]) -> str:
    checkbox_side = max(12, min(16, metrics["button_min_h"] + 1))
    btn_pad_y = max(2, metrics["button_pad_y"] - 1)
    btn_min_h = max(16, metrics["button_min_h"] + 4)
    field_pad_y = max(2, metrics["field_pad_y"] - 1)
    return f"""
    QDialog#GameTableEditDialog QTableView::item,
    QDialog#GameTableEditDialog QTableWidget::item {{
        padding: {metrics["list_pad_y"]}px {metrics["list_pad_x"]}px;
    }}
    QDialog#GameTableEditDialog QTableView QHeaderView::section {{
        padding: {metrics["header_pad_y"]}px {metrics["header_pad_x"]}px;
    }}
    QDialog#GameTableEditDialog QPushButton,
    QDialog#GameTableEditDialog QPushButton[primaryAction="true"] {{
        padding: {btn_pad_y}px {metrics["button_pad_x"]}px;
        min-height: {btn_min_h}px;
    }}
    QDialog#GameTableEditDialog QLineEdit,
    QDialog#GameTableEditDialog QComboBox {{
        padding: {field_pad_y}px {metrics["field_pad_x"]}px;
    }}
    QDialog#GameTableEditDialog QComboBox {{
        padding-right: 22px;
    }}
    QDialog#GameTableEditDialog QCheckBox {{
        spacing: 5px;
    }}
    QDialog#GameTableEditDialog QCheckBox::indicator {{
        width: {checkbox_side}px;
        height: {checkbox_side}px;
    }}
    """


def build_app_stylesheet(theme_key: str, *, base_font_size: int = DEFAULT_UI_FONT_SIZE,
    data_font_size: int = DEFAULT_UI_DATA_FONT_SIZE,
    density_key: str = DEFAULT_UI_DENSITY,
    layout_scale: float = 1.0,
) -> str:
    from cdmw.ui.native_tool_style import native_tool_stylesheet
    theme = get_theme(theme_key)
    # Paddings and heights from the one metrics module the helper's theme uses too (P11 step 4).
    from cdmw.ui.layout_metrics import layout_metrics, stylesheet_metrics

    metrics = stylesheet_metrics(layout_metrics(density_key, base_font_size, layout_scale))
    light_theme = QColor(theme["window"]).lightnessF() >= 0.55
    role_text = {
        "identity": "#b45309" if theme_key == "crimson_desert" else "#0369a1" if light_theme else "#7dd3fc",
        "dds": "#c56d43" if theme_key == "crimson_desert" else "#047857" if light_theme else "#86efac",
        "ncnn": "#d89a5f" if theme_key == "crimson_desert" else "#6d28d9" if light_theme else "#c4b5fd",
        "correction": "#e8b66d" if theme_key == "crimson_desert" else "#b45309" if light_theme else "#fbbf24",
    }
    return "".join((
        _app_shell_stylesheet(theme, metrics),
        _app_section_stylesheet(theme, metrics),
        _app_workflow_stylesheet(theme, role_text),
        _app_controls_stylesheet(theme, metrics),
        _app_status_stylesheet(theme, metrics),
        _app_feedback_stylesheet(theme),
        _app_navigation_stylesheet(theme, metrics),
        _problem_report_stylesheet(theme),
        _error_report_stylesheet(theme),
        native_tool_stylesheet(theme),
        _motion_combat_inspector_stylesheet(theme, metrics),
        _game_table_dialog_stylesheet(theme, metrics),
    ))
