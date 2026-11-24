"""Headless UI & HUD Studio: lazy registration, Quick-Tweaks, stylesheets, merger, export, drafts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from cdmw.core.ui_css_patch import parse_css_bytes
from cdmw.domain.ui_hud.quick_tweaks import SAFE_ZONE_FILE, target_by_id
from tests.ui_hud_fixtures import FakeUiIndex, fake_game_files


def _app():
    return QApplication.instance() or QApplication([])


def wait_for(condition, timeout=10.0):
    app = _app()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    app.processEvents()
    return bool(condition())


@pytest.fixture
def studio(tmp_path):
    from cdmw.ui.ui_hud_studio.workspace import UiHudStudioWorkspace

    _app()
    index = FakeUiIndex(fake_game_files())
    widget = UiHudStudioWorkspace(index_loader=lambda _root, _stop: index, draft_file=tmp_path / "draft.json")
    assert wait_for(lambda: widget.index is not None), widget.status.text()
    yield widget
    widget.shutdown()
    widget.runner.wait(5000)
    widget.close()
    widget.deleteLater()
    _app().processEvents()


def test_tab_is_registered_lazily_in_both_shells():
    from cdmw.ui.shell import tool_tabs
    from cdmw.ui.shell.compact.registry import compact_tool_spec
    from cdmw.ui.shell.compact.snapshots import _SNAPSHOT_PROVIDERS, _TOOL_CONTAINER_ATTRIBUTES
    from cdmw.ui.shell.close_controller import WORKER_TAB_NAMES

    spec = compact_tool_spec("ui_hud_studio")
    assert spec is not None and spec.category == "Authoring" and spec.label == "UI & HUD Studio"
    assert tool_tabs._LAZY_TOOL_UI_MODULES["ui_hud_studio"] == ("cdmw.ui.ui_hud_studio.workspace",)
    assert callable(getattr(tool_tabs.ShellToolTabsMixin, "_create_ui_hud_studio_tab"))
    assert _TOOL_CONTAINER_ATTRIBUTES["ui_hud_studio"] == "ui_hud_studio_tab" and "ui_hud_studio" in _SNAPSHOT_PROVIDERS
    assert "ui_hud_studio_tab" in WORKER_TAB_NAMES
    # Importing the shell's tab module must not import the studio (it is built on first open).
    probe = ("import sys, cdmw.ui.shell.tool_tabs, cdmw.ui.shell.compact.registry; "
             "print(any(name.startswith('cdmw.ui.ui_hud_studio') or name.startswith('cdmw.domain.ui_hud') "
             "for name in sys.modules))")
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=120,
                         env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert out.stdout.strip() == "False", out.stderr


def test_quick_tweak_controls_write_css_deltas(studio):
    row = studio.quick_tweaks.rows["minimap"]
    row.opacity.setValue(40)
    row.hidden.setChecked(True)
    edits = {(e.path, e.property): e.value for e in studio.recipe.css}
    assert edits[((".minimap-hud",), "opacity")] == "0.4"
    assert edits[((".minimap-hud",), "display")] == "none"
    assert studio.recipe.tweaks["minimap"] == {"hidden": True, "opacity": 0.4}
    row.hidden.setChecked(False)
    row.opacity.setValue(100)
    assert not studio.recipe.css and "minimap" not in studio.recipe.tweaks
    studio.quick_tweaks.safe_zone.setCurrentIndex(studio.quick_tweaks.safe_zone.findData("21x9"))
    assert {e.path[0] for e in studio.recipe.css} == {".ui-view-max-size", ".ui-view-max-size-21-9"}
    studio.quick_tweaks.text_scale.setValue(150)
    assert any(e.property == "font-size" and e.value == "48px" for e in studio.recipe.css)
    studio.quick_tweaks.reset_all()
    assert not studio.recipe.css and not studio.recipe.tweaks


def test_start_from_preset_and_reopen_shows_controls(studio, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    studio.start_from("compact")
    assert studio.recipe.preset == "compact" and studio.recipe.css
    assert studio.quick_tweaks.rows["minimap"].scale.value() == 85
    assert studio.quick_tweaks.rows["minimap"].anchor.currentData() == "left-bot"


def test_stylesheet_page_parses_off_thread_and_edits(studio):
    page = studio.stylesheets
    page.load_file(SAFE_ZONE_FILE)
    assert wait_for(lambda: page.current_document is not None)
    items = page.rules.findItems("!none", Qt.MatchFlag.MatchContains)
    page.rules.setCurrentItem(items[0])
    assert page.properties.rowCount() == 1
    page.prop_name.setText("display")
    page.prop_value.setText("block")
    page.set_property()
    assert [(e.path, e.value) for e in studio.recipe.css] == [(("!none",), "block")]
    page.prop_value.setText("x; y")
    page.set_property()
    assert len(studio.recipe.css) == 1 and "value" in page.message.text()
    page.new_selector.setText("#MyNewWidget")
    page.prop_name.setText("opacity")
    page.prop_value.setText("0.5")
    page.add_rule()
    assert studio.recipe.css[-1].path == ("#MyNewWidget",)
    page.revert_property()  # current rule is still !none with prop "opacity": nothing to undo there
    assert len(studio.recipe.css) == 2


def test_merger_page_merges_installed_mods(studio, tmp_path):
    mods = tmp_path / "mods"
    vanilla = studio.index.read(SAFE_ZONE_FILE)
    for name, data in (("Wide", vanilla.replace(b"3000px", b"2520px")),
                       ("Tall", vanilla.replace(b"1080px", b"900px"))):
        target = mods / name / "ui" / "xml" / "gamecommon.css"
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
    page = studio.merger
    page.folder.setText(str(mods))
    page.scan()
    assert wait_for(lambda: page.mod_list.count() == 2)
    for row in range(2):
        page.mod_list.item(row).setCheckState(Qt.CheckState.Checked)
    page.merge()
    assert wait_for(lambda: page.use_button.isEnabled()), page.notes.toPlainText()
    page.use_merged()
    assert {e.value for e in studio.recipe.css} == {"2520px", "900px"}


def test_export_reopen_and_rebase(studio, tmp_path):
    studio.quick_tweaks.rows["quest"].hidden.setChecked(True)
    page = studio.export_page
    page.title.setText("Studio HUD")
    page.folder.setText(str(tmp_path / "out"))
    page.export()
    assert wait_for(lambda: page.last_result is not None), page.output.toPlainText()
    folder = tmp_path / "out" / "Studio HUD"
    quest_file = target_by_id("quest").file
    css = parse_css_bytes(folder.joinpath(*quest_file.split("/")).read_bytes())
    assert css.find(("#QuestHudWrap",)).get("display") == "none"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["ui_hud_edits"]["tweaks"]["quest"] == {"hidden": True}

    studio.clear_recipe()
    assert studio.recipe.empty
    studio.reopen_mod(folder)
    assert studio.opened_mod == folder and studio.recipe.css
    assert studio.quick_tweaks.rows["quest"].hidden.isChecked()
    studio.rebase_current()
    assert wait_for(lambda: getattr(studio, "last_rebase", None) is not None)
    assert "No game file" in studio.export_page.output.toPlainText()


def test_recipe_files_and_draft_recovery(studio, tmp_path):
    from cdmw.ui.ui_hud_studio.workspace import UiHudStudioWorkspace

    studio.quick_tweaks.rows["crosshair"].hidden.setChecked(True)
    path = tmp_path / "recipe.json"
    assert studio.save_recipe_file(path)
    studio.save_draft_now()
    studio.clear_recipe()
    assert studio.open_recipe_file(path) and studio.recipe.css
    assert not studio.open_recipe_file(tmp_path / "missing.json")

    studio.save_draft_now()
    index = studio.index
    again = UiHudStudioWorkspace(index_loader=lambda _r, _s: index, draft_file=tmp_path / "draft.json", autoload=False)
    try:
        assert again.recipe.css == studio.recipe.css
        assert not again.banner.isHidden() and "Recovered" in again.banner.text()
        # The recovered draft shows on every page, not just in the banner.
        assert again.edits_page.table.rowCount() == len(studio.recipe.css)
        assert again.quick_tweaks.rows["crosshair"].hidden.isChecked()
    finally:
        again.shutdown()
        again.deleteLater()


def test_fonts_page_checks_a_replacement(studio, tmp_path):
    from tests.ui_hud_fixtures import make_font

    page = studio.fonts
    page.refresh()
    latin = tmp_path / "latin.ttf"
    latin.write_bytes(make_font([(0x20, 0x7E)]))
    page.check_and_add("ui/fonts/basefont_kor.ttf", latin)
    assert wait_for(lambda: studio.recipe.replacements)
    assert "Korean" in page.report.toPlainText()
    bogus = tmp_path / "bogus.ttf"
    bogus.write_bytes(b"nope")
    page.check_and_add("ui/fonts/basefont_eng.ttf", bogus)
    assert wait_for(lambda: "was not added" in page.report.toPlainText())
    assert [item.target for item in studio.recipe.replacements] == ["ui/fonts/basefont_kor.ttf"]


def test_atlas_page_lists_sprites(studio):
    page = studio.atlases
    page.ensure_loaded()
    assert wait_for(lambda: page.load is not None)
    page.search.setText("cd_icon")
    assert page.sprites.rowCount() == 2


def test_runner_drops_stale_and_cancelled_results():
    from cdmw.workers.ui_hud_workers import UiHudTaskRunner

    _app()
    runner = UiHudTaskRunner()
    got = []
    runner.finished.connect(lambda channel, result: got.append((channel, result)))
    release = threading.Event()
    started = threading.Event()
    seen_stop = []

    def slow(stop):
        started.set()
        release.wait(5)
        seen_stop.append(stop.is_set())
        return "old"

    runner.submit("css", slow)
    assert started.wait(5)
    runner.submit("css", lambda stop: "new")  # cancels the running first one; its result is dropped
    assert wait_for(lambda: got == [("css", "new")])
    release.set()
    assert runner.wait(5000)
    _app().processEvents()
    assert got == [("css", "new")] and seen_stop == [True]

    # Cancelled before a pool thread picks it up: the task body never runs.
    blocker = threading.Event()
    runner.submit("a", lambda stop: blocker.wait(5))
    runner.submit("b", lambda stop: blocker.wait(5))
    ran = []
    runner.submit("export", lambda stop: ran.append(1))
    runner.cancel("export")
    blocker.set()
    assert runner.wait(5000)
    _app().processEvents()
    assert ran == [] and ("export", None) not in got
    runner.shutdown()
    assert runner.submit("css", lambda stop: "late") == 0
    runner.deleteLater()


def test_browse_archives_jump_opens_the_owning_page(studio):
    from cdmw.ui.archive_browser.ui_hud_actions import is_ui_hud_path, open_ui_hud_studio

    assert is_ui_hud_path("ui/xml/gamemain/play/hudview2.css")
    assert is_ui_hud_path("UI/bin__/timerhud_game.uibinary") and is_ui_hud_path("ui/fonts/basefont.ttf")
    assert is_ui_hud_path("ui/xml/texture/cd_common_00.xml") and is_ui_hud_path("ui/texture/x.ani")
    assert not is_ui_hud_path("ui/texture/cd_common_00.dds") and not is_ui_hud_path("ui/fonts/imagefont/a.xml")

    class Shell:
        def __init__(self):
            self.ui_hud_studio_tab = studio
            self.activated = []

        def _activate_tool_key(self, key):
            self.activated.append(key)

    shell = Shell()
    assert open_ui_hud_studio(shell, "ui/xml/texture/cd_test_00.xml")
    assert shell.activated == ["ui_hud_studio"] and studio.tabs.currentWidget() is studio.atlases
    open_ui_hud_studio(shell, SAFE_ZONE_FILE)
    assert studio.tabs.currentWidget() is studio.stylesheets
    assert studio.stylesheets.files.currentItem().data(Qt.ItemDataRole.UserRole) == SAFE_ZONE_FILE


def test_layouts_page_decodes_off_thread_and_records_settled_edits(studio):
    from tests.ui_hud_fixtures import LAYOUT_FILE

    page = studio.extra_pages["dom"]
    studio.focus_game_path(LAYOUT_FILE.upper())
    assert studio.tabs.currentWidget() is page
    assert wait_for(lambda: page.document is not None), page.message.text()
    assert "byte for byte" in page.message.text() and page.tree.topLevelItemCount() == 2   # root + component
    match = Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive
    page.tree.setCurrentItem(page.tree.findItems("#TestHudLabel", match, 0)[0])
    assert page.classes_edit.text() == "font-text-main test-label" and page.texts.count() == 2
    page.classes_edit.setText("test-label font-title-main")
    assert page.set_classes()
    assert [(edit.op, edit.value) for edit in studio.recipe.dom] == [("classes", ("font-title-main", "test-label"))]
    page.texts.setCurrentRow(1)                      # a $...$ expression text
    page.text_edit.setText("plain")
    assert not page.set_text() and "expression" in page.message.text()
    page.texts.setCurrentRow(0)
    page.text_edit.setText("Hello there")
    assert page.set_text() and len(studio.recipe.dom) == 2
    assert page.tree.currentItem().text(0).startswith("* ")
    page.tree.setCurrentItem(page.tree.findItems("test-left", match, 2)[0])
    assert not page.set_classes_button.isEnabled() and "Override record" in page.title.text()
    page.tree.setCurrentItem(page.tree.findItems("#TestHudLabel", match, 0)[0])
    page.undo_element()
    assert studio.recipe.dom == ()
