"""Depth controls use live presentation updates and survive settings round trips."""
from dataclasses import replace
from types import SimpleNamespace

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
import shiboken6

from cdmw.models import ModelPreviewRenderSettings
from cdmw.ui.archive_browser.preview_settings_state import model_preview_settings_change_flags
from cdmw.ui.model_preview_settings_dialog import ModelPreviewSettingsDialog
from cdmw.ui.preview.dotnet_host_render_tuning import render_tuning_payloads
from cdmw.ui.shell.settings_persistence import SettingsPersistenceMixin


def test_depth_controls_default_on_and_emit_live_updates_without_rebuilding_assets(tmp_path):
    app = QApplication.instance() or QApplication([])
    defaults = ModelPreviewRenderSettings()
    dialog = ModelPreviewSettingsDialog(settings=defaults)
    try:
        assert dialog.tabs.isTabVisible(dialog.tabs.indexOf(dialog._quality_tab))
        assert not dialog.preview_shadows_checkbox.isHidden()
        assert not dialog.preview_ambient_occlusion_checkbox.isHidden()
        assert dialog.preview_shadows_checkbox.isChecked()
        assert dialog.preview_ambient_occlusion_checkbox.isChecked()
        assert dialog.preview_lighting_preset_combo.currentData() == "studio_fixed"
        events = []
        dialog.settings_changed.connect(events.append)
        dialog.preview_shadows_checkbox.click()
        dialog.preview_ambient_occlusion_checkbox.click()
        dialog.preview_lighting_preset_combo.setCurrentIndex(dialog.preview_lighting_preset_combo.findData("showcase"))
        assert len(events) == 3
        settings = events[-1]
        assert settings.preview_lighting_preset == "showcase"
        assert not settings.preview_shadows and not settings.preview_ambient_occlusion
        flags = model_preview_settings_change_flags(defaults, settings)
        assert flags.d3d11_render_tuning_changed
        assert not flags.needs_asset_refresh and not flags.d3d11_package_affecting_changed
        quality, _ = render_tuning_payloads(settings, {})
        assert quality['preview_shadows'] is False
        assert quality['preview_ambient_occlusion'] is False
        assert quality['preview_lighting_preset'] == "showcase"
        store = QSettings(str(tmp_path / 'preview.ini'), QSettings.Format.IniFormat)
        shell = SimpleNamespace(settings=store, archive=SimpleNamespace(_current_model_preview_render_settings=lambda: settings))
        assert SettingsPersistenceMixin._save_model_preview_settings_if_loaded(shell)
        store.sync()
        restored = QSettings(str(tmp_path / 'preview.ini'), QSettings.Format.IniFormat)
        dialog.set_settings(replace(defaults,
            preview_lighting_preset=restored.value('preview/preview_lighting_preset', 'neutral_studio'),
            preview_shadows=restored.value('preview/preview_shadows', True, type=bool),
            preview_ambient_occlusion=restored.value('preview/preview_ambient_occlusion', True, type=bool)))
        assert not dialog.current_settings().preview_shadows
        assert not dialog.current_settings().preview_ambient_occlusion
        assert dialog.current_settings().preview_lighting_preset == 'showcase'
        dialog.set_settings(defaults)
        assert dialog.current_settings().preview_shadows and dialog.current_settings().preview_ambient_occlusion
        assert dialog.current_settings().preview_lighting_preset == 'studio_fixed'
    finally:
        shiboken6.delete(dialog)
        app.processEvents()


def test_changing_a_setting_keeps_the_page_you_are_on():
    """Fredric (2026-11-15): a Lighting preset change jumped to Camera Input."""
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QSlider, QSpinBox, QDoubleSpinBox

    app = QApplication.instance() or QApplication([])
    defaults = ModelPreviewRenderSettings()
    dialog = ModelPreviewSettingsDialog(settings=defaults)
    try:
        for tab in (dialog._quality_tab, dialog._general_tab):
            if not dialog.tabs.isTabVisible(dialog.tabs.indexOf(tab)):
                continue
            dialog.tabs.setCurrentWidget(tab)
            dialog.preview_lighting_preset_combo.setCurrentIndex(
                dialog.preview_lighting_preset_combo.findData("studio_fixed"))
            assert dialog.tabs.currentWidget() is tab
            # Every control on the page: none may move the dialog to another page.
            for control in tab.findChildren(QComboBox):
                if control.isVisibleTo(tab) and control.count() > 1:
                    control.setCurrentIndex((control.currentIndex() + 1) % control.count())
                    assert dialog.tabs.currentWidget() is tab, control.objectName() or control.currentText()
            for control in tab.findChildren(QAbstractButton):
                if control.isVisibleTo(tab) and control.isCheckable():
                    control.click()
                    assert dialog.tabs.currentWidget() is tab, control.text()
            for control in [w for kind in (QSlider, QSpinBox, QDoubleSpinBox) for w in tab.findChildren(kind)]:
                if control.isVisibleTo(tab):
                    control.setValue(control.maximum())
                    assert dialog.tabs.currentWidget() is tab
            dialog.set_settings(defaults)  # a re-sync from the shared settings
            assert dialog.tabs.currentWidget() is tab
    finally:
        shiboken6.delete(dialog)
        app.processEvents()


def test_game_icon_studio_is_retired_and_every_gate_reads_it_as_studio():
    """Studio (fixed lights) is the one default; a stored Game icon studio reads as it."""
    from cdmw.models import clamp_model_preview_render_settings
    from cdmw.ui.preview.preview_settings_hub import LIGHTING_PRESETS, normalize_preview_settings

    app = QApplication.instance() or QApplication([])
    dialog = ModelPreviewSettingsDialog(settings=ModelPreviewRenderSettings(preview_lighting_preset="icon_studio"))
    try:
        combo = dialog.preview_lighting_preset_combo
        assert combo.findData("icon_studio") == -1
        assert [combo.itemData(row) for row in range(combo.count())] == list(LIGHTING_PRESETS)
        settings = dialog.current_settings()
    finally:
        shiboken6.delete(dialog)
        app.processEvents()
    assert settings.preview_lighting_preset == "studio_fixed"
    quality, _ = render_tuning_payloads(settings, {})
    assert quality["preview_lighting_preset"] == "studio_fixed"
    assert normalize_preview_settings({"lighting_preset": "Icon_Studio"})["lighting_preset"] == "studio_fixed"
    assert ModelPreviewRenderSettings().preview_lighting_preset == "studio_fixed"
    assert clamp_model_preview_render_settings().preview_lighting_preset == "studio_fixed"
    assert normalize_preview_settings({"lighting_preset": "icon"})["lighting_preset"] == "studio_fixed"


def test_quality_tab_exposes_display_mode_even_when_auto_textures_is_off() -> None:
    app = QApplication.instance() or QApplication([])
    settings = replace(ModelPreviewRenderSettings(), use_textures_by_default=False)
    dialog = ModelPreviewSettingsDialog(
        settings=settings,
        preview_target=ModelPreviewSettingsDialog.PREVIEW_TARGET_ARCHIVE_DOTNET_VORTICE,
    )
    try:
        dialog.tabs.setCurrentWidget(dialog._quality_tab)
        assert dialog._quality_tab.isAncestorOf(dialog.d3d11_view_mode_combo)
        assert dialog.d3d11_view_mode_combo.isVisibleTo(dialog._quality_tab)
        assert dialog.d3d11_view_mode_combo.isEnabled()
        assert dialog.d3d11_view_mode_combo.currentData() == "textured"

        events = []
        dialog.settings_changed.connect(events.append)
        dialog.d3d11_view_mode_combo.setCurrentIndex(dialog.d3d11_view_mode_combo.findData("vertices"))
        assert events and events[-1].d3d11_view_mode == "vertices"
        assert dialog.tabs.currentWidget() is dialog._quality_tab
    finally:
        shiboken6.delete(dialog)
        app.processEvents()
