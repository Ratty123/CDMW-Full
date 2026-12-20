"""Owned chart, clip and blend fixtures. No game files or archive writers."""

from dataclasses import replace
import struct
import threading
from types import SimpleNamespace

import pytest

from cdmw.core.action_chart_binary import (
    ActionChartError, ChartValueEdit, apply_chart_value_edits, decode_action_chart, frame_tag_type,
)
from cdmw.domain.cancellation import RunCancelled
from cdmw.services.action_chart_edit_service import ChartArchiveIndex, animation_value_rows
from cdmw.services.action_chart_timing import (
    BlendWindow, blend_path, blend_window, clip_blend_uses, clip_durations, phase_end,
)
from tests.test_action_chart_binary import CLIPS, TABLES, chart_bytes
from tests.test_action_chart_editor import PATH, _clip_bytes, _editor, _value_row
from tests.test_placement_studio_animation_editor import _wait
from tools.placement_studio import motionblending as mb
from tools.placement_studio.combat_tracks import animation_tracks


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("tag,name", [
    (12, "AttackCancel"), (14, "Restart"), (15, "MoveCancel"), (16, "EvadeCancel"),
    (25, "SitNormal"), (0, "ID 0"), (0xFFFFFFFF, "ID 4294967295"),
])
def test_tag_is_read_only_in_both_editors(app, tag, name):
    buf = bytearray(chart_bytes())
    at = decode_action_chart(bytes(buf)).animations[0].array("frameTag").offset
    struct.pack_into("<I", buf, at + 8, tag)
    data = bytes(buf)
    chart = decode_action_chart(data)
    assert frame_tag_type(chart.animations[0], data, 0) == tag
    rows = [r for r in animation_value_rows(chart, data, 0) if r.field.startswith("frame_tag.")]
    assert [r.tag_type for r in rows] == [tag, tag]
    bar, = [b for b in animation_tracks(chart, data, 0).bars if b.source == "frameTag"]
    assert name in bar.label and str(tag) in bar.label and not bar.fields
    dialog = _editor(data)
    try:
        dialog.animation_table.selectRow(0)
        for row in rows:
            text = dialog.value_table.item(_value_row(dialog, row.field), 0).text()
            assert name in text and str(tag) in text
    finally:
        dialog.reject()
    with pytest.raises(ActionChartError):
        frame_tag_type(chart.animations[0], data[:at + 11], 0)
    with pytest.raises(ActionChartError):
        frame_tag_type(chart.animations[0], data, -1)
    updated = apply_chart_value_edits(data, [ChartValueEdit("frame_tag.end_time", 0.6)])
    assert updated[at + 8:at + 12] == data[at + 8:at + 12]


def test_comparison_uses_chart_end_and_latest_speed_end_not_track_length():
    data = chart_bytes()
    chart = decode_action_chart(data)
    window = blend_window(chart, data, 0)
    assert window == BlendWindow(TABLES[5][0], 1.5, 1.0)
    assert window.mismatches(1.0) == ("stall", "speed")
    assert window.mismatches(1.5) == ("speed",)
    assert window.mismatches(2.0) == ("cutoff", "speed")
    assert window.mismatches(None) == ("speed",)
    assert blend_window(chart, data, 1) is None
    assert blend_window(chart, data, 0, blend="") is None
    pending = {("animation.end_time", 0, 0): 2.5333, ("speed.end_time", 0, 0): 2.5333}
    edited = blend_window(chart, data, 0, pending=pending)
    assert edited.mismatches(phase_end([0, 39, 56, 75, 76])) == ()
    assert edited.mismatches(phase_end([0, 37, 76, 89, 105])) == ("cutoff",)
    assert replace(edited, end=-1).mismatches(1.0) == ()
    assert blend_window(chart, data, 0, pending={("speed.end_time", 0, 0): -1}).mismatches(1.5) == ()
    assert phase_end([]) is None and phase_end([2, 1]) is None
    edits = (dict(owner="MotionPhaseInfo", member="_phases", index=0, element=1, value=60),)
    assert phase_end([0, 30], edits) == 2
    assert phase_end([0, 30], edits, index=1) == 1
    assert data == chart_bytes()


def test_dialog_tracks_pending_changes_and_discards_late_results(app, monkeypatch):
    done = threading.Event()
    started = threading.Event()
    threads = []

    def reader(path):
        assert path == TABLES[5][0]

        def read():
            threads.append(threading.current_thread())
            started.set()
            assert done.wait(3)
            return b"blend"
        return read

    monkeypatch.setattr(mb, "decode", lambda *a, **k: SimpleNamespace(phases=((0, 30),), clips=CLIPS))
    dialog = _editor(blend_reader=reader)
    try:
        dialog.animation_table.selectRow(0)
        _wait(started.is_set)
        assert "normal speed" in dialog.blend_timing.text()
        dialog.animation_table.selectRow(1)
        done.set()
        _wait(lambda: not dialog.blend_timing._task.busy)
        assert not dialog.blend_timing.text()
        dialog.animation_table.selectRow(0)
        _wait(lambda: "stall" in dialog.blend_timing.text())
        dialog.value_table.item(_value_row(dialog, "animation.end_time"), 2).setText("1")
        assert not dialog.blend_timing.text()
        dialog.value_table.item(_value_row(dialog, "animation.end_time"), 2).setText("0.5")
        assert "end early" in dialog.blend_timing.text()
        assert len(threads) == 2 and threading.current_thread() not in threads
        assert dialog._data == chart_bytes()
    finally:
        done.set()
        dialog._clear_pending()
        dialog.reject()
        assert dialog.blend_timing._task.wait(3000)


def test_missing_blend_leaves_speed_advice_and_editor_usable(app):
    dialog = _editor(blend_reader=lambda path: lambda: None)
    try:
        dialog.animation_table.selectRow(0)
        _wait(lambda: "Could not check" in dialog.blend_timing.text())
        assert "normal speed" in dialog.blend_timing.text()
        assert "stall" not in dialog.blend_timing.text()
        assert dialog.value_table.isEnabled()
    finally:
        dialog.reject()
        assert dialog.blend_timing._task.wait(3000)


def test_close_cancels_pending_phase_read_without_waiting(app):
    started, release = threading.Event(), threading.Event()

    def read():
        started.set()
        assert release.wait(3)
        return b"unsupported"

    dialog = _editor(blend_reader=lambda path: read)
    try:
        dialog.animation_table.selectRow(0)
        _wait(started.is_set)
        before = dialog.blend_timing.text()
        dialog.reject()
        assert not dialog.blend_timing._task.busy
    finally:
        release.set()
        assert dialog.blend_timing._task.wait(3000)
    app.processEvents()
    assert dialog.blend_timing.text() == before


def test_clip_durations_read_exact_paths_once_and_skip_missing_or_bad_bytes():
    reads = []
    data = _clip_bytes(1.0)

    def read(path):
        reads.append(path)
        return {"a": data, "bad": b"invalid"}.get(path)
    assert clip_durations(("a", "missing", "bad", "a"), read, lambda: False) == {"a": 1.0}
    assert reads == ["a", "missing", "bad"]
    assert not clip_durations(("a",), read, lambda: True)
    assert len(reads) == 3


def test_retime_references_are_exact_cancellable_and_keep_all_chart_rows(tmp_path, monkeypatch):
    space = TABLES[5][0]
    other = blend_path("other.motionblending")
    clip = "character/motion/" + CLIPS[1]
    paths = {".paac": (PATH,), ".motionblending": (space, other)}
    index = ChartArchiveIndex(tmp_path, paths, {s.lower(): s for s in (space, other, PATH)})
    monkeypatch.setattr(mb, "decode", lambda data, path: SimpleNamespace(clips=(clip, clip)))
    reads = []
    stop = threading.Event()

    def read(path):
        reads.append(path)
        if len(reads) == 1:
            stop.set()
        return chart_bytes() if path == PATH else b"space"

    with pytest.raises(RunCancelled):
        clip_blend_uses(index, clip, read, stop_event=stop)
    stop.clear()
    matches = clip_blend_uses(index, CLIPS[1].upper().replace("/", "\\"), read, stop_event=stop)
    assert matches == ((space, ((PATH, 0),)), (other, ()))
    assert not clip_blend_uses(index, "another/" + clip.rsplit("/", 1)[-1], read)
    assert reads == [space, space, other, PATH]


def test_browser_reference_job_captures_root_and_defers_archive_access(tmp_path, monkeypatch):
    from cdmw.services import action_chart_edit_service, archive_read_service
    from cdmw.ui.archive_browser.speed_tuning_actions import ArchiveSpeedTuningActionsMixin

    clip = "character/motion/" + CLIPS[0]
    space = TABLES[5][0]
    index = ChartArchiveIndex(tmp_path, {".paac": (PATH,), ".motionblending": (space,)}, {PATH: PATH, space: space})
    roots = []
    monkeypatch.setattr(action_chart_edit_service, "chart_archive_index", lambda root, **kwargs: roots.append(root) or index)
    monkeypatch.setattr(archive_read_service, "read_archive_entry_data", lambda entry: (chart_bytes(), None))
    monkeypatch.setattr(mb, "decode", lambda data, path: SimpleNamespace(clips=(clip,)))
    browser = SimpleNamespace(_action_chart_root=lambda: str(tmp_path))
    services = ArchiveSpeedTuningActionsMixin.motion_services(browser)
    job = services.clip_blend_uses(clip)
    browser._action_chart_root = lambda: pytest.fail("worker read UI state")
    assert not roots and job(lambda: True, None) == ()
    assert job(lambda: False, None) == ((space, ((PATH, 0),)),)
    assert roots == [str(tmp_path)]
