from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import date, datetime, time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QPropertyAnimation, QSettings, Qt
from PySide6.QtGui import QAction, QFontMetrics, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QStatusBar,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

import cdmw.ui.localization as localization_module
from cdmw.domain.localization import (
    BUILTIN_LANGUAGES,
    canonical_language_code,
    plural_category,
)
from cdmw.services.localization_file_service import (
    coerce_translation_payload,
    write_language_file,
)
from cdmw.services.startup_localization_service import load_startup_localizer
from cdmw.ui.localization import UiLocalizer
from cdmw.ui.localization_catalogs_v2 import (
    BUILTIN_LANGUAGES as BUILTIN_CATALOGS,
    SOURCE_STRING_CATALOGUE,
)
from cdmw.ui.shell.language_controller import LanguageControllerMixin
from cdmw.ui.panel_widgets import EmptyStateTreeWidget
from cdmw.ui.shell.theme_controller import _resolved_app_fonts, _unregister_cjk_fonts
from cdmw.workers.localization_workers import (
    LanguageImportResult,
    LanguageImportRequest,
    run_language_import,
)
from scripts.generate_ui_localization_manifest import (
    MANIFEST_PATH,
    _content_is_current,
    _html_segments,
    _manifest_freshness_view,
    _python_local_assignments,
    _python_return_source_nodes,
    build_manifest,
)
from scripts.validate_ui_localization_catalogs import (
    _has_encoding_damage,
    _preserves_layout_whitespace,
    validate_catalogs,
)


EXPECTED_LANGUAGES = (
    ("en", "English"),
    ("de", "Deutsch"),
    ("es-ES", "Español (España)"),
    ("es-419", "Español (Latinoamérica)"),
    ("fr", "Français"),
    ("it", "Italiano"),
    ("pt-BR", "Português (Brasil)"),
    ("pl", "Polski"),
    ("tr", "Türkçe"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("zh-Hans", "简体中文"),
    ("zh-Hant", "繁體中文"),
)


def test_catalog_encoding_damage_detection_distinguishes_real_punctuation() -> None:
    assert _has_encoding_damage("{count} files", "{count} plik?w")
    assert _has_encoding_damage("{count} files", "{count} ?????")
    assert _has_encoding_damage("Planner", "plannerâ€™s")
    assert not _has_encoding_damage("Why", "¿Por qué?")
    assert _preserves_layout_whitespace(
        "\n\nBackup: {value_0}",
        "\n\nSicherung: {value_0}",
    )
    assert not _preserves_layout_whitespace(
        "\n\nBackup: {value_0}",
        "Sicherung: {value_0}",
    )


@pytest.fixture(scope="module", autouse=True)
def _withdraw_cjk_fonts():
    """Fonts registered for the CJK checks change text metrics for later tests."""

    yield
    _unregister_cjk_fonts()


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_builtin_selector_order_names_and_catalog_key_parity() -> None:
    assert tuple(
        (language.code, language.display_name)
        for language in BUILTIN_LANGUAGES
    ) == EXPECTED_LANGUAGES
    assert tuple(BUILTIN_CATALOGS) == tuple(code for code, _name in EXPECTED_LANGUAGES)
    expected_keys = set(SOURCE_STRING_CATALOGUE)
    assert expected_keys
    for code, payload in BUILTIN_CATALOGS.items():
        translations = payload["translations"]
        assert isinstance(translations, dict)
        assert set(translations) == expected_keys, code
        assert all(
            (
                isinstance(value, str)
                and bool(value.strip())
            )
            or (
                isinstance(value, dict)
                and bool(value)
                and all(bool(branch.strip()) for branch in value.values())
            )
            for value in translations.values()
        ), code


def test_catalog_module_loads_only_english_until_an_inactive_language_is_requested() -> None:
    script = "\n".join(
        (
            "import tempfile",
            "from pathlib import Path",
            "import cdmw.ui.localization_catalogs_v2 as catalogs",
            "assert catalogs._loaded_builtin_catalog_codes == {'en'}",
            "from PySide6.QtWidgets import QApplication",
            "from cdmw.ui.localization import UiLocalizer",
            "app = QApplication.instance() or QApplication([])",
            "localizer = UiLocalizer(language_dir=Path(tempfile.mkdtemp()), language_code='en')",
            "assert len(localizer.available_languages()) == 13",
            "assert catalogs._loaded_builtin_catalog_codes == {'en'}",
            "catalogs.BUILTIN_LANGUAGES['fr']",
            "assert catalogs._loaded_builtin_catalog_codes == {'en', 'fr'}",
        )
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_custom_english_pack_still_overrides_direct_translation(tmp_path: Path) -> None:
    language_dir = tmp_path / "languages"
    write_language_file(
        language_dir / "en.json",
        language_code="en",
        language_name="Custom English",
        translations={"Model Library": "Models"},
    )
    localizer = UiLocalizer(language_dir=language_dir, language_code="en")

    assert localizer.translate("Model Library") == "Models"


@pytest.mark.parametrize(
    ("raw", "expected"),
    (
        ("EN", "en"),
        ("es", "es-ES"),
        ("ES_es", "es-ES"),
        ("es_419", "es-419"),
        ("PT_br", "pt-BR"),
        ("zh_cn", "zh-Hans"),
        ("ZH_hans", "zh-Hans"),
        ("zh_TW", "zh-Hant"),
        ("zh-hk", "zh-Hant"),
        ("Custom_Language", "custom-language"),
    ),
)
def test_locale_normalization_and_legacy_aliases(raw: str, expected: str) -> None:
    assert canonical_language_code(raw) == expected


def test_language_change_persists_the_canonical_code_immediately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_path = tmp_path / "settings.ini"
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    localizer = UiLocalizer(
        language_dir=tmp_path / "languages",
        language_code="en",
    )
    applied: list[str] = []
    statuses: list[str] = []
    shell = type(
        "_Shell",
        (),
        {
            "ui_localizer": localizer,
            "settings": settings,
            "_apply_ui_language": lambda self: applied.append(
                self.ui_localizer.language_code
            ),
            "set_status_message": lambda _self, message: statuses.append(message),
        },
    )()
    monkeypatch.setattr(
        "cdmw.ui.shell.language_controller.apply_app_fonts",
        lambda *_args, **_kwargs: None,
    )

    LanguageControllerMixin._handle_language_changed(shell, "ES_es")

    assert localizer.language_code == "es-ES"
    assert applied == ["es-ES"]
    assert statuses
    reopened = QSettings(str(settings_path), QSettings.IniFormat)
    assert reopened.value("appearance/language") == "es-ES"


def test_imported_cjk_overlay_applies_font_fallback_immediately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    localizer = UiLocalizer(
        language_dir=tmp_path / "languages",
        language_code="en",
    )
    applied: list[str] = []
    font_languages: list[str] = []
    target_path = tmp_path / "languages" / "zh-Hans.json"
    result = LanguageImportResult(
        1,
        "zh-Hans",
        "简体中文",
        target_path,
        (("Language", "语言"),),
    )

    class _Controller:
        def start(self, _request: object, _worker: object, **callbacks: object) -> bool:
            callbacks["on_complete"](result)  # type: ignore[index,operator]
            return True

    shell = type(
        "_Shell",
        (),
        {
            "ui_localizer": localizer,
            "settings": settings,
            "language_dir": tmp_path / "languages",
            "settings_file_path": tmp_path / "settings.ini",
            "_apply_ui_language": lambda self: applied.append(
                self.ui_localizer.language_code
            ),
        },
    )()
    monkeypatch.setattr(
        "cdmw.ui.shell.language_controller.QFileDialog.getOpenFileName",
        lambda *_args, **_kwargs: (str(tmp_path / "import.json"), ""),
    )
    monkeypatch.setattr(
        "cdmw.ui.shell.language_controller.request_task_controller_for_guard",
        lambda *_args, **_kwargs: _Controller(),
    )
    monkeypatch.setattr(
        "cdmw.ui.shell.language_controller.apply_app_fonts",
        lambda *_args, **_kwargs: font_languages.append(localizer.language_code),
    )
    monkeypatch.setattr(
        "cdmw.ui.shell.language_controller.QMessageBox.information",
        lambda *_args, **_kwargs: None,
    )

    LanguageControllerMixin._import_language_file(shell)

    assert QApplication.instance() is app
    assert localizer.language_code == "zh-Hans"
    assert applied == ["zh-Hans"]
    assert font_languages == ["zh-Hans"]
    assert settings.value("appearance/language") == "zh-Hans"


@pytest.mark.parametrize(
    ("code", "counts_and_categories"),
    (
        ("en", ((1, "one"), (2, "other"), (1.5, "other"))),
        ("fr", ((0, "one"), (1, "one"), (1.5, "one"), (2, "other"), (1_000_000, "many"))),
        ("es-ES", ((1, "one"), (1.0, "one"), (2, "other"), (1_000_000, "many"))),
        ("it", ((1, "one"), (1.0, "other"), (2, "other"), (1_000_000, "many"))),
        ("pt-BR", ((0, "one"), (0.5, "one"), (1, "one"), (2, "other"))),
        (
            "pl",
            ((1, "one"), (2, "few"), (5, "many"), (12, "many"), (22, "few"), (1.2, "other")),
        ),
        ("tr", ((0, "other"), (1, "other"), (2, "other"))),
        ("ja", ((0, "other"), (1, "other"), (2, "other"))),
        ("ko", ((0, "other"), (1, "other"), (2, "other"))),
        ("zh-Hans", ((0, "other"), (1, "other"), (2, "other"))),
        ("zh-Hant", ((0, "other"), (1, "other"), (2, "other"))),
    ),
)
def test_cldr_plural_rule_boundaries(
    code: str,
    counts_and_categories: tuple[tuple[float, str], ...],
) -> None:
    assert tuple(
        plural_category(code, count)
        for count, _category in counts_and_categories
    ) == tuple(category for _count, category in counts_and_categories)


def test_version_1_and_version_2_custom_pack_contracts() -> None:
    code, name, v1 = coerce_translation_payload(
        {
            "language_code": "sv",
            "language_name": "Svenska",
            "translations": {"Language": "Språk"},
        }
    )
    assert (code, name, v1) == ("sv", "Svenska", {"Language": "Språk"})

    with pytest.raises(ValueError, match="placeholders"):
        coerce_translation_payload(
            {
                "schema_version": 1,
                "language_code": "sv",
                "translations": {
                    "Saved {count} files": "Sparade filer",
                },
            }
        )

    _code, _name, v2 = coerce_translation_payload(
        {
            "schema_version": 2,
            "language_code": "pl",
            "language_name": "Polski custom",
            "translations": {
                "{count} files": {
                    "one": "{count} plik niestandardowy",
                }
            },
        }
    )
    assert v2["{count} files"] == {"one": "{count} plik niestandardowy"}

    with pytest.raises(ValueError, match="placeholders"):
        coerce_translation_payload(
            {
                "schema_version": 2,
                "language_code": "sv",
                "translations": {
                    "Found {count} items": {"other": "Hittade objekt"}
                },
            }
        )
    with pytest.raises(ValueError, match="Unknown plural category"):
        coerce_translation_payload(
            {
                "schema_version": 2,
                "language_code": "sv",
                "translations": {
                    "{count} files": {"several": "{count} filer"}
                },
            }
        )
    with pytest.raises(ValueError, match="Version-1 translation"):
        coerce_translation_payload(
            {
                "language_code": "sv",
                "translations": {"Language": {"other": "Språk"}},
            }
        )


def test_partial_custom_plural_falls_back_to_builtin_and_scalar_applies_to_all(
    tmp_path: Path,
) -> None:
    language_dir = tmp_path / "languages"
    write_language_file(
        language_dir / "sv.json",
        language_code="sv",
        language_name="Svenska",
        translations={
            "Language": "Språk",
            "{count} files": {"one": "{count} fil"},
        },
    )
    localizer = UiLocalizer(language_dir=language_dir, language_code="sv")
    assert localizer.translate("Language") == "Språk"
    assert localizer.translate("Settings") == "Settings"
    assert localizer.format_plural("{count} files", 1) == "1 fil"
    assert localizer.format_plural("{count} files", 2) == "2 files"

    write_language_file(
        language_dir / "no.json",
        language_code="no",
        language_name="Norsk",
        translations={"{count} files": "{count} filer"},
    )
    scalar = UiLocalizer(language_dir=language_dir, language_code="no")
    assert scalar.format_plural("{count} files", 1) == "1 filer"
    assert scalar.format_plural("{count} files", 7) == "7 filer"


def test_canonical_custom_pack_wins_alias_duplicate_and_reports_it(
    tmp_path: Path,
) -> None:
    language_dir = tmp_path / "languages"
    write_language_file(
        language_dir / "es.json",
        language_code="es",
        language_name="Alias Spanish",
        translations={"Language": "ALIAS"},
    )
    write_language_file(
        language_dir / "es-ES.json",
        language_code="es-ES",
        language_name="Canonical Spanish",
        translations={"Language": "CANONICAL"},
    )
    localizer = UiLocalizer(language_dir=language_dir, language_code="es")
    assert localizer.language_code == "es-ES"
    assert localizer.translate("Language") == "CANONICAL"
    assert any("Ignored duplicate language pack es.json" in warning for warning in localizer.language_warnings)
    assert (language_dir / "es.json").is_file()
    assert (language_dir / "es-ES.json").is_file()


def test_invalid_import_never_replaces_existing_canonical_pack(tmp_path: Path) -> None:
    language_dir = tmp_path / "languages"
    target = language_dir / "sv.json"
    target.parent.mkdir()
    target.write_bytes(b"existing")
    source = tmp_path / "invalid.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "language_code": "sv",
                "translations": {
                    "Found {count} items": {"other": "Hittade objekt"}
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="placeholders"):
        run_language_import(LanguageImportRequest(source, language_dir))
    assert target.read_bytes() == b"existing"
    assert not tuple(language_dir.glob(".*.tmp"))


def test_live_cycle_preserves_state_and_localizes_late_and_model_backed_text(
    tmp_path: Path,
) -> None:
    app = _app()
    root = QMainWindow()
    root.resize(720, 480)
    root.setWindowTitle("Settings")
    central = QWidget(root)
    layout = QVBoxLayout(central)
    label = QLabel("Language", central)
    label.setToolTip("Settings")
    label.setAccessibleName("Language")
    layout.addWidget(label)
    combo = QComboBox(central)
    combo.addItem("Language", "language")
    combo.addItem("Settings", "settings")
    combo.setCurrentIndex(1)
    layout.addWidget(combo)
    tabs = QTabWidget(central)
    tabs.addTab(QWidget(), "Settings")
    tabs.addTab(QWidget(), "Language")
    tabs.setTabToolTip(1, "Settings")
    tabs.setCurrentIndex(1)
    layout.addWidget(tabs)
    browser = QTextBrowser(central)
    browser.setHtml("<p><b>Language</b><br><i>Settings</i></p>")
    layout.addWidget(browser)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok
        | QDialogButtonBox.StandardButton.Cancel,
        parent=central,
    )
    layout.addWidget(buttons)
    model = QStandardItemModel(1, 1, central)
    model.setHorizontalHeaderLabels(["Settings"])
    model.setItem(0, 0, QStandardItem("Language"))
    table = QTableView(central)
    table.setModel(model)
    table.setColumnWidth(0, 173)
    table.selectRow(0)
    layout.addWidget(table)
    root.setCentralWidget(central)
    action = QAction("Settings", root)
    action.setToolTip("Language")
    action.setStatusTip("Settings")
    action.setWhatsThis("Language")
    root.addAction(action)

    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="en")
    revisions: list[tuple[str, int]] = []
    localizer.language_changed.connect(lambda code, revision: revisions.append((code, revision)))
    localizer.activate_runtime_tracking(root, application=app)
    initial_geometry = root.geometry()
    initial_combo_index = combo.currentIndex()
    initial_tab_index = tabs.currentIndex()
    initial_selection = table.selectionModel().selectedRows()[0].row()

    for code, _name in EXPECTED_LANGUAGES:
        localizer.load_language(code)
        localizer.apply_registered_roots()
        assert label.text() == localizer.translate("Language")
        assert label.toolTip() == localizer.translate("Settings")
        assert label.accessibleName() == localizer.translate("Language")
        assert combo.currentIndex() == initial_combo_index
        assert tabs.currentIndex() == initial_tab_index
        assert table.selectionModel().selectedRows()[0].row() == initial_selection
        assert table.columnWidth(0) == 173
        assert root.geometry() == initial_geometry
        assert model.item(0, 0).text() == localizer.translate("Language")
        assert model.headerData(0, Qt.Orientation.Horizontal) == localizer.translate("Settings")
        assert action.text() == localizer.translate("Settings")
        assert action.statusTip() == localizer.translate("Settings")
        assert action.whatsThis() == localizer.translate("Language")
        assert tabs.tabToolTip(1) == localizer.translate("Settings")
        assert (
            buttons.button(QDialogButtonBox.StandardButton.Ok).text()
            == localizer.translate("OK")
        )
        assert (
            buttons.button(QDialogButtonBox.StandardButton.Cancel).text()
            == localizer.translate("Cancel")
        )
        assert browser.toPlainText().splitlines() == [
            localizer.translate("Language"),
            localizer.translate("Settings"),
        ]

    late = QLabel("Settings", central)
    layout.addWidget(late)
    late.show()
    app.processEvents()
    assert late.text() == localizer.translate("Settings")

    label.setText("Ready")
    localizer.apply(label)
    assert label.text() == localizer.translate("Ready")

    localizer.load_language("en")
    localizer.apply_registered_roots()
    assert label.text() == "Ready"
    assert late.text() == "Settings"
    assert revisions[-1] == ("en", localizer.revision)
    localizer.shutdown()
    root.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("frequent_gc", [False, True], ids=["default-gc", "frequent-gc"])
def test_real_main_window_honors_saved_non_english_locale_offscreen(
    tmp_path: Path, frequent_gc: bool,
) -> None:
    settings_path = tmp_path / "saved-german.ini"
    script = "\n".join(
        (
            "import os, sys, gc",
            # Collect as often as possible during QWidgetAction's native menu
            # handoff, which otherwise only happened intermittently on Windows CI.
            "gc.set_threshold(1, 1, 1)" if frequent_gc else "# Default GC thresholds",
            "from pathlib import Path",
            "from time import monotonic",
            "os.environ['QT_QPA_PLATFORM'] = 'offscreen'",
            "os.environ['CDMW_GUI_STARTUP_SMOKE'] = '1'",
            "from PySide6.QtWidgets import QApplication",
            "from PySide6.QtTest import QTest",
            "from cdmw.app.events import AppEventBus",
            "from cdmw.services.service_container import ServiceContainer",
            "from cdmw.services.settings_service import create_settings",
            "from cdmw.ui.main_window import MainWindow",
            "from cdmw.ui.shell.app_context import AppContext",
            "app = QApplication.instance() or QApplication([])",
            # As the app does from start-up on: no automatic collection, and the
            # GUI-thread collector, here on a 1 ms timer, so collections land
            # between events throughout construction and the menu handoff.
            # Automatic collection at threshold 1 could start inside a Qt call
            # such as setStyleSheet's re-polish, which the app never allows.
            *(
                (
                    "import threading",
                    "from cdmw.ui.shell.garbage_collection import ensure_app_garbage_collector",
                    "ensure_app_garbage_collector(app)._timer.setInterval(1)",
                    "assert not gc.isenabled()",
                    "collection_threads = []",
                    "gc.callbacks.append(lambda phase, _info: phase == 'start'"
                    " and collection_threads.append(threading.get_ident()))",
                )
                if frequent_gc else ()
            ),
            f"settings = create_settings(settings_file_path=Path({str(settings_path)!r}))",
            "settings.setValue('appearance/language', 'de')",
            "settings.sync()",
            "context = AppContext(settings, ServiceContainer.create_default(settings=settings), AppEventBus())",
            "window = MainWindow(app_context=context)",
            "assert window.ui_localizer.language_code == 'de'",
            "texture_button = window.compact_workspace.rail.tool_buttons['textures']",
            "assert texture_button.text() == window.ui_localizer.translate('Textures')",
            # A closed tab is left at the old revision and translated when it is
            # opened, so the button is only required to be German once its page
            # has actually been shown. Asserting it before proves nothing a
            # reader could see, and would re-require walking every hidden page.
            "export_button = window.settings_tab.export_language_button",
            "expected_export = window.ui_localizer.translate('Export Language File...')",
            "assert expected_export != 'Export Language File...'",
            # Still closed, so still at the source string. This half is the
            # optimization: a page nobody has opened is never walked.
            "assert export_button.text() == 'Export Language File...', (",
            "    f'Closed page was walked anyway: {export_button.text()!r}.'",
            ")",
            "window.show()",
            "app.processEvents()",
            "window.main_tabs.setCurrentIndex(window.main_tabs.indexOf(window.settings_tab))",
            "app.processEvents()",
            # Open the owning page, then allow its queued Show and translation
            # events to finish. Responsive overflow wrapping can temporarily
            # hide the whole workspace after a single processEvents() call.
            "window.settings_tab.show_settings_section('appearance')",
            "settings_deadline = monotonic() + 2.0",
            "while (not export_button.isVisible() or export_button.text() != expected_export) and monotonic() < settings_deadline:",
            "    QTest.qWait(1)",
            "assert export_button.isVisible(), 'Appearance did not reveal the export button.'",
            # And this half is the contract the optimization must not break.
            "assert export_button.text() == expected_export, (",
            "    f'Revealed page kept {export_button.text()!r}, expected {expected_export!r}.'",
            ")",
            # Presentation numbers re-render in the new locale's grouping too,
            # and are subject to the same deferral: the progress counter lives
            # in Review & Export and is translated when that surface opens.
            "window.reset_progress(1234)",
            "assert window.textures.total_files_value.text() == window.ui_localizer.format_number(1234)",
            "window._handle_language_changed('fr')",
            # Follow the visible user route before opening its review dialog.
            "window.compact_workspace.rail.tool_buttons['textures'].click()",
            "app.processEvents()",
            "window.textures.show_texture_review(operation='upscale')",
            "app.processEvents()",
            # Responsive wrapping and deferred translation are queued after
            # Show. Require the visible counter to reach the current locale.
            "expected_total = window.ui_localizer.format_number(1234)",
            "review_deadline = monotonic() + 2.0",
            "while (not window.textures.total_files_value.isVisible() or window.textures.total_files_value.text() != expected_total) and monotonic() < review_deadline:",
            "    QTest.qWait(1)",
            "assert window.textures.total_files_value.isVisible(), 'Review did not reveal the progress counter.'",
            "assert window.textures.total_files_value.text() == expected_total, (",
            "    f'Counter kept {window.textures.total_files_value.text()!r}, expected {expected_total!r}.'",
            ")",
            *(
                (
                    "assert collection_threads, 'The GUI-thread collector never ran'",
                    "assert set(collection_threads) == {threading.main_thread().ident}, collection_threads",
                )
                if frequent_gc else ()
            ),
            "window._finalize_close()",
            "assert app.property('_cdmw_ui_localizer') is None",
            "window.deleteLater()",
            "app.processEvents()",
            "sys.stdout.flush(); sys.stderr.flush(); os._exit(0)",
        )
    )
    child_profile = tmp_path / "child-profile"
    child_profile.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "CDMW_GUI_STARTUP_SMOKE": "1",
            # A profile of its own, so the fault log below is this child's.
            "CDMW_PROFILE_DIR": str(child_profile),
        },
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    native_fault = ""
    if result.returncode:
        # MainWindow redirects faulthandler to the app log in the profile's
        # workspace, so a native fault's stack is there and not on stderr.
        fault_path = child_profile / "workspace/logs/native_fault_current.log"
        if fault_path.is_file():
            with fault_path.open("rb") as fault_file:
                fault_file.seek(max(0, fault_path.stat().st_size - 8192))
                native_fault = fault_file.read().decode("utf-8", errors="replace")
    assert result.returncode == 0, (
        "Saved-locale production construction failed.\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}\nNATIVE FAULT:\n{native_fault}"
    )


def test_readonly_plain_and_rich_text_switch_back_to_english_and_shutdown_clears_owner(
    tmp_path: Path,
) -> None:
    app = _app()
    root = QWidget()
    plain = QPlainTextEdit("Save", root)
    plain.setReadOnly(True)
    rich = QTextEdit("Save", root)
    rich.setReadOnly(True)
    localizer = UiLocalizer(
        language_dir=tmp_path / "languages",
        language_code="de",
    )
    localizer.activate_runtime_tracking(root, application=app)
    localizer.apply(root)

    assert plain.toPlainText() == "Speichern"
    assert rich.toPlainText() == "Speichern"

    localizer.load_language("en")
    localizer.apply_registered_roots()
    assert plain.toPlainText() == "Save"
    assert rich.toPlainText() == "Save"

    assert app.property("_cdmw_ui_localizer") is localizer
    localizer.shutdown()
    assert app.property("_cdmw_ui_localizer") is None
    root.deleteLater()


def test_runtime_filter_ignores_qt_internal_layout_items(tmp_path: Path) -> None:
    app = _app()
    root = QWidget()
    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="en")
    localizer.activate_runtime_tracking(root, application=app)
    item = QWidgetItem(root)

    assert localizer.eventFilter(item, QEvent(QEvent.Type.LayoutRequest)) is False

    localizer.shutdown()
    root.deleteLater()
    app.processEvents()


def test_locale_aware_presentation_formatters_use_selected_locale(tmp_path: Path) -> None:
    app = _app()
    english = UiLocalizer(language_dir=tmp_path / "languages", language_code="en")
    german = UiLocalizer(language_dir=tmp_path / "languages", language_code="de")
    assert english.format_number(1234.5, decimal_places=1) != german.format_number(
        1234.5,
        decimal_places=1,
    )
    assert german.format_file_size(1536).endswith(" KiB")
    assert german.format_duration(65).endswith(" min 5 s")
    assert german.format_date(date(2026, 7, 29))
    assert german.format_time(time(13, 45, 12))
    assert german.format_datetime(datetime(2026, 7, 29, 13, 45, 12))
    assert "1.234" in german.format_plural("{count} files", 1234)
    assert "1.234" in german.translate_rendered("All items (1,234)")
    assert "1.234" in german.translate_rendered(
        "Found 1234 DDS files. Processing..."
    )
    assert german.translate_rendered("Part (ID 1234)").endswith("(ID 1234)")
    assert german.format(
        "Modified: {when}",
        when=date(2026, 7, 29),
    ).endswith(german.format_date(date(2026, 7, 29)))
    count_label = QLabel()
    german.set_number_text(count_label, 1234)
    assert count_label.text() == german.format_number(1234)
    german.load_language("fr")
    german.apply(count_label)
    assert count_label.text() == german.format_number(1234)
    count_label.deleteLater()
    app.processEvents()


@pytest.mark.parametrize(
    ("code", "representative"),
    (
        ("ja", "日"),
        ("ko", "한"),
        ("zh-Hans", "汉"),
        ("zh-Hant", "繁"),
    ),
)
def test_pyside_cjk_font_resolution_has_real_glyph_coverage(
    code: str,
    representative: str,
    tmp_path: Path,
) -> None:
    app = _app()
    settings = QSettings(str(tmp_path / f"{code}.ini"), QSettings.IniFormat)
    settings.setValue("appearance/language", code)
    settings.setValue("appearance/ui_font_family", "Arial")
    ui_font, _data_font, _density, _scale = _resolved_app_fonts(
        app,
        settings,
        screen_width=1920,
        screen_height=1080,
    )
    assert QFontMetrics(ui_font).inFontUcs4(ord(representative)), (
        code,
        ui_font.family(),
    )


def test_language_selector_size_hint_fits_every_native_label(tmp_path: Path) -> None:
    app = _app()
    settings = QSettings(str(tmp_path / "selector.ini"), QSettings.IniFormat)
    settings.setValue("appearance/language", "zh-Hans")
    settings.setValue("appearance/ui_font_family", "Arial")
    ui_font, _data_font, _density, _scale = _resolved_app_fonts(
        app,
        settings,
        screen_width=1920,
        screen_height=1080,
    )
    combo = QComboBox()
    combo.setFont(ui_font)
    for code, label in EXPECTED_LANGUAGES:
        combo.addItem(label, code)
    combo.ensurePolished()
    longest = max(
        QFontMetrics(combo.font()).horizontalAdvance(label)
        for _code, label in EXPECTED_LANGUAGES
    )
    assert combo.sizeHint().width() >= longest + 24
    combo.deleteLater()


def test_installed_file_dialog_wrapper_localizes_segments_and_restores_selected_filter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app()
    root = QWidget()
    localizer = UiLocalizer(
        language_dir=tmp_path / "languages",
        language_code="de",
    )
    localizer.activate_runtime_tracking(root, application=app)
    captured: dict[str, tuple[object, ...]] = {}

    def fake_get_open_file_name(*args: object, **_kwargs: object) -> tuple[str, str]:
        captured["args"] = args
        return ("chosen.json", str(args[4]))

    monkeypatch.setitem(
        localization_module._FILE_DIALOG_ORIGINALS,
        "getOpenFileName",
        fake_get_open_file_name,
    )
    selected, selected_filter = QFileDialog.getOpenFileName(
        root,
        "Export Language File",
        "",
        "JSON Files (*.json);;All Files (*)",
        "All Files (*)",
    )

    forwarded = captured["args"]
    assert forwarded[1] == localizer.translate("Export Language File")
    assert forwarded[3] == "JSON-Dateien (*.json);;Alle Dateien (*)"
    assert forwarded[4] == "Alle Dateien (*)"
    assert selected == "chosen.json"
    assert selected_filter == "All Files (*)"
    localizer.shutdown()
    root.deleteLater()


def test_static_dialog_status_log_and_custom_empty_state_are_live_localized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RevisionPaintWidget(QWidget):
        def __init__(self, parent: QWidget) -> None:
            super().__init__(parent)
            self.update_calls = 0

        def update(self, *args: object) -> None:
            self.update_calls = getattr(self, "update_calls", 0) + 1
            super().update(*args)

    app = _app()
    root = QWidget()
    localizer = UiLocalizer(
        language_dir=tmp_path / "languages",
        language_code="de",
    )
    localizer.activate_runtime_tracking(root, application=app)
    message_args: list[object] = []
    item_args: list[object] = []

    def fake_information(*args: object, **_kwargs: object) -> object:
        message_args.extend(args)
        return QMessageBox.StandardButton.Ok

    def fake_get_item(*args: object, **_kwargs: object) -> tuple[str, bool]:
        item_args.extend(args)
        return (str(args[3][1]), True)

    monkeypatch.setitem(
        localization_module._STATIC_DIALOG_ORIGINALS,
        ("QMessageBox", "information"),
        fake_information,
    )
    monkeypatch.setitem(
        localization_module._STATIC_DIALOG_ORIGINALS,
        ("QInputDialog", "getItem"),
        fake_get_item,
    )

    QMessageBox.information(root, "Settings", "Language")
    selected, accepted = QInputDialog.getItem(
        root,
        "Settings",
        "Language",
        ["Language", "Settings"],
        0,
        False,
    )
    assert message_args[1:] == [
        localizer.translate("Settings"),
        localizer.translate("Language"),
    ]
    assert item_args[1] == localizer.translate("Settings")
    assert item_args[2] == localizer.translate("Language")
    assert item_args[3] == [
        localizer.translate("Language"),
        localizer.translate("Settings"),
    ]
    assert (selected, accepted) == ("Settings", True)

    status = QStatusBar(root)
    status.showMessage("Language")
    assert status.currentMessage() == localizer.translate("Language")
    custom_buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok,
        root,
    )
    custom_buttons.button(
        QDialogButtonBox.StandardButton.Ok
    ).setText("Create")
    localizer.apply(custom_buttons)
    assert custom_buttons.button(
        QDialogButtonBox.StandardButton.Ok
    ).text() == localizer.translate("Create")
    log = QPlainTextEdit(root)
    log.setReadOnly(True)
    log.appendPlainText("[12:34:56] Language")
    assert log.toPlainText() == (
        "[12:34:56] " + localizer.translate("Language")
    )
    empty = EmptyStateTreeWidget("Language", "Settings", root)
    localizer.apply(empty)
    assert empty.empty_title == localizer.translate("Language")
    assert empty.empty_detail == localizer.translate("Settings")
    empty.set_empty_state("Settings", "Language")
    assert empty.empty_title == localizer.translate("Settings")
    assert empty.empty_detail == localizer.translate("Language")
    painted = RevisionPaintWidget(root)
    localizer.apply(root)
    translated_revision_updates = painted.update_calls

    localizer.load_language("en")
    localizer.apply_registered_roots()
    assert painted.update_calls > translated_revision_updates
    assert status.currentMessage() == "Language"
    assert custom_buttons.button(
        QDialogButtonBox.StandardButton.Ok
    ).text() == "Create"
    assert log.toPlainText() == "[12:34:56] Language"
    assert empty.empty_title == "Settings"
    assert empty.empty_detail == "Language"
    localizer.shutdown()
    root.deleteLater()


def test_readonly_python_model_presentation_roles_translate_without_mutation(
    tmp_path: Path,
) -> None:
    class ReadOnlyPresentationModel(QAbstractTableModel):
        def rowCount(self, _parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
            return 1

        def columnCount(self, _parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
            return 1

        def data(
            self,
            index: QModelIndex,
            role: int = Qt.ItemDataRole.DisplayRole,
        ) -> object:
            if not index.isValid():
                return None
            if role == Qt.ItemDataRole.DisplayRole:
                return "Language"
            if role == Qt.ItemDataRole.ToolTipRole:
                return "Settings"
            return None

        def headerData(  # noqa: N802
            self,
            section: int,
            orientation: Qt.Orientation,
            role: int = Qt.ItemDataRole.DisplayRole,
        ) -> object:
            if (
                section == 0
                and orientation == Qt.Orientation.Horizontal
                and role == Qt.ItemDataRole.DisplayRole
            ):
                return "Settings"
            return None

    app = _app()
    root = QWidget()
    table = QTableView(root)
    model = ReadOnlyPresentationModel(table)
    table.setModel(model)
    localizer = UiLocalizer(
        language_dir=tmp_path / "languages",
        language_code="de",
    )
    localizer.activate_runtime_tracking(root, application=app)
    localizer.apply(root)
    index = model.index(0, 0)
    assert model.data(index) == localizer.translate("Language")
    assert model.data(index, Qt.ItemDataRole.ToolTipRole) == localizer.translate(
        "Settings"
    )
    assert model.headerData(
        0,
        Qt.Orientation.Horizontal,
    ) == localizer.translate("Settings")

    localizer.load_language("en")
    localizer.apply_registered_roots()
    assert model.data(index) == "Language"
    assert model.data(index, Qt.ItemDataRole.ToolTipRole) == "Settings"
    assert model.headerData(0, Qt.Orientation.Horizontal) == "Settings"
    localizer.shutdown()
    root.deleteLater()


def test_unchanged_asset_tree_cells_do_not_emit_model_writes_but_still_switch_language(tmp_path: Path) -> None:
    _app()
    tree = QTreeWidget()
    tree.setColumnCount(1)
    tree.addTopLevelItem(QTreeWidgetItem(['Bip01_Spine2']))
    tree.addTopLevelItem(QTreeWidgetItem(['Language']))
    localizer = UiLocalizer(language_dir=tmp_path / 'languages', language_code='en')
    writes = []
    tree.model().dataChanged.connect(lambda *args: writes.append(args))
    try:
        localizer._apply_model_view(tree)
        assert writes == []
        localizer.load_language('fr')
        localizer._apply_model_view(tree)
        assert tree.topLevelItem(0).text(0) == 'Bip01_Spine2'
        assert tree.topLevelItem(1).text(0) == localizer.translate('Language')
        writes.clear()
        localizer._apply_model_view(tree)
        assert writes == []
        # A live replacement is a new source, even with existing tracking roles.
        tree.topLevelItem(1).setText(0, 'Settings')
        localizer._apply_model_view(tree)
        assert tree.topLevelItem(1).text(0) == localizer.translate('Settings')
        localizer.load_language('en')
        localizer._apply_model_view(tree)
        assert tree.topLevelItem(1).text(0) == 'Settings'
    finally:
        localizer.shutdown()
        tree.deleteLater()


def test_every_composite_widget_kind_restores_its_english_source(tmp_path: Path) -> None:
    """No widget may be translated twice, in any language or on the way back.

    Each kind here has a second widget that reads the same strings -- a
    QTabWidget's tab bar, a combo's popup view and editor, a header view over a
    QTreeWidget's or QTableWidget's own headers. Translating through both stored
    the translation as the English source, which showed up as one language
    surviving a switch to another, and as text mangled by being translated twice.
    """
    app = _app()
    root = QWidget()
    layout = QVBoxLayout(root)

    tabs = QTabWidget(root)
    tabs.addTab(QWidget(), "Archive Browser")
    tabs.setTabToolTip(0, "Model Library")
    layout.addWidget(tabs)

    combo = QComboBox(root)
    combo.addItem("Flat files", "flat")
    layout.addWidget(combo)

    editable = QComboBox(root)
    editable.setEditable(True)
    editable.addItem("Flat files", "flat")
    layout.addWidget(editable)

    tree = QTreeWidget(root)
    tree.setColumnCount(1)
    tree.setHeaderLabels(["Archive Browser"])
    tree.addTopLevelItem(QTreeWidgetItem(["Flat files"]))
    layout.addWidget(tree)

    table = QTableWidget(1, 1, root)
    table.setHorizontalHeaderLabels(["Archive Browser"])
    table.setVerticalHeaderLabels(["Flat files"])
    table.setItem(0, 0, QTableWidgetItem("Archive Files"))
    layout.addWidget(table)

    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="en")
    localizer.activate_runtime_tracking(root, application=app)

    def readings() -> dict[str, str]:
        return {
            "tab": tabs.tabText(0),
            "tab_bar": tabs.tabBar().tabText(0),
            "tab_tooltip": tabs.tabToolTip(0),
            "combo_item": combo.itemText(0),
            "editable_item": editable.itemText(0),
            "tree_header": tree.headerItem().text(0),
            "tree_cell": tree.topLevelItem(0).text(0),
            "table_h_header": table.horizontalHeaderItem(0).text(),
            "table_v_header": table.verticalHeaderItem(0).text(),
            "table_cell": table.item(0, 0).text(),
        }

    english = readings()
    assert set(english.values()) == {"Archive Browser", "Model Library", "Flat files", "Archive Files"}

    for code in ("fr", "de", "ja", "en", "pl", "en"):
        localizer.load_language(code)
        localizer.apply(root)
        expected = {
            key: localizer.translate(english[key])
            for key in english
        }
        assert readings() == expected, code
        # A tab bar reading its QTabWidget's own tabs must agree with it exactly.
        assert readings()["tab_bar"] == readings()["tab"], code

    localizer.load_language("en")
    localizer.apply(root)
    assert readings() == english

    localizer.shutdown()
    root.deleteLater()
    app.processEvents()


def test_text_set_with_a_declared_source_is_not_mistaken_for_a_new_source(
    tmp_path: Path,
) -> None:
    """Code may write ``_i18n_source_*`` and the translated string together.

    That is how a widget holding its own translator reports what the English text
    was. Reading the translated string back as the new source made the next switch
    translate from it, so English never came back.
    """
    app = _app()
    root = QWidget()
    label = QLabel("Archive Browser", root)
    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="de")
    localizer.activate_runtime_tracking(root, application=app)
    localizer.apply(root)
    assert label.text() == localizer.translate("Archive Browser")

    # The owning widget re-renders a *new* English source through its own translator.
    label.setProperty("_i18n_source_text", "Model Library")
    label.setText(localizer.translate("Model Library"))
    localizer.apply(root)
    assert label.text() == localizer.translate("Model Library")

    localizer.load_language("en")
    localizer.apply(root)
    assert label.text() == "Model Library"

    # Text replaced without declaring a source is still adopted as a new source.
    localizer.load_language("de")
    localizer.apply(root)
    label.setText("Flat files")
    localizer.apply(root)
    assert label.text() == localizer.translate("Flat files")
    localizer.load_language("en")
    localizer.apply(root)
    assert label.text() == "Flat files"

    localizer.shutdown()
    root.deleteLater()
    app.processEvents()


def test_template_index_agrees_with_a_full_scan_of_every_rule(tmp_path: Path) -> None:
    """The bucketed lookup is an optimisation, so it must change no outcome.

    Scanning all rules cost about a millisecond per untranslated string, which a
    language switch pays thousands of times.
    """
    _app()
    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="fr")
    assert localizer._template_patterns is None
    assert localizer._compiled_template_patterns == {}
    assert localizer.translate("Model Library") != "Model Library"
    assert localizer._template_patterns is None
    assert localizer.translate_rendered("- Loaded 7 rows")
    rules = localizer._template_patterns
    assert rules is not None
    assert len(rules) > 1_000
    assert sorted(rule.rank for rule in rules) == list(range(len(rules)))
    bucketed = (
        sum(len(group) for group in localizer._template_prefix_index.values())
        + sum(len(group) for group in localizer._template_literal_index.values())
        + len(localizer._template_unfiltered_rules)
    )
    assert bucketed == len(rules), "every rule belongs to exactly one bucket"

    def full_scan(value: str) -> str:
        if value in localizer.translations:
            return localizer.translate(value)
        for rule in rules:
            pattern = localizer._compiled_template_pattern(rule)
            assert pattern is not None
            match = pattern.fullmatch(value)
            if match is None:
                continue
            arguments = {
                field_name: localizer._localize_rendered_argument(
                    match.group(group_name),
                    context=f"{rule.source} {field_name}",
                )
                for group_name, field_name in rule.fields
            }
            translated = localizer.format(rule.source, **arguments)
            if translated != rule.source:
                return translated
        return value

    fillers = ("12", "1,234", "3.5", "Ready", "archive.pac", "C:/x/y.dds", "0", "a b c")
    probes: list[str] = []
    for offset, rule in enumerate(rules):
        values = {
            name: fillers[(offset + index) % len(fillers)]
            for index, (_group, name) in enumerate(rule.fields)
        }
        try:
            probes.append(rule.source.format(**values))
        except (KeyError, ValueError, IndexError):
            continue
    probes.extend(SOURCE_STRING_CATALOGUE[::37])
    probes.extend(
        (
            "",
            "Random line that matches nothing at all",
            "D:/CDMWTEST/file_12.pac",
            "12 / 24",
            "[12:30:05] Wrote 7 files",
            "- Loaded 7 rows",
            "itemicon_prefab_weapon.dds",
        )
    )
    for value in probes:
        localizer._rendered_translation_cache.clear()
        assert localizer._translate_rendered_single(value) == full_scan(value), value[:80]


def test_a_burst_of_new_widgets_costs_one_apply_pass_and_one_root(tmp_path: Path) -> None:
    """Show events from a freshly built subtree must coalesce into a single walk.

    Realising a tool tab raises one show event per widget. One deferred apply each,
    every one re-walking its own subtree and registering itself as another root,
    turned a language switch into tens of seconds of work spread over thousands of
    turns of the event loop -- which is also why text arrived in pieces.
    """
    app = _app()
    root = QWidget()
    layout = QVBoxLayout(root)
    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="de")
    localizer.activate_runtime_tracking(root, application=app)
    localizer.apply(root)
    assert len(localizer._registered_roots) == 1

    passes: list[QWidget] = []
    original = localizer._apply_widget_tree

    def counted(target: QWidget) -> None:
        passes.append(target)
        original(target)

    localizer._apply_widget_tree = counted  # type: ignore[method-assign]

    branch = QWidget(root)
    branch_layout = QVBoxLayout(branch)
    labels = [QLabel("Archive Browser", branch) for _ in range(40)]
    for label in labels:
        branch_layout.addWidget(label)
    layout.addWidget(branch)
    branch.show()
    for _ in range(10):
        app.processEvents()

    assert len(passes) == 1, [type(widget).__name__ for widget in passes]
    assert not localizer._pending_objects
    assert len(localizer._registered_roots) == 1
    assert all(label.text() == localizer.translate("Archive Browser") for label in labels)

    localizer.shutdown()
    root.deleteLater()
    app.processEvents()


def test_layout_animation_children_do_not_retranslate_the_parent(tmp_path: Path) -> None:
    """QMainWindow's temporary geometry animations must not start a translation loop."""
    app = _app()
    root = QWidget()
    label = QLabel("Save", root)
    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="de")
    localizer.activate_runtime_tracking(root, application=app)
    localizer.apply(root)
    for _ in range(3):
        app.processEvents()

    passes = []
    original = localizer._apply_widget_tree

    def counted(target):
        passes.append(target)
        original(target)

    localizer._apply_widget_tree = counted
    animations = []
    try:
        for _ in range(6):
            animation = QPropertyAnimation(root, b"geometry", root)
            animation.setDuration(0)
            animation.setEndValue(root.geometry())
            animation.start()
            animations.append(animation)
            app.processEvents()
        assert passes == []
        assert label.text() == "Speichern"
    finally:
        localizer.shutdown()
        root.deleteLater()
        app.processEvents()


def test_new_controls_and_actions_still_translate_after_parent_was_applied(tmp_path: Path) -> None:
    app = _app()
    root = QWidget()
    localizer = UiLocalizer(language_dir=tmp_path / "languages", language_code="de")
    localizer.activate_runtime_tracking(root, application=app)
    localizer.apply(root)
    try:
        label = QLabel("Save", root)
        action = QAction("Save", root)
        for _ in range(5):
            app.processEvents()
        assert label.text() == "Speichern"
        assert action.text() == "Speichern"
        localizer.load_language("en")
        localizer.apply_registered_roots()
        assert label.text() == "Save"
        assert action.text() == "Save"
    finally:
        localizer.shutdown()
        root.deleteLater()
        app.processEvents()


def test_rich_text_translation_preserves_non_text_blocks() -> None:
    source = "<style>p { color: red; }</style><p>Language</p>"
    translated = localization_module._translate_html_text(
        source,
        lambda value: "Sprache" if value == "Language" else value,
    )
    assert "<style>p { color: red; }</style>" in translated
    assert "<p>Sprache</p>" in translated


def test_pre_qt_startup_localizer_uses_saved_custom_overlay(tmp_path: Path) -> None:
    settings_path = tmp_path / "CrimsonDesertModWorkbench.cfg"
    settings_path.write_text("[appearance]\nlanguage=sv\n", encoding="utf-8")
    write_language_file(
        tmp_path / "languages" / "sv.json",
        language_code="sv",
        language_name="Svenska",
        translations={"Starting application...": "Startar programmet..."},
    )
    localizer = load_startup_localizer(settings_path=settings_path)
    assert localizer.language_code == "sv"
    assert localizer.resolve_message("Starting application...").rendered == "Startar programmet..."
    assert localizer.resolve_message("Opening workspace...").rendered == "Opening workspace..."
    assert len(
        json.dumps(
            localizer.protocol_translations(),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ) < 48 * 1024


def _packaged_source_manifest() -> dict[str, object]:
    return json.loads(
        Path("cdmw/resources/localization/source_manifest.json").read_text(
            encoding="utf-8"
        )
    )


def test_manifest_source_resolution_bounds_loop_carried_self_references() -> None:
    tree = ast.parse(
        "def render():\n"
        "    preset = 'Ready'\n"
        + "    preset = preset\n" * 8
        + "    setText(preset)\n"
    )
    definition = tree.body[0]
    assignments = _python_local_assignments(definition)
    sink = next(
        node
        for node in ast.walk(definition)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "setText"
    )

    sources = list(_python_return_source_nodes(sink.args[0], assignments))

    assert len(sources) == 1
    assert [node.value for node in sources if isinstance(node, ast.Constant)] == ["Ready"]

    names = tuple(f"slot_{index}" for index in range(10))
    dense_assignments = {
        name: tuple(
            ast.Name(id=other, ctx=ast.Load())
            for other in names
            if other != name
        )
        for name in names
    }
    dense_assignments[names[0]] = (
        ast.Constant(value="Ready"),
        *dense_assignments[names[0]],
    )
    dense_sources = list(
        _python_return_source_nodes(
            ast.Name(id=names[0], ctx=ast.Load()),
            dense_assignments,
        )
    )

    assert [node.value for node in dense_sources if isinstance(node, ast.Constant)] == ["Ready"]


def test_generated_manifest_is_current() -> None:
    packaged = _packaged_source_manifest()
    assert _manifest_freshness_view(packaged) == _manifest_freshness_view(
        build_manifest()
    )


def test_manifest_extracts_only_declared_registry_and_catalogue_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import generate_ui_localization_manifest as generator

    sources = {
        "cdmw/ui/shell/compact/registry.py": (
            "COMPACT_CATEGORY_ORDER = ('Asset group', 'Empty group')\n"
            "COMPACT_TOOL_SPECS = (\n"
            "    CompactToolSpec('Tool identifier', 'Positional label', 'Asset group', 'Icon identifier'),\n"
            "    CompactToolSpec(key='Other identifier', label='Keyword label', category='Other group', icon='Other icon'),\n"
            ")\n"
        ),
        "tools/format_explorer/catalogue.py": (
            "TOOLS: dict[str, str] = {'Extension identifier': 'First tool > Second tool / Alternative tool'}\n"
            "_TEXT_TOOL = 'External editor guidance'\n"
            "_NO_TOOL = 'Unavailable guidance'\n"
            "READ_WORDS = {'Read status identifier': 'Read status label'}\n"
            "WRITE_WORDS = {'Write status identifier': 'Write status label'}\n"
            "UNRELATED = {'Unrelated key': 'Unrelated value'}\n"
        ),
        "tools/other/catalogue.py": (
            "READ_WORDS = {'Unrelated status': 'Unrelated status label'}\n"
            "TOOLS = {'Unrelated extension': 'Unrelated tool'}\n"
        ),
        "cdmw/ui/new_item/effect_library_model.py": (
            "CATEGORY_RULES = (('Effect category label', ('internal-token', 'another-token')), )\n"
        ),
        "cdmw/ui/shell/problem_report_catalog.py": (
            "MODEL_SOURCES = ('Input format label',)\n"
            "REPORT_TOOLS = (ReportTool('stable-tool-key', 'Report tool label', ('Affected action label',),\n"
            "    MODEL_SOURCES, 'Item label', 'Item example', 'Reproduction example', 'Tool guidance',\n"
            "    aliases=('Legacy tool alias',)),)\n"
            "ACTION_HELP = {'Affected action label': 'Action guidance'}\n"
            "UNRELATED = ('Internal report value',)\n"
        ),
    }
    for relative, text in sources.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(generator, "ROOT", tmp_path)
    monkeypatch.setattr(generator, "PYTHON_SOURCE_ROOTS", (tmp_path,))

    origins = generator._scan_python()

    assert set(origins) == {
        "Asset group", "Empty group", "Other group",
        "Positional label", "Keyword label",
        "First tool", "Second tool", "Alternative tool",
        "External editor guidance", "Unavailable guidance",
        "Read status label", "Write status label",
        "Effect category label",
        "Report tool label", "Affected action label", "Input format label", "Item label",
        "Item example", "Reproduction example", "Tool guidance", "Action guidance",
    }
    assert origins["Keyword label"][0]["sink"] == "CompactToolSpec"
    assert origins["Read status label"][0]["sink"] == "python-data:READ_WORDS"
    assert origins["Alternative tool"][0]["path"] == "tools/format_explorer/catalogue.py"
    assert origins["Action guidance"][0]["sink"] == "python-data:ACTION_HELP"


def test_generated_manifest_covers_current_registry_and_catalogue_labels() -> None:
    from cdmw.ui.new_item.effect_library_model import CATEGORY_RULES
    from cdmw.ui.shell.compact.registry import COMPACT_CATEGORY_ORDER, COMPACT_TOOL_SPECS
    from cdmw.ui.shell.problem_report_catalog import (
        ACTION_HELP, GAME_INVOLVEMENT, INSTALL_METHODS, MOD_MANAGERS, MOD_STATES,
        REPORT_TOOLS, tool_actions,
    )
    from tools.format_explorer.catalogue import (
        READ_WORDS, TOOLS, WRITE_WORDS, _NO_TOOL, _TEXT_TOOL,
    )

    entries = {entry["key"]: entry for entry in _packaged_source_manifest()["entries"]}
    compact_labels = set(COMPACT_CATEGORY_ORDER) | {
        value for spec in COMPACT_TOOL_SPECS for value in (spec.label, spec.category)
    }
    format_labels = set(READ_WORDS.values()) | set(WRITE_WORDS.values()) | {
        alternative.strip()
        for location in (*TOOLS.values(), _NO_TOOL, _TEXT_TOOL)
        for segment in location.split(" > ")
        for alternative in segment.split(" / ")
    }
    report_labels = set(ACTION_HELP.values()) | set(GAME_INVOLVEMENT + INSTALL_METHODS + MOD_MANAGERS + MOD_STATES)
    for tool in REPORT_TOOLS:
        report_labels.update((tool.label, tool.item_label, tool.item_hint, tool.steps_hint, tool.help))
        report_labels.update(tool_actions(tool))
        report_labels.update(tool.sources)
    report_labels.discard("")
    for relative, labels in (
        ("cdmw/ui/shell/compact/registry.py", compact_labels),
        ("tools/format_explorer/catalogue.py", format_labels),
        ("cdmw/ui/new_item/effect_library_model.py", {name for name, _tokens in CATEGORY_RULES}),
        ("cdmw/ui/shell/problem_report_catalog.py", report_labels),
    ):
        assert labels <= entries.keys()
        for label in labels:
            assert any(
                origin["path"] == relative for origin in entries[label]["origins"]
            ), label


@pytest.mark.parametrize("code", [code for code, _name in EXPECTED_LANGUAGES if code != "en"])
def test_reviewed_navigation_and_authoring_labels_translate_at_runtime(
    code: str, tmp_path: Path,
) -> None:
    localizer = UiLocalizer(language_dir=tmp_path, language_code=code)
    for source in (
        "Browse Archives", "Edit Translations", "Inspect File Formats",
        "Search File Text", "No tool yet",
        "Any text editor (extract, edit, repack)",
        "Choose experiment", "Review the plan", "Apply shader controls",
        "Fire", "Water", "Lightning",
        "Categories are inferred from names; preview the effect to check its appearance.",
        "Timing metadata is unavailable or incomplete.",
        "Invalid existing game material preview textures.",
    ):
        assert localizer.translate_rendered(source) != source, (code, source)


def test_effect_category_translation_preserves_filter_and_resource_identity(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QTableView
    from cdmw.ui.new_item.effect_library_model import EffectLibraryModel, EffectLibraryRow

    app = _app()
    view = QTableView()
    model = EffectLibraryModel(view)
    row = EffectLibraryRow.from_stem("fx_family_a__fire2", None)
    model.replace_rows((row,))
    view.setModel(model)
    localizer = UiLocalizer(language_dir=tmp_path, language_code="de")
    try:
        localizer.activate_runtime_tracking(view, application=app)
        localizer.apply(view)
        index = model.index(0, 0)
        assert model.data(index) == "Feuer"
        assert model.data(index, model.CategoryRole) == "Fire"
        assert model.data(index, model.StemRole) == row.stem
        assert model.data(model.index(0, 1)) == row.label
        notice = "Categories are inferred from names; preview the effect to check its appearance."
        assert localizer.translate_rendered(notice) in model.data(index, Qt.ItemDataRole.ToolTipRole)
        localizer.load_language("en")
        localizer.apply_registered_roots()
        assert model.data(index) == "Fire"
    finally:
        localizer.shutdown()
        view.deleteLater()


def test_generated_manifest_freshness_ignores_only_source_line_movement() -> None:
    expected = {
        "schema": "cdmw_ui_localization_source_manifest_v1",
        "entries": [
            {
                "key": "Open",
                "origins": [
                    {"path": "cdmw/ui/example.py", "line": 10, "sink": "setText"},
                    {
                        "path": "cdmw/ui/example.py",
                        "line": 20,
                        "sink": "setToolTip",
                    },
                ],
            }
        ],
        "exclusions": [],
    }
    moved = json.loads(json.dumps(expected))
    moved["entries"][0]["origins"].reverse()
    moved["entries"][0]["origins"][0]["line"] = 250
    moved["entries"][0]["origins"][1]["line"] = 100
    changed_sink = json.loads(json.dumps(moved))
    changed_sink["entries"][0]["origins"][0]["sink"] = "setStatusTip"

    expected_text = json.dumps(expected)
    assert _content_is_current(MANIFEST_PATH, json.dumps(moved), expected_text)
    assert not _content_is_current(
        MANIFEST_PATH,
        json.dumps(changed_sink),
        expected_text,
    )


def test_generated_manifest_contains_reviewed_source_keys() -> None:
    packaged = _packaged_source_manifest()
    keys = {entry["key"] for entry in packaged["entries"]}
    from cdmw.domain.mesh.shader_controls import EYE_COVER
    assert {EYE_COVER.label, EYE_COVER.note, *(field.label for field in EYE_COVER.fields)} <= keys
    assert {
        "Current fit diagnostics",
        "Minimum body distance:",
        "Minimum authored gap retained:",
        "Preview Caches",
        "Front",
        "Back",
        "Top",
        "DDS",
        "X",
        "Archive Mod Sources",
        "JSON Files",
        "Find matches: {value_0} / {value_1}",
        "Choose Material Color",
        "Preview",
        "Reload Preview",
        "Preview disk cache",
        "Preview package cache",
        "FPS: -- | Frame: -- ms",
        "No asset family",
        "Replacement source:",
        "Anthropic (Claude)",
        "No unapplied source-part changes.",
        "Preparing Browse Archives",
        "Disabled - WIP. Placement swap/package flow is paused.",
        "No skeleton loaded",
        "Partial",
        "AES",
        "pending",
        "Average FPS",
        "Active/hover color",
        "Click anywhere on the body to create a socket at that spot.",
        "attach point in use",
        "Updating app colors and preview panes...",
        "No Matching Topics",
        (
            "No topic contains every search word. Try fewer words or search for "
            "a tool, action, file format, or setting."
        ),
        "{count} topics",
        "Compatible  ·  {value_0} target",
        "Compatible  ·  {value_0} targets",
        ", choose the language and shared theme you want.",
        "Settings > Paths",
        "Choose output folders outside the game folder. Enable and mount finished mods in DMM.",
        (
            "first run checklist setup appearance language layout archive paths "
            "browser tools safety profile texture policy"
        ),
        (
            "to the Crimson Desert folder or package root before the first archive "
            "scan."
        ),
        "Use selection, transforms, brushes, topology, cleanup, normals, UVs, layers, and Morph & Refit where enabled. Each disabled control explains its limit.",
        " Placement workspace has {value_0} prefab/socket chain(s).",
        (
            "An item package (.cdmw) is added on the Mods page. It replaces only the game's own copy "
            "of this prefab and refuses to load after a game update changes that copy. Adding the edit to "
            "an existing item package lets the prefab use a mesh that package's item adds.\n\n"
            "A loose folder holds game-relative files for another mod manager.\n\n"
            "Prefab editing is new and has not yet been confirmed to load in game. "
            "Your game files are untouched either way, so if anything misbehaves, "
            "disable the mod in your manager and delete that package - that is the whole of the fix."
        ),
    } <= keys

    # Imported combo tables are not discovered as direct text sinks. Removing
    # their old help paragraph must not remove translations from the Qt UI.
    from cdmw.ui.archive_browser.static_replacement_viewport_display_modes import (
        MESH_PREVIEW_COMPACT_DISPLAY_MODE_OPTIONS,
        MESH_PREVIEW_DISPLAY_MODE_OPTIONS,
    )

    assert {
        label
        for label, _mode in MESH_PREVIEW_DISPLAY_MODE_OPTIONS + MESH_PREVIEW_COMPACT_DISPLAY_MODE_OPTIONS
    } <= keys


def test_generated_manifest_retires_obsolete_source_keys() -> None:
    packaged = _packaged_source_manifest()
    keys = {entry["key"] for entry in packaged["entries"]}
    assert "Recolor Variants" not in keys
    assert "Compatible  ·  {value_0} target{value_1}" not in keys
    assert "Settings > Archive Locations" not in keys
    assert "Choose an upscaling backend:" not in keys
    assert (
        "first run checklist setup paths native dds workspace ncnn chainner "
        "policy preview compare"
    ) not in keys


def test_generated_manifest_records_expected_origins() -> None:
    packaged = _packaged_source_manifest()
    entries = {entry["key"]: entry for entry in packaged["entries"]}
    assert any(
        origin["sink"] == "python-return:_preview_match_status_text"
        for origin in entries["Find matches: {value_0} / {value_1}"]["origins"]
    )
    assert any(
        origin["sink"] == "python-return:material_sidecar_choose_color_dialog_title"
        for origin in entries["Choose Material Color"]["origins"]
    )
    assert any(
        origin["path"] == "cdmw/ui/mesh_editor/workspace_shell_builder.py"
        and origin["sink"] == "QLabel"
        for origin in entries["FPS: -- | Frame: -- ms"]["origins"]
    )
    assert any(
        origin["sink"] == "EmptyStateTreeWidget"
        for origin in entries["No asset family"]["origins"]
    )
    assert any(
        origin["sink"] == "setData"
        for origin in entries["Replacement source:"]["origins"]
    )
    assert any(
        origin["sink"] == "ProviderPreset"
        for origin in entries["Anthropic (Claude)"]["origins"]
    )
    assert any(
        origin["sink"] == "SourcePartsPendingPresentation"
        for origin in entries["No unapplied source-part changes."]["origins"]
    )
    assert any(
        origin["path"] == "cdmw/ui/archive_browser/remote_window_bridge.py"
        and origin["sink"] == "_set_archive_warmup_overlay"
        for origin in entries["Preparing Browse Archives"]["origins"]
    )
    assert any(
        origin["sink"] == "setItemData"
        for origin in entries[
            "Disabled - WIP. Placement swap/package flow is paused."
        ]["origins"]
    )
    assert any(
        origin["sink"] == "translate_active_ui_text"
        for origin in entries["No skeleton loaded"]["origins"]
    )
    assert entries["Partial"]["manual"] is True
    assert entries["AES"]["manual"] is True
    assert entries["pending"]["manual"] is True
    assert any(
        origin["sink"] == "QTreeWidgetItem"
        for origin in entries["Average FPS"]["origins"]
    )
    assert any(
        origin["sink"] == "addRow"
        for origin in entries["Active/hover color"]["origins"]
    )
    assert any(
        origin["sink"] == "setItemData"
        for origin in entries[
            "Click anywhere on the body to create a socket at that spot."
        ]["origins"]
    )
    assert any(
        origin["sink"] == "translate_active_ui_text"
        for origin in entries["attach point in use"]["origins"]
    )
    assert entries["Updating app colors and preview panes..."]["manual"] is True
    assert entries["No Matching Topics"]["manual"] is True
    assert entries["{count} topics"]["manual"] is True


def test_generated_catalog_validation_is_current() -> None:
    assert validate_catalogs() == (13, len(SOURCE_STRING_CATALOGUE))


def test_html_manifest_keeps_sentence_after_inline_tag() -> None:
    source = "<p><b>Policy</b>. Unsupported controls remain visible.</p>"

    assert ". Unsupported controls remain visible." in _html_segments(source)


def test_first_run_checklist_uses_reviewed_mode_and_navigation_terms() -> None:
    for code in ("de", "es-ES", "es-419", "fr", "it", "pt-BR", "pl", "tr", "ja", "ko", "zh-Hans", "zh-Hant"):
        localizer = UiLocalizer(
            language_dir=Path("__unused__"),
            language_code=code,
        )
        assert localizer.translate("No upscaling") != "No upscaling"
        assert localizer.translate("Settings > Paths") != (
            "Settings > Paths"
        )
        assert localizer.translate("Real-ESRGAN NCNN") == "Real-ESRGAN NCNN"
        assert localizer.translate("chaiNNer") == "chaiNNer"
        assert localizer.translate("or") != "or"
        assert localizer.translate("Use the") != "Use the"
        for source in ("appearance", "blocked", "cancelled", "history", "warning"):
            assert localizer.translate(source) != source

    assert UiLocalizer(
        language_dir=Path("__unused__"), language_code="pl"
    ).translate("General") == "Ogólne"
    assert UiLocalizer(
        language_dir=Path("__unused__"), language_code="fr"
    ).translate("Settings > Paths") == "Paramètres > Chemins"
    assert UiLocalizer(
        language_dir=Path("__unused__"), language_code="zh-Hans"
    ).translate("Settings > Paths") == "设置 > 路径"


def test_russian_is_not_built_in_a_saved_choice_opens_in_english_and_a_file_still_imports(tmp_path) -> None:
    """Russian left the built-in languages (Alpha.8): an earlier choice of it opens English,
    and a Russian language file can still be imported as a custom language."""

    from cdmw.domain.localization import BUILTIN_LANGUAGE_CODES
    from cdmw.ui.localization import write_language_file

    assert "ru" not in BUILTIN_LANGUAGE_CODES
    assert not (Path(localization_module.__file__).parents[1] / "resources" / "localization" / "ru.json").exists()
    saved = UiLocalizer(language_dir=tmp_path / "languages", language_code="ru")
    assert saved.language_code == "en" and saved.translate("Mesh Editor") == "Mesh Editor"

    source = tmp_path / "russian.json"
    write_language_file(source, language_code="ru", language_name="Русский",
                        translations={"Mesh Editor": "Редактор сетки"})
    imported = UiLocalizer(language_dir=tmp_path / "languages", language_code="en")
    code, name, _path = imported.import_language_file(source)
    assert (code, name, imported.language_code) == ("ru", "Русский", "ru")
    assert imported.translate("Mesh Editor") == "Редактор сетки"
    assert ("ru", "Русский") in imported.available_languages()


def test_a_localizer_deleted_without_a_shutdown_is_no_longer_the_applications(tmp_path: Path) -> None:
    from shiboken6 import delete

    from cdmw.services.active_ui_translation import active_ui_localizer

    app = QApplication.instance() or QApplication([])
    root = QWidget()
    gone, kept = (UiLocalizer(language_dir=tmp_path / name, language_code="en") for name in ("a", "b"))
    gone.activate_runtime_tracking(root, application=app)
    assert active_ui_localizer() is gone
    delete(gone)
    assert app.property("_cdmw_ui_localizer") is None and active_ui_localizer() is None

    earlier = UiLocalizer(language_dir=tmp_path / "c", language_code="en")
    earlier.activate_runtime_tracking(root, application=app)
    kept.activate_runtime_tracking(root, application=app)
    delete(earlier)
    assert active_ui_localizer() is kept
    kept.shutdown()


def test_manifest_propagates_wrapper_and_constructor_arguments_across_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import generate_ui_localization_manifest as generator

    monkeypatch.setattr(generator, "ROOT", tmp_path)
    monkeypatch.setattr(generator, "PYTHON_SOURCE_ROOTS", (tmp_path,))
    (tmp_path / "view.py").write_text(
        "def render():\n"
        "    post('Hidden key', title='Visible heading')\n"
        "    Panel('Hidden identifier', label='Visible caption')\n",
        encoding="utf-8",
    )
    helpers = tmp_path / "wrappers.py"
    source = (
        "def post(token, *, title):\n"
        "    relay(title, token)\n"
        "def relay(label, token):\n"
        "    post(token, title=label)\n"
        "    setText(label)\n"
        "class Panel:\n"
        "    def __init__(self, key, *, label):\n"
        "        Caption(key, label)\n"
        "class Caption:\n"
        "    def __init__(self, ignored, caption):\n"
        "        post(ignored, title=caption)\n"
    )
    helpers.write_text(source, encoding="utf-8")
    assert generator._scan_python() == {
        "Visible heading": [{"path": "view.py", "line": 2, "sink": "post"}],
        "Visible caption": [{"path": "view.py", "line": 3, "sink": "Panel"}],
    }

    # Same path, size and timestamp. Only the argument reaching the UI changed.
    original = helpers.stat()
    helpers.write_text(source.replace("setText(label)", "setText(token)"), encoding="utf-8")
    os.utime(helpers, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert generator._scan_python() == {
        "Hidden key": [{"path": "view.py", "line": 2, "sink": "post"}],
        "Hidden identifier": [{"path": "view.py", "line": 3, "sink": "Panel"}],
    }
    helpers.unlink()
    assert generator._scan_python() == {}


def test_manifest_follows_recursive_returns_and_keeps_function_scopes_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import generate_ui_localization_manifest as generator

    monkeypatch.setattr(generator, "ROOT", tmp_path)
    monkeypatch.setattr(generator, "PYTHON_SOURCE_ROOTS", (tmp_path,))
    (tmp_path / "view.py").write_text(
        "def render():\n"
        "    title, detail = summary()\n"
        "    setText(f'Summary: {title} ({detail})')\n"
        "    label = 'Outer label'\n"
        "    def nested():\n"
        "        label = 'Inner label'\n"
        "        setText(label)\n"
        "    setText(label)\n"
        "def summary():\n"
        "    return describe()\n"
        "def describe():\n"
        "    return recurse() if flag else 'Summary text'\n"
        "def recurse():\n"
        "    return describe() if flag else 'Detail text'\n"
        "class Other:\n"
        "    async def describe(self):\n"
        "        return 'Other description'\n",
        encoding="utf-8",
    )

    def origin(line: int, sink: str) -> list[dict[str, object]]:
        return [{"path": "view.py", "line": line, "sink": sink}]

    assert generator._scan_python() == {
        "Summary: {value_0} ({value_1})": origin(3, "setText"),
        "Inner label": origin(7, "setText"),
        "Outer label": origin(8, "setText"),
        "Summary text": origin(12, "python-return:describe"),
        "Detail text": origin(14, "python-return:recurse"),
        "Other description": origin(17, "python-return:describe"),
    }


def test_manifest_traces_aliases_without_losing_distinct_subscript_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import generate_ui_localization_manifest as generator

    monkeypatch.setattr(generator, "ROOT", tmp_path)
    monkeypatch.setattr(generator, "PYTHON_SOURCE_ROOTS", (tmp_path,))
    (tmp_path / "view.py").write_text(
        "def render():\n"
        "    rows = labels()\n"
        "    alias = rows\n"
        "    rows = alias\n"
        "    alias = rows[first()]\n"
        "    alias = rows[second()]\n"
        "    setText(alias)\n"
        "    identifier = private()\n"
        "    setText(lookup(identifier))\n"
        "def labels(): return 'Row label'\n"
        "def first(): return 'First index'\n"
        "def second(): return 'Second index'\n"
        "def private(): return 'Hidden identifier'\n",
        encoding="utf-8",
    )
    assert set(generator._scan_python()) == {"Row label", "First index", "Second index"}


def test_rust_localization_lexer_keeps_offsets_and_raw_string_boundaries() -> None:
    from scripts.rust_ui_localization import Token, tokens

    source = """// heading
    draw('x', '\\n', r##"First "# label"##, "End");"""
    items = tokens(source)
    assert [item.text for item in items] == [
        "draw", "(", "'x'", ",", r"'\n'", ",", 'r##"First "# label"##', ",", '"End"', ")", ";",
    ]
    assert all(source[item.start:item.end] == item.text for item in items)
    begin = source.index('r##')
    end = source.index(', "End"')
    assert items[6] == Token(source[begin:end], begin, end, 'First "# label')
    assert items[8].value == "End"
    with pytest.raises(ValueError, match="Unterminated Rust raw string"):
        tokens('draw(r##"Unclosed"#)')


def test_accelerator_count_distinguishes_shortcuts_escapes_and_entities() -> None:
    from scripts.validate_ui_localization_catalogs import _accelerator_count

    assert _accelerator_count("Plain text") == 0
    assert _accelerator_count("Rock && Roll &amp; &#38; &#x26; & _&") == 0
    assert _accelerator_count("&&&Open &2 &雪 &! &_ &") == 3
    assert _accelerator_count("&File && &Edit &amp; &View") == 3
