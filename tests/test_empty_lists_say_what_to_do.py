"""An empty page names the next step in its middle, with the button that does it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from cdmw.models import ArchiveEntry
from cdmw.ui.archive_browser.list_empty_state import (
    ARCHIVE_NO_MATCH_TEXT,
    ARCHIVE_NOT_SCANNED_TEXT,
    ArchiveListEmptyState,
)
from cdmw.ui.archive_browser.model import ArchiveBrowserTreeView


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _archive():
    calls = []
    return SimpleNamespace(
        archive_tree=ArchiveBrowserTreeView(), archive_remote_bridge=None, archive_remote_query_pending=False,
        archive_remote_total_matches=0, archive_entries=[], archive_filtered_entries=[], calls=calls,
        scan_archives=lambda: calls.append("scan"), _clear_archive_filters=lambda: calls.append("clear"),
    )


def _show(archive, entries) -> None:
    archive.archive_filtered_entries = entries
    archive.archive_tree.set_archive_state(entries, mode="flat")


def test_the_file_list_offers_a_scan_and_then_a_way_out_of_an_empty_search(app, tmp_path) -> None:
    archive = _archive()
    empty = ArchiveListEmptyState(archive)
    archive.archive_tree.resize(500, 600)
    archive.archive_tree.show()

    empty.refresh()
    assert empty.panel.isVisible()
    assert empty.panel.sentence_label.text() == ARCHIVE_NOT_SCANNED_TEXT
    assert empty.panel.geometry() == archive.archive_tree.viewport().rect()
    empty.panel.button.click()
    assert archive.calls == ["scan"]

    # While the files are read the list says nothing: the progress has its own place.
    archive.archive_remote_query_pending = True
    empty.refresh()
    assert not empty.panel.isVisible()

    entries = [ArchiveEntry(f"character/a_{index}.pac", tmp_path / "0.pamt", tmp_path / "0.paz", 0, 1, 1, 0, 0)
               for index in range(3)]
    archive.archive_remote_query_pending = False
    archive.archive_entries = entries
    _show(archive, entries)
    empty.refresh()
    assert not empty.panel.isVisible()

    _show(archive, [])
    empty.refresh()
    assert empty.panel.isVisible()
    assert empty.panel.sentence_label.text() == ARCHIVE_NO_MATCH_TEXT
    empty.panel.button.click()
    assert archive.calls == ["scan", "clear"]
    archive.archive_tree.close()


def test_the_list_notices_new_rows_by_itself(app, tmp_path) -> None:
    from PySide6.QtTest import QTest

    archive = _archive()
    empty = ArchiveListEmptyState(archive)
    archive.archive_tree.resize(500, 600)
    archive.archive_tree.show()
    QTest.qWait(300)
    assert empty.panel.isVisible()

    entries = [ArchiveEntry("character/a.pac", tmp_path / "0.pamt", tmp_path / "0.paz", 0, 1, 1, 0, 0)]
    archive.archive_entries = entries
    _show(archive, entries)
    QTest.qWait(300)
    assert not empty.panel.isVisible()
    archive.archive_tree.close()


def test_audio_shows_one_message_until_the_game_is_scanned(app, tmp_path) -> None:
    from cdmw.ui.audio_studio.workspace import AUDIO_NOT_SCANNED_TEXT, AudioStudioHost, AudioStudioWorkspace

    workspace = AudioStudioWorkspace(AudioStudioHost(entries_by_normalized_path=dict, cache_dir=tmp_path))
    try:
        workspace.refresh()
        assert workspace.work_switch.is_empty()
        assert workspace.empty_state.sentence_label.text() == AUDIO_NOT_SCANNED_TEXT
        assert workspace.empty_state.command_id == "shell.open.archive_browser"
        workspace.host.entries_by_normalized_path = lambda: {"sound/a.bnk": ()}
        workspace.refresh()
        assert not workspace.work_switch.is_empty()
    finally:
        workspace.shutdown()
        workspace.close()
