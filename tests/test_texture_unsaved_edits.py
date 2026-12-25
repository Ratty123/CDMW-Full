"""Texture work that is not on disk is never dropped without asking."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from cdmw.ui.texture_editor_tab import TextureEditorTab
from cdmw.ui.texture_workflow import close_prompt
from cdmw.ui.texture_workflow.pbr_studio.state import PbrStudioState


def _wait(predicate, timeout: float = 20.0) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(0.005)


@pytest.fixture
def editor(tmp_path: Path):
    _app = QApplication.instance() or QApplication([])
    picture = tmp_path / "coat.png"
    Image.new("RGBA", (64, 64), (90, 80, 70, 255)).save(picture)
    tab = TextureEditorTab(
        settings=QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat),
        base_dir=tmp_path,
        get_png_root=lambda: "",
        get_original_dds_root=lambda: "",
    )
    tab.open_source_path(picture)
    _wait(lambda: tab._sessions and not tab._busy())
    try:
        yield tab
    finally:
        tab.shutdown()
        tab.deleteLater()
        QApplication.processEvents()


def _paint(tab) -> None:
    tab._set_active_tool("paint")
    tab._handle_canvas_stroke({"tool": "paint", "points": [(10, 10), (40, 40)]})


def test_a_painted_texture_is_unsaved_until_it_is_saved_or_undone(editor, tmp_path: Path) -> None:
    assert editor.unsaved_sessions() == []
    _paint(editor)
    assert [session.label for session in editor.unsaved_sessions()] == ["coat"]
    editor.undo()
    assert editor.unsaved_sessions() == []
    editor.redo()
    editor.save_project_to(tmp_path / "coat.ctfedit.json")
    _wait(lambda: not editor._busy())
    assert editor.unsaved_sessions() == []
    _paint(editor)
    assert len(editor.unsaved_sessions()) == 1


def test_an_archive_texture_opened_twice_stays_one_document(editor, tmp_path: Path, monkeypatch) -> None:
    """The preview cache names its files with the long path prefix, the open document does not."""

    from cdmw.ui.texture_workflow import editor_file_io_ui

    monkeypatch.setattr(editor_file_io_ui, "logical_path", lambda path: Path(str(path).removeprefix("//?")))
    picture = tmp_path / "coat.png"
    assert editor._find_existing_source_session_fast(f"//?{picture}") == 0
    assert editor._find_existing_source_session_fast(f"//?{picture}2") == -1


def test_opening_a_project_that_is_open_shows_it_instead_of_a_second_copy(editor, tmp_path: Path) -> None:
    project = tmp_path / "coat.ctfedit.json"
    editor.save_project_to(project)
    _wait(lambda: not editor._busy())
    editor.load_project(project)
    _wait(lambda: not editor._busy())
    assert len(editor._sessions) == 1


@pytest.mark.parametrize("answer", [QMessageBox.Yes, QMessageBox.No])
def test_closing_names_the_unsaved_textures_and_asks(editor, monkeypatch, answer) -> None:
    asked: list[str] = []

    def question(_parent, _title, text, *_args):
        asked.append(text)
        return answer

    monkeypatch.setattr(close_prompt.QMessageBox, "question", question)
    window = SimpleNamespace(textures=SimpleNamespace(editor_container=editor, _pbr_studio_widget=None))
    assert close_prompt.texture_edits_allow_close(window) and not asked
    _paint(editor)
    assert close_prompt.texture_edits_allow_close(window) is (answer == QMessageBox.Yes)
    assert "coat" in asked[0]


def test_pbr_studio_reports_paint_but_not_the_demo_or_an_opened_map() -> None:
    state = PbrStudioState()
    state.paint_stroke_uv([(0.5, 0.5)])
    assert not state.has_unsaved_edits()
    state.apply_loaded_maps({"albedo": (Path("coat.dds"), np.full((64, 64, 4), 128, np.uint8))})
    assert not state.has_unsaved_edits()
    state.paint_stroke_uv([(0.5, 0.5)])
    assert state.has_unsaved_edits()
    state.mark_saved()
    assert not state.has_unsaved_edits()
    state.apply_loaded_maps({"normal": (Path("coat_n.dds"), np.full((64, 64, 4), 128, np.uint8))})
    assert not state.has_unsaved_edits()
