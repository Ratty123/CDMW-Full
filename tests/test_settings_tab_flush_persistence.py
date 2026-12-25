"""Settings flush must persist every pending change, not just appearance."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from cdmw.services.settings_service import create_settings
from cdmw.domain.archives.discovery import (
    ARCHIVE_IGNORED_FOLDERS_OVERRIDE_SETTING, BUILTIN_IGNORED_ARCHIVE_FOLDERS,
)
from cdmw.ui.settings_tab import SettingsTab


_APP = QApplication.instance() or QApplication([])


class SettingsTabFlushPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.settings = create_settings(
            settings_file_path=Path(self._temp_dir.name) / "cdmw-test.cfg"
        )
        self.tab = SettingsTab(settings=self.settings, theme_key="dark")
        self.tab._last_applied_appearance_state = self.tab._appearance_state()

    def tearDown(self) -> None:
        self.tab.deleteLater()
        _APP.processEvents()
        self._temp_dir.cleanup()

    def _read_bool(self, key: str) -> bool:
        value = self.settings.value(key)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    def test_mesh_export_texture_cap_persists_independently_of_preview_quality(self):
        from cdmw.services.blender_bridge.catalog import _pull_texture_limit
        from cdmw.services.settings_service import read_mesh_export_texture_limit

        combo = self.tab.mesh_export_texture_limit_combo
        self.assertEqual([combo.itemData(i) for i in range(combo.count())], [0, 512, 1024, 2048, 4096, 8192])
        self.assertEqual(combo.currentData(), 0)
        preview = self.tab.preview_texture_max_dimension_spin.value()
        combo.setCurrentIndex(combo.findData(512))
        self.tab.flush_settings_save()
        self.assertEqual(read_mesh_export_texture_limit(self.settings), 512)
        with patch("cdmw.services.settings_service.resolve_settings_file_path", return_value=self.settings.fileName()):
            self.assertEqual(_pull_texture_limit({"load_textures": True}), 512)
        reopened = SettingsTab(settings=self.settings, theme_key="dark")
        try:
            self.assertEqual(reopened.mesh_export_texture_limit_combo.currentData(), 512)
            self.assertEqual(reopened.preview_texture_max_dimension_spin.value(), preview)
        finally:
            reopened.deleteLater()

    def test_ignored_folders_include_removable_defaults_and_persist_an_empty_list(self):
        group = self.tab.archive_ignored_folders_group
        self.assertTrue(self.tab._settings_section_layouts["paths"].parentWidget().isAncestorOf(group))
        self.assertEqual(
            [group.folder_list.item(row).text() for row in range(group.folder_list.count())],
            list(BUILTIN_IGNORED_ARCHIVE_FOLDERS),
        )
        for row in range(group.folder_list.count()):
            if group.folder_list.item(row).text() in {"backups", "dmmsa"}:
                group.folder_list.item(row).setSelected(True)
        group.remove_button.click()
        expected = [name for name in BUILTIN_IGNORED_ARCHIVE_FOLDERS if name not in {"backups", "dmmsa"}]
        group.reload()
        self.assertEqual([group.folder_list.item(row).text() for row in range(group.folder_list.count())], expected)
        with patch("cdmw.ui.archive_ignored_folders.QInputDialog.getText", return_value=("Extras\\Old", True)):
            group.add_path_button.click()
        self.assertTrue(group.add_path("extras/old"))
        self.assertTrue(group.add_path("Other"))
        self.assertFalse(group.add_path("../Outside"))
        self.assertTrue(group.add_path("backups/nested"))
        expected += ["Extras/Old", "Other", "backups/nested"]
        self.assertEqual(group.folder_list.count(), len(expected))
        reopened = create_settings(settings_file_path=Path(self._temp_dir.name) / "cdmw-test.cfg")
        self.assertEqual(reopened.value(ARCHIVE_IGNORED_FOLDERS_OVERRIDE_SETTING), expected)
        group.reload()
        group.folder_list.selectAll()
        group.remove_button.click()
        self.assertEqual(self.settings.value(ARCHIVE_IGNORED_FOLDERS_OVERRIDE_SETTING), [])
        group.reload()
        self.assertEqual(group.folder_list.count(), 0)
        group.settings = create_settings(settings_file_path=Path(self._temp_dir.name) / "cdmw-test.cfg")
        group.reload()
        self.assertEqual(group.folder_list.count(), 0)

    def test_legacy_ignored_folders_are_preserved_alongside_defaults_without_duplicates(self):
        self.settings.setValue("archive/ignored_folders", ["DMMSA", "Extras/Old"])
        group = self.tab.archive_ignored_folders_group
        group.reload()
        self.assertEqual(
            [group.folder_list.item(row).text() for row in range(group.folder_list.count())],
            [*BUILTIN_IGNORED_ARCHIVE_FOLDERS, "Extras/Old"],
        )

    def test_ignore_folder_picker_requires_a_descendant_of_the_current_game_folder(self):
        group = self.tab.archive_ignored_folders_group
        root = Path(self._temp_dir.name) / "game"
        group.get_package_root = lambda: str(root)
        with patch("cdmw.ui.archive_ignored_folders.QFileDialog.getExistingDirectory", return_value=str(root / "Extras")):
            group.add_folder_button.click()
        expected = [*BUILTIN_IGNORED_ARCHIVE_FOLDERS, "Extras"]
        self.assertEqual(self.settings.value(ARCHIVE_IGNORED_FOLDERS_OVERRIDE_SETTING), expected)
        for rejected in (root, root.parent / "elsewhere"):
            with patch("cdmw.ui.archive_ignored_folders.QFileDialog.getExistingDirectory", return_value=str(rejected)):
                group.add_folder_button.click()
        self.assertEqual(self.settings.value(ARCHIVE_IGNORED_FOLDERS_OVERRIDE_SETTING), expected)

    def test_every_setting_the_ai_tools_can_change_has_its_control_on_the_page(self) -> None:
        from cdmw.mcp.settings_tools import _NUMERIC_MODES, _SETTINGS_CONTROLS

        names = {*_SETTINGS_CONTROLS.values(), *(name for pair in _NUMERIC_MODES.values() for name in pair)}
        self.assertEqual([], sorted(name for name in names if not hasattr(self.tab, name)))

    def test_archives_load_at_the_start_unless_turned_off(self) -> None:
        self.assertTrue(self.tab.auto_load_archive_checkbox.isChecked())
        # Earlier versions saved this as off for everyone and never read it.
        self.settings.setValue("preferences/auto_load_archive_on_startup", False)
        self.tab._load_settings("graphite")
        self.assertTrue(self.tab.auto_load_archive_checkbox.isChecked())
        self.assertTrue(self.tab.prefer_cache_checkbox.isEnabled())

    def test_flush_persists_preference_change_without_pending_appearance(self) -> None:
        self.tab.auto_load_archive_checkbox.setChecked(False)
        self.tab.flush_settings_save()

        self.assertFalse(self._read_bool("preferences/load_archives_at_start"))

    def test_flush_persists_preference_change_alongside_pending_appearance(self) -> None:
        """A pending appearance apply must not swallow other queued settings.

        Before the fix, ``flush_settings_save`` returned as soon as it had
        applied the appearance timer, so anything the save timer still owed --
        startup, performance, safety, and 3D preview preferences -- was dropped
        on app close and left out of exported profiles.
        """

        self.tab.auto_load_archive_checkbox.setChecked(False)
        self.tab.verbose_archive_logs_checkbox.setChecked(True)
        self.tab.ui_font_size_spin.setValue(self.tab.ui_font_size_spin.value() + 1)
        self.assertTrue(self.tab._appearance_apply_timer.isActive())
        self.assertTrue(self.tab._settings_save_timer.isActive())

        self.tab.flush_settings_save()

        self.assertEqual(
            self.tab.ui_font_size_spin.value(),
            int(self.settings.value("appearance/ui_font_size")),
        )
        self.assertFalse(self._read_bool("preferences/load_archives_at_start"))
        self.assertTrue(self._read_bool("preferences/show_verbose_archive_logs"))
        self.assertFalse(self.tab._settings_save_timer.isActive())
        self.assertFalse(self.tab._appearance_apply_timer.isActive())

    def test_flush_does_not_write_unread_model_quality_alias_key(self) -> None:
        self.tab.flush_settings_save()

        keys = {str(key) for key in self.settings.allKeys()}
        self.assertIn("archive/model_high_quality", keys)
        self.assertNotIn("archive/model_high_quality_textures", keys)

    def test_general_page_combines_startup_safety_and_shared_settings_actions(self) -> None:
        nav = self.tab.section_nav_list
        keys = [str(nav.item(row).data(Qt.UserRole)) for row in range(nav.count())]
        titles = [nav.item(row).text() for row in range(nav.count())]

        self.assertEqual(["paths", "setup", "general", "performance", "appearance", "shortcuts", "ai_connections"],
                         keys)
        self.assertEqual(["Paths", "Setup", "General", "Performance", "Appearance", "Shortcuts", "AI connections"],
                         titles)

        general_row = keys.index("general")
        appearance_row = keys.index("appearance")
        general_page = self.tab.section_stack.widget(general_row)
        appearance_page = self.tab.section_stack.widget(appearance_row)
        for widget in (
            self.tab.auto_load_archive_checkbox,
            self.tab.confirm_archive_cleanup_checkbox,
            self.tab.capture_crash_details_checkbox,
            self.tab.verbose_archive_logs_checkbox,
            self.tab.export_profile_button,
            self.tab.import_profile_button,
        ):
            self.assertTrue(general_page.isAncestorOf(widget))
        self.assertFalse(appearance_page.isAncestorOf(self.tab.verbose_archive_logs_checkbox))
        self.assertTrue(appearance_page.isAncestorOf(self.tab.open_preview_settings_button))

        for legacy_key in ("startup", "safety"):
            self.tab.show_settings_section(legacy_key)
            self.assertEqual(general_row, nav.currentRow())

        requests: list[str] = []
        self.tab.export_profile_requested.connect(lambda: requests.append("export"))
        self.tab.import_profile_requested.connect(lambda: requests.append("import"))
        self.tab.preview_settings_requested.connect(lambda: requests.append("preview"))
        self.tab.export_profile_button.click()
        self.tab.import_profile_button.click()
        self.tab.open_preview_settings_button.click()
        self.assertEqual(["export", "import", "preview"], requests)

    def test_settings_navigation_compacts_to_its_labels_and_selected_list_font(self) -> None:
        self.tab.ui_font_size_spin.setValue(8)
        self.tab.data_font_size_spin.setValue(8)
        self.tab.flush_settings_save()
        self.tab.resize(1100, 760)
        self.tab.show()
        _APP.processEvents()

        nav = self.tab.section_nav_list
        row_heights = tuple(nav.item(row).sizeHint().height() for row in range(nav.count()))
        last_item_rect = nav.visualItemRect(nav.item(nav.count() - 1))
        english_width = nav.width()
        self.assertEqual("", nav.styleSheet())
        self.assertEqual(8, nav.font().pointSize())
        widest = max(nav.fontMetrics().horizontalAdvance(nav.item(row).text()) for row in range(nav.count()))
        self.assertGreaterEqual(nav.minimumWidth(), widest + 24)  # Its longest name, and the row's own margins.
        self.assertLessEqual(nav.maximumWidth(), 220)
        self.assertEqual(nav.minimumWidth(), nav.maximumWidth())
        self.assertLess(max(row_heights), 40)
        self.assertEqual(nav.minimumHeight(), nav.maximumHeight())
        self.assertLess(nav.maximumHeight(), 260)
        self.assertLess(last_item_rect.bottom(), nav.viewport().height())

        nav.item(3).setText("Translated performance navigation")
        self.tab._apply_section_nav_style()
        _APP.processEvents()
        self.assertGreater(nav.width(), english_width)
        self.assertLessEqual(nav.width(), 220)

    def test_appearance_exposes_global_3d_viewport_defaults_and_reset(self) -> None:
        nav = self.tab.section_nav_list
        keys = [str(nav.item(row).data(Qt.UserRole)) for row in range(nav.count())]
        appearance_page = self.tab.section_stack.widget(keys.index("appearance"))

        self.assertTrue(appearance_page.isAncestorOf(self.tab.viewport_defaults_group))
        self.assertFalse(self.tab.viewport_defaults_group.isHidden())
        for widget in (
            self.tab.d3d11_view_mode_combo,
            self.tab.preview_lighting_preset_combo,
            self.tab.preview_shadows_checkbox,
            self.tab.preview_ambient_occlusion_checkbox,
            self.tab.preview_ground_visible_checkbox,
            self.tab.preview_ground_grid_visible_checkbox,
            self.tab.open_preview_settings_button,
            self.tab.reset_model_preview_settings_button,
        ):
            self.assertTrue(self.tab.viewport_defaults_group.isAncestorOf(widget))

        self.tab.d3d11_view_mode_combo.setCurrentIndex(
            self.tab.d3d11_view_mode_combo.findData("wire")
        )
        self.tab.preview_lighting_preset_combo.setCurrentIndex(
            self.tab.preview_lighting_preset_combo.findData("dark")
        )
        self.tab.preview_shadows_checkbox.setChecked(False)
        self.tab.preview_ambient_occlusion_checkbox.setChecked(False)
        self.tab.preview_ground_visible_checkbox.setChecked(False)
        self.tab.preview_ground_grid_visible_checkbox.setChecked(False)
        self.tab.flush_settings_save()

        current = self.tab.current_model_preview_render_settings()
        self.assertEqual("wire", current.d3d11_view_mode)
        self.assertEqual("dark", current.preview_lighting_preset)
        self.assertFalse(current.preview_shadows)
        self.assertFalse(current.preview_ambient_occlusion)
        self.assertFalse(current.preview_ground_visible)
        self.assertFalse(current.preview_ground_grid_visible)
        self.assertEqual("wire", self.settings.value("preview/view_mode"))
        self.assertEqual("dark", self.settings.value("preview/preview_lighting_preset"))
        self.assertFalse(self._read_bool("preview/preview_shadows"))
        self.assertFalse(self._read_bool("preview/preview_ambient_occlusion"))
        self.assertFalse(self._read_bool("preview/preview_ground_visible"))
        self.assertFalse(self._read_bool("preview/preview_ground_grid_visible"))

        self.settings.setValue("preview/d3d11_background_color", "#123456")
        emitted: list[object] = []
        self.tab.model_preview_settings_changed.connect(emitted.append)
        self.tab.reset_model_preview_settings_button.click()
        self.tab.flush_settings_save()

        reset_settings = self.tab.current_model_preview_render_settings()
        self.assertEqual("textured", reset_settings.d3d11_view_mode)
        self.assertEqual("studio_fixed", reset_settings.preview_lighting_preset)
        self.assertTrue(reset_settings.preview_shadows)
        self.assertTrue(reset_settings.preview_ambient_occlusion)
        self.assertTrue(reset_settings.preview_ground_visible)
        self.assertTrue(reset_settings.preview_ground_grid_visible)
        self.assertEqual("#3B3B3B", reset_settings.d3d11_background_color)
        self.assertEqual("textured", self.settings.value("preview/view_mode"))
        self.assertEqual("#3B3B3B", self.settings.value("preview/d3d11_background_color"))
        self.assertTrue(emitted)


if __name__ == "__main__":
    unittest.main()
