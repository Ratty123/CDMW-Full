"""The Edit tab, headless: start an edit, change it, preview it, put it in the mod."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication

from tools.paa_motion.encode import encode_paa
from tools.paa_motion.format import parse_paa
from tools.placement_studio import corpus, save_mod
from tools.placement_studio.clips import ClipEntry
from tests.test_paa_motion_edit import _clip, _skeleton
from tests.test_placement_studio_operations import FILES

TARGET = "character/motion/1_pc/1_phm/cd_phm_test_clip.paa"


def _wait(predicate, seconds: float = 5.0) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


@pytest.fixture
def window(monkeypatch, tmp_path):
    QApplication.instance() or QApplication([])
    from tools.placement_studio.window import PlacementStudioWindow

    monkeypatch.setattr(PlacementStudioWindow, "_start_armour_index", lambda self: None)
    monkeypatch.setattr(PlacementStudioWindow, "_start_archive_content_load",
                        lambda *a, **k: None)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(PlacementStudioWindow, "_mod_settings", lambda self: settings)
    skeleton = _skeleton()
    monkeypatch.setattr(PlacementStudioWindow, "_editor_skeleton", lambda self: skeleton)
    base = tmp_path / "vanilla"
    records = {path: corpus._pin(base, path, data, "0009") for path, data in FILES.items()}
    studio = PlacementStudioWindow(corpus.Baseline(base, records), background_loading=False)
    clip = parse_paa(encode_paa(_clip()))
    studio._playback.load(clip, "cd_phm_test_clip")
    studio._playback_entry = ClipEntry(TARGET, "1_phm", "idle", False, None)
    yield studio
    studio.close()
    studio.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _rendered(window):
    return window._clip_edit_rendered


def test_the_tab_sits_after_animations(window) -> None:
    tabs = [window._lower.tabText(i) for i in range(window._lower.count())]
    assert tabs[:2] == ["Carry && Fit", "Moves && Animation"]
    assert not window._clip_edit_add_button.isEnabled()


def test_editing_the_playing_animation_previews_every_change(window) -> None:
    window._start_clip_edit()
    assert window._clip_edit_target == TARGET
    assert "cd_phm_test_clip" in window._clip_edit_title.text()
    window._edit_speed.setValue(2.0)
    _wait(lambda: _rendered(window) is not None and abs(_rendered(window).duration - 0.5) < 1e-6)
    assert abs(window._playback.clip.duration - 0.5) < 1e-6
    window._undo_clip_edit()
    _wait(lambda: abs(_rendered(window).duration - 1.0) < 1e-6)


def test_turning_a_bone_keys_it_at_the_playhead(window) -> None:
    window._start_clip_edit()
    index = window._pose_bone_box.findText("Bip01 R Hand")
    window._pose_bone_box.setCurrentIndex(index)
    window._playback.seek(12)
    window._pose_turn[2].setValue(25.0)
    track = window._clip_edit.pose_track(0x1007)
    assert [key.frame for key in track.keys] == [12]
    assert window._pose_keys.count() == 1
    window._remove_pose_key()
    assert window._clip_edit.pose_track(0x1007) is None


def test_adding_to_the_mod_twice_keeps_one_version_and_saves_the_file(window, tmp_path) -> None:
    window._start_clip_edit()
    window._edit_mirror.setChecked(True)
    window._add_clip_edit_to_mod()
    _wait(lambda: len(window._edits.operations()) == 1)
    first = window._edits.operations()[0].operation_id
    window._edit_speed.setValue(1.5)
    window._add_clip_edit_to_mod()
    _wait(lambda: [op.operation_id for op in window._edits.operations()] not in ([], [first]))
    titles = [c.title for c in window._mod_changes()]
    assert titles == ["Edited animation: cd_phm_test_clip"]

    out = tmp_path / "mods"
    out.mkdir()
    include = [c.key for c in window._mod_changes()]
    outcome = save_mod.save_mod(window._edits, save_mod.SaveRequest(
        name="Mirrored clip", folder=Path(out), include=tuple(include)))
    assert outcome.saved, outcome.problems
    written = parse_paa((out / "Mirrored clip - DMM" / TARGET).read_bytes())
    assert abs(written.duration - 1.0 / 1.5) < 2e-3


def test_retimed_clip_note_lists_related_files_without_changing_them(window, tmp_path):
    from tools.placement_studio.motion_services import MotionServices

    reads = []
    def lookup(target):
        reads.append(target)
        return lambda cancelled, progress: (("a.motionblending", (("first.paac", 3), ("second.paac", 7))),
                                             ("b.motionblending", ()))

    window._motion_services = MotionServices(clip_blend_uses=lookup)
    window._start_clip_edit()
    window._edit_mirror.setChecked(True)
    window._add_clip_edit_to_mod()
    _wait(lambda: len(window._edits.operations()) == 1)
    assert not reads
    window._edit_speed.setValue(2.0)
    window._add_clip_edit_to_mod()
    note = window._clip_blend_note
    _wait(lambda: bool(note.text()))
    assert "a.motionblending" in note.text() and "first.paac #3" in note.text()
    assert "b.motionblending" in note.toolTip() and "second.paac  #7" in note.toolTip()
    assert reads == [TARGET] and set(window._edits.modified_paths()) == {TARGET}
    out = tmp_path / "retimed.paa"
    window._write_clip_edit(str(out))
    _wait(lambda: bool(note.text()))
    assert reads == [TARGET, TARGET] and out.is_file()
    window._set_clip_edit_target("other.paa")
    assert not note.text() and not note.toolTip()


def test_a_loaded_file_needs_a_target_before_it_can_be_added(window) -> None:
    window._playback_entry = ClipEntry("C:/clips/loose.paa", "", "", False, None)
    window._start_clip_edit()
    assert window._clip_edit_target == ""
    assert not window._clip_edit_add_button.isEnabled()


def test_toggling_a_layer_off_again_leaves_no_edit(window) -> None:
    window._start_clip_edit()
    window._edit_mirror.setChecked(True)
    window._edit_mirror.setChecked(False)
    window._edit_distance.setValue(50.0)
    window._edit_distance.setValue(100.0)
    assert window._clip_edit.is_identity


def test_a_new_animation_added_over_a_game_clip_is_saved(window, tmp_path) -> None:
    window._playback.seek(15)
    window._start_from_pose()
    window._clip_edit_target = TARGET
    _wait(lambda: _rendered(window) is not None)
    window._add_clip_edit_to_mod()
    out = tmp_path / "mods"
    out.mkdir()
    include = [c.key for c in window._mod_changes()]
    outcome = save_mod.save_mod(window._edits, save_mod.SaveRequest(
        name="Held pose", folder=Path(out), include=tuple(include)))
    assert outcome.saved, outcome.problems
    assert (out / "Held pose - DMM" / TARGET).is_file()


def test_add_waits_for_the_preview_instead_of_rendering_on_the_window(window) -> None:
    window._start_clip_edit()
    window._edit_speed.setValue(2.0)
    window._add_clip_edit_to_mod()  # the preview for 2x may still be baking
    _wait(lambda: any(c.title.startswith("Edited animation") for c in window._mod_changes()))
    written = window._edits.preview()[TARGET]
    assert abs(parse_paa(written).duration - 0.5) < 1e-6


def test_a_new_animation_starts_from_the_pose_on_screen(window) -> None:
    window._playback.seek(15)
    window._new_length.setValue(3.0)
    window._start_from_pose()
    _wait(lambda: _rendered(window) is not None)
    assert abs(window._clip_edit.base.duration - 3.0) < 1e-6
    assert window._clip_edit_target == ""


def test_moving_a_hand_keys_a_reach_at_the_playhead(window) -> None:
    window._start_clip_edit()
    labels = [window._reach_end_box.itemText(i) for i in range(window._reach_end_box.count())]
    assert labels == ["Left hand", "Right hand"]
    window._playback.seek(9)
    window._reach_move[1].setValue(12.0)  # up
    track = window._clip_edit.reach_track(window._selected_reach_end())
    assert [key.frame for key in track.keys] == [9]
    assert abs(track.keys[0].offset[1] - 0.12) < 1e-9
    assert window._reach_keys.count() == 1
    _wait(lambda: _rendered(window) is not None and _rendered(window) is window._playback.clip)


def test_plant_and_let_go_make_pinned_and_released_keys(window) -> None:
    window._start_clip_edit()
    window._playback.seek(5)
    window._plant_reach()
    window._playback.seek(20)
    window._release_reach()
    keys = window._clip_edit.reach_track(window._selected_reach_end()).keys
    assert [(k.frame, k.pinned, k.weight) for k in keys] == [(5, True, 1.0), (20, False, 1.0)]
    lanes = {lane.key: lane for lane in window._key_timeline.lanes()}
    assert lanes["reach"].frames == (5, 20)
    assert lanes["reach"].filled == (5,)


def test_dragging_a_key_on_the_timeline_retimes_it(window) -> None:
    window._start_clip_edit()
    window._playback.seek(6)
    window._pose_turn[0].setValue(30.0)
    window._move_key_on_timeline("pose", 6, 18)
    track = window._clip_edit.pose_track(window._selected_bone_hash())
    assert [key.frame for key in track.keys] == [18]
    assert int(round(window._playback.frame)) == 18
    window._remove_key_on_timeline("pose", 18)
    assert window._clip_edit.pose_track(window._selected_bone_hash()) is None


def test_joining_an_animation_lengthens_the_edit_and_shows_the_fade(window) -> None:
    window._start_clip_edit()
    window._join_read((ClipEntry("character/x.paa", "", "", False, None), 0.2,
                       parse_paa(encode_paa(_clip())), window._clip_edit.base), "")
    assert abs(window._clip_edit.duration - (1.0 + 1.0 - 0.2)) < 1e-9
    assert window._join_list.count() == 1
    _wait(lambda: _rendered(window) is not None and abs(_rendered(window).duration - 1.8) < 0.04)


def test_clicking_a_joint_picks_that_bone_while_the_tab_is_open(window) -> None:
    window.show_animate_page()
    window._start_clip_edit()
    assert window._viewport._bone_picking
    window._on_bone_clicked("Bip01 L Hand")
    assert window._pose_bone_box.currentText() == "Bip01 L Hand"
    assert window._reach_end_box.currentText() == "Left hand"
    window._lower.setCurrentIndex(0)
    assert not window._viewport._bone_picking


def test_the_view_picks_the_joint_under_a_click_only_while_picking() -> None:
    QApplication.instance() or QApplication([])
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from tools.placement_studio.model import Vec3
    from tools.placement_studio.skeleton import BoneHierarchy, BoneNode
    from tools.placement_studio.viewport import SkeletonViewport

    def at(x, y, z):
        return (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, x, y, z, 1.0)

    hierarchy = BoneHierarchy([
        BoneNode(0, "Bip01 Pelvis", -1, at(0.0, 1.0, 0.0), Vec3(0.0, 1.0, 0.0)),
        BoneNode(1, "Bip01 L Hand", 0, at(0.4, 1.3, 0.0), Vec3(0.4, 1.3, 0.0)),
    ], "test")
    view = SkeletonViewport()
    view.resize(800, 600)
    view.set_scene(hierarchy, [], {})
    _bones, sx, sy, _front = view._bone_points()
    hand = QPointF(float(sx[1]) + 3, float(sy[1]) - 2)
    assert view._bone_at(hand) == "Bip01 L Hand"
    assert view._bone_at(QPointF(float(sx[1]) + 40, float(sy[1]))) == ""

    clicked = []
    view.bone_clicked.connect(clicked.append)

    def click() -> None:
        press = QMouseEvent(QEvent.MouseButtonPress, hand, hand, Qt.LeftButton, Qt.LeftButton,
                            Qt.NoModifier)
        view.mousePressEvent(press)
        release = QMouseEvent(QEvent.MouseButtonRelease, hand, hand, Qt.LeftButton, Qt.NoButton,
                              Qt.NoModifier)
        view.mouseReleaseEvent(release)

    click()
    assert clicked == []
    view.set_bone_picking(True)
    click()
    assert clicked == ["Bip01 L Hand"]
    view.grab()  # paints the highlight without raising


def test_plant_after_let_go_still_reaches_fully(window) -> None:
    window._start_clip_edit()
    for frame, action in ((5, window._plant_reach), (15, window._release_reach),
                          (25, window._plant_reach)):
        window._playback.seek(frame)
        window._apply_playback_frame()
        action()
    keys = window._clip_edit.reach_track(window._selected_reach_end()).keys
    assert [(k.frame, k.pinned, k.weight) for k in keys] == [
        (5, True, 1.0), (15, False, 1.0), (25, True, 1.0)]
    texts = [window._reach_keys.item(i).text() for i in range(window._reach_keys.count())]
    assert texts[1].endswith("let go")


def test_changing_the_speed_keeps_keys_on_their_moment(window) -> None:
    window._start_clip_edit()
    window._playback.seek(24)
    window._pose_turn[0].setValue(20.0)
    window._edit_speed.setValue(2.0)
    track = window._clip_edit.pose_track(window._selected_bone_hash())
    assert [key.frame for key in track.keys] == [12]
    window._undo_clip_edit()
    track = window._clip_edit.pose_track(window._selected_bone_hash())
    assert [key.frame for key in track.keys] == [24]


def test_a_file_read_for_an_earlier_edit_is_dropped(window) -> None:
    window._start_clip_edit()
    stale = window._clip_edit.base
    window._playback.seek(10)
    window._start_from_pose()
    window._join_read((ClipEntry("character/x.paa", "", "", False, None), 0.2,
                       parse_paa(encode_paa(_clip())), stale), "")
    assert window._clip_edit.joins == ()


def test_a_new_character_closes_the_edit(window) -> None:
    window._start_clip_edit()
    window._edit_mirror.setChecked(True)
    window._clip_edit_model = "some_other_rig"
    window._editor_follow_character()
    assert window._clip_edit is None
    assert window._pose_bone_box.count() == 0
    assert window._key_timeline.lanes() == ()
    assert not window._clip_edit_add_button.isEnabled()
    window._start_clip_edit()  # and the next edit still renders
    window._edit_speed.setValue(2.0)
    _wait(lambda: _rendered(window) is not None and abs(_rendered(window).duration - 0.5) < 1e-6)


# ── alpha.32 release review ─────────────────────────────────────────


def test_a_new_character_forgets_which_animation_the_edit_replaced(window) -> None:
    window._start_clip_edit()
    assert window._clip_edit_target == TARGET
    window._clip_edit_model = "some_other_rig"  # the edit was made on another character
    window._editor_follow_character()
    assert window._clip_edit_target == "" and window._clip_edit_entry is None
    window._playback.seek(5)
    window._start_from_pose()  # must not inherit the other character's target
    assert window._clip_edit_target == ""
    assert not window._clip_edit_add_button.isEnabled()


def test_an_edit_from_another_character_is_never_added(window) -> None:
    window._start_clip_edit()
    window._edit_mirror.setChecked(True)
    _wait(lambda: _rendered(window) is not None and _rendered(window) is window._playback.clip)
    window._clip_edit_model = "some_other_rig"
    window._put_clip_edit_in_mod()
    assert window._edits.operations() == []
    assert "another character" in window._clip_edit_status.text()


def test_a_failed_re_add_keeps_the_earlier_version(window, monkeypatch) -> None:
    from tools.placement_studio import editing, window_animation_editor

    window._start_clip_edit()
    window._edit_mirror.setChecked(True)
    window._add_clip_edit_to_mod()
    _wait(lambda: len(window._edits.operations()) == 1)
    first = window._edits.operations()[0].operation_id
    window._edit_speed.setValue(1.5)
    _wait(lambda: _rendered(window) is not None and abs(_rendered(window).duration - 1 / 1.5) < 2e-3)

    def refuse(*_args, **_kwargs):
        raise editing.EditError("refused")

    monkeypatch.setattr(editing.OperationHandle, "replace_clip", refuse)
    warnings = []
    monkeypatch.setattr(window_animation_editor.QMessageBox, "warning",
                        lambda *args, **kwargs: warnings.append(args))
    window._put_clip_edit_in_mod()
    assert warnings
    assert [op.operation_id for op in window._edits.operations()] == [first]
    assert [c.title for c in window._mod_changes()] == ["Edited animation: cd_phm_test_clip"]


def test_the_replace_prompt_appears_in_any_language(window, tmp_path, monkeypatch) -> None:
    from tools.placement_studio import window_save
    from tools.placement_studio.save_mod import SaveOutcome

    existing = tmp_path / "Hip sword - DMM"
    existing.mkdir()
    outcomes = [SaveOutcome(problems=("Ein Mod-Ordner mit diesem Namen existiert bereits",),
                            destination=existing, already_exists=True),
                SaveOutcome()]
    monkeypatch.setattr(window, "_included_keys", lambda: ["x"])
    monkeypatch.setattr(window, "_mod_changes", lambda: [])
    monkeypatch.setattr(window, "_save_folder", lambda _into_dmm: tmp_path)
    requests = []
    monkeypatch.setattr(window, "_run_save", lambda request: (requests.append(request), outcomes.pop(0))[1])
    asked = []
    monkeypatch.setattr(window_save.QMessageBox, "question",
                        lambda *args, **kwargs: (asked.append(args), window_save.QMessageBox.Yes)[1])
    monkeypatch.setattr(window_save.QMessageBox, "exec", lambda self: 0)  # the "Not saved" box
    window._mod_name_edit.setText("Hip sword")
    window._on_save_mod()
    assert asked
    assert [r.replace_existing for r in requests] == [False, True]


def test_clip_editor_embedded_clip_picker_filters_and_loads_clip(window, monkeypatch) -> None:
    from tools.placement_studio.clips import ClipEntry, ClipIndex

    window._ensure_tab("edit")
    fake_clip = window._playback.clip if window._playback.loaded else None
    entry = ClipEntry(
        path="character/motion/1_pc/1_phm/cd_phm_test_picker.paa",
        rig="1_pc/1_phm",
        category="idle",
        is_lod=False,
        source=None,
    )
    index = ClipIndex((entry,))
    window._on_clip_index_ready(index)
    assert window._clip_edit_picker_combo.count() == 1
    window._clip_edit_picker_search.setText("nonexistent")
    assert window._clip_edit_picker_combo.count() == 0
    assert not window._clip_edit_picker_load_button.isEnabled()
    window._clip_edit_picker_search.setText("picker")
    assert window._clip_edit_picker_combo.count() == 1
    assert window._clip_edit_picker_load_button.isEnabled()
    loaded = []
    monkeypatch.setattr(window, "_play_clip_entry", lambda item, autoplay=False: loaded.append((item, autoplay)))
    window._clip_edit_picker_load_button.click()
    assert loaded == [(entry, False)]
    assert window._clip_edit_autoload_entry is entry
    window._clip_edit_autoload_entry = None
    assert fake_clip is None or loaded


def test_clip_editor_motion_paths_yaw_and_handle_drag(window) -> None:
    window.show_animate_page()
    window._start_clip_edit()
    assert window._clip_edit is not None
    assert window._edit_show_paths.isChecked()
    assert not window._edit_show_ghosts.isChecked()

    window._edit_yaw.setValue(45.0)
    assert window._clip_edit.root_yaw == pytest.approx(45.0)
    window._edit_show_ghosts.setChecked(True)
    assert window._viewport._show_pose_ghosts is True

    window._on_root_handle_dragged(2.0, 2.0)
    assert abs(window._clip_edit.root_yaw) > 0.0

    before_move = [spin.value() for spin in window._reach_move]
    if window._reach_end_box.count() > 0:
        window._on_reach_handle_dragged(0.1, 0.2, 0.0)
        after_move = [spin.value() for spin in window._reach_move]
        assert after_move != before_move
        assert window._clip_edit.reach_track(window._selected_reach_end()) is not None


def test_combo_chain_strip_displays_and_reorders_joined_clips(window, monkeypatch) -> None:
    window._start_clip_edit()
    window._join_read((ClipEntry("character/first_slash.paa", "", "", False, None), 0.15,
                       parse_paa(encode_paa(_clip())), window._clip_edit.base), "")
    window._join_read((ClipEntry("character/second_slash.paa", "", "", False, None), 0.30,
                       parse_paa(encode_paa(_clip())), window._clip_edit.base), "")
    strip_text = window._join_chain_strip.text()
    assert "first_slash" in strip_text and "second_slash" in strip_text and "fade" in strip_text
    assert [j.label for j in window._clip_edit.joins] == ["first_slash", "second_slash"]

    window._join_list.setCurrentRow(1)
    assert window._join_move_up.isEnabled()
    window._join_move_up.click()
    assert [j.label for j in window._clip_edit.joins] == ["second_slash", "first_slash"]
    assert window._join_list.currentRow() == 0
    assert window._join_move_down.isEnabled()

    # Fallback: joining picks Clip Editor's embedded picker entry when Animations tab has no selection
    fallback_entry = ClipEntry("character/fallback_finisher.paa", "1_pc/1_phm", "slash", False, None)
    window._clip_edit_picker_combo.clear()
    window._clip_edit_picker_combo.addItem("fallback_finisher.paa", fallback_entry)
    listing = window._built_attr("_clip_list")
    if listing is not None:
        listing.setCurrentItem(None)
    picked = []
    fake_task = type("FakeTask", (), {"submit": lambda _s, fn: picked.append(fn), "shutdown": lambda _s: None})()
    monkeypatch.setattr(window, "_join_task", fake_task, raising=False)
    # Call _add_join with patched clips.read_clip to ensure it resolves picker fallback instead of aborting
    monkeypatch.setattr("tools.placement_studio.clips.read_clip", lambda entry: b"dummy")
    window._add_join()
    assert len(picked) == 1


def test_clip_editor_one_click_blender_bridge_edit_and_apply(window, monkeypatch, tmp_path) -> None:
    from cdmw.services.blender_bridge.animation_controller import AnimationBlenderBridgeController
    from tests.blender_bridge_helpers import FakeBlender
    from tools.paa_motion.gltf import write_glb

    window._ensure_tab("edit")
    blender_exe = tmp_path / "blender.exe"
    blender_exe.write_bytes(b"")
    monkeypatch.setattr("cdmw.ui.new_item.blender_setting.blender_for_fbx", lambda: str(blender_exe))

    launches = []
    ctrl = AnimationBlenderBridgeController(
        tmp_path / "bridge_ws",
        alive=lambda _pid: True,
        launch=lambda cmd: launches.append(list(cmd)) or 6161,
    )
    window._bridge_anim_controller = ctrl

    assert not window._bridge_apply_blender_button.isEnabled()
    window._bridge_edit_blender_button.click()
    assert len(launches) == 1
    assert window._bridge_poll_timer.isActive()

    link = ctrl.link
    assert link is not None
    peer = FakeBlender(link.root, link.link_id, pid=6161)
    peer.receive()
    peer.hello()
    edited = tmp_path / "returned.glb"
    write_glb(edited, window._editor_skeleton(), window._playback.clip, name="bridge_return")
    peer.send_glb(edited.read_bytes(), route="animation", asset_id="animation", generation=peer.generation)

    window._poll_animation_bridge()
    assert window._bridge_apply_blender_button.isEnabled()
    # Another clip plays by now. The one from Blender still builds on the clip that was sent.
    sent, targets = window._playback.clip, []
    window._playback.clip = replace(sent, tracks=sent.tracks[:1])
    monkeypatch.setattr(ctrl, "apply_returned_animation",
                        lambda skeleton, template, _run=ctrl.apply_returned_animation:
                        targets.append(template) or _run(skeleton, template))
    window._bridge_apply_blender_button.click()
    assert targets == [sent]
    assert window._clip_edit is not None
    assert window._clip_edit_label == "bridge_return"
    assert not window._bridge_apply_blender_button.isEnabled()


def test_blank_clip_pose_copy_paste_mirror_and_multi_bone_lanes(window) -> None:
    window.show_animate_page()
    window._new_length.setValue(1.5)
    window._start_blank_clip()
    assert window._clip_edit is not None
    assert window._clip_edit.duration == pytest.approx(1.5, abs=0.04)

    r_idx = window._pose_bone_box.findText("Bip01 R Hand")
    l_idx = window._pose_bone_box.findText("Bip01 L Hand")
    window._pose_bone_box.setCurrentIndex(r_idx)
    window._playback.seek(5)
    window._pose_turn[0].setValue(25.0)

    window._pose_bone_box.setCurrentIndex(l_idx)
    window._playback.seek(12)
    window._pose_turn[1].setValue(-20.0)

    lanes = {lane.key: lane for lane in window._key_timeline.lanes()}
    assert "pose" in lanes
    assert any(k.startswith("pose:") for k in lanes)

    window._playback.seek(5)
    window._copy_pose_at_frame()
    assert window._pose_paste_button.isEnabled()
    window._playback.seek(18)
    window._paste_pose_at_frame()
    r_hash = window._pose_bone_box.itemData(r_idx)
    assert any(k.frame == 18 for k in window._clip_edit.pose_track(r_hash).keys)

    from PySide6.QtWidgets import QAbstractButton

    window._mirror_pose_at_frame()
    l_hash = window._pose_bone_box.itemData(l_idx)
    assert any(k.frame == 18 for k in window._clip_edit.pose_track(l_hash).keys)
    section_titles = [
        btn.text() for btn in window._clip_edit_body.findChildren(QAbstractButton)
    ]
    assert any("Tune Motion" in t for t in section_titles)


def test_3d_bone_gizmo_drag_rotates_and_moves_bone(window) -> None:
    window.show_animate_page()
    window._start_clip_edit()
    window._pose_gizmo_switch.buttons["rotate"].click()
    assert window._viewport._bone_gizmo_mode == "rotate"

    window._viewport.bone_rotated.emit("Bip01 R Hand", 0.0, 1.0, 0.0, 15.0)
    r_hash = window._selected_bone_hash()
    track = window._clip_edit.pose_track(r_hash)
    assert track is not None and len(track.keys) == 1

    window._pose_gizmo_switch.buttons["move"].click()
    assert window._viewport._bone_gizmo_mode == "move"
    window._viewport.bone_moved.emit("Bip01 R Hand", 0.1, 0.0, 0.0)
    track = window._clip_edit.pose_track(r_hash)
    assert any(abs(v) > 1e-4 for v in track.keys[0].translation)


def test_this_move_only_scope_writes_custom_paa_and_resource_edit(window, monkeypatch) -> None:
    from tools.placement_studio.combat_tracks import CombatTracks

    window.show_animate_page()
    window._start_clip_edit()
    window._pose_turn[0].setValue(20.0)
    _wait(lambda: _rendered(window) is not None)

    window._combat_path = "actionchart/bin__/upperaction/1_pc/1_phm/sword.paac"
    window._combat_chart = object()
    window._combat_timeline.set_tracks(CombatTracks(
        animation=2,
        clip="1_pc/1_phm/clip.paa",
        length=1.0,
        bars=(),
    ))
    queued = []
    monkeypatch.setattr(window, "_queue_combat_edits", lambda edits: queued.extend(edits) or True)

    idx = window._clip_edit_scope_combo.findData("move_only")
    window._clip_edit_scope_combo.setCurrentIndex(idx)
    window._clip_edit_add_button.click()

    custom_paths = [p for p in window._edits.modified_paths() if "_custom_sword_m2.paa" in p]
    assert len(custom_paths) == 1
    assert queued and queued[0]["type"] == "resource" and queued[0]["animation"] == 2
    assert "_custom_sword_m2.paa" in queued[0]["clip"]

    # Verify active move header stays intact when refreshing clip controls
    window._update_active_move_header("Sword Upper · clip.paa", "anim 2 · 1.00s")
    window._pose_turn[0].setValue(35.0)
    _wait(lambda: window._clip_edit_rendered_for is window._clip_edit)
    assert window._moves_active_label.text() == "Sword Upper · clip.paa"
    assert window._moves_active_badge.text() == "Unsaved clip edits"

    # If chart repointing fails (returns False), no new custom .paa operation is recorded
    monkeypatch.setattr(window, "_queue_combat_edits", lambda _edits: False)
    before_ops = list(window._edits.operations())
    window._clip_edit_add_button.click()
    assert list(window._edits.operations()) == before_ops
    assert "not added" in window._clip_edit_status.text()


def test_wave3_animation_editor_blender_defer_mocap_options_and_kept_target(window, monkeypatch) -> None:
    from types import SimpleNamespace
    from tools.paa_motion.mocap_cleanup import MocapCleanupOptions

    # 1. Cold-start apply_blender_hub_animation defers until session finishes loading
    orig_session = window._session
    window._session = None
    window._model_loading = True
    try:
        res = window.apply_blender_hub_animation("dummy.glb", clip_name="custom_label")
        assert res == ""
        assert window._pending_blender_hub_animation is not None
        assert window._pending_blender_hub_animation["glb_path"] == "dummy.glb"
    finally:
        window._session = orig_session
        window._model_loading = False
        window._pending_blender_hub_animation = None

    # 2. Bridge teardown runs cleanly on character switch even when _clip_edit is None
    torn = []
    window._clip_edit = None
    window._bridge_anim_model = "other_rig"
    window._bridge_anim_controller = SimpleNamespace(
        close=lambda: torn.append(True),
        has_pending_return=lambda: False,
    )
    window._editor_follow_character()
    assert torn == [True]
    assert window._bridge_anim_controller is None

    # 3. _kept_target respects fallback_to_playing flag
    assert window._kept_target() == (None, "")
    assert window._kept_target(fallback_to_playing=True) == (window._playback_entry, TARGET)
    window._playback_entry = None
    assert window._kept_target(fallback_to_playing=True) == (None, "")

    # 4. _reapply_mocap_cleanup preserves mirror and speed
    monkeypatch.setattr(window, "_editor_skeleton", lambda: _skeleton())
    window._start_clip_edit()
    window._mocap_raw_clip = _clip()
    window._mocap_cleanup_opts = MocapCleanupOptions(mirror=True, speed=1.5)
    captured = []

    def fake_cleanup(raw_clip, skel, opts, base_clip=None):
        captured.append(opts)
        return raw_clip

    monkeypatch.setattr("tools.paa_motion.mocap_cleanup.apply_mocap_cleanup", fake_cleanup)
    window._reapply_mocap_cleanup()
    assert captured and captured[0].mirror is True
    assert abs(captured[0].speed - 1.5) < 1e-6


def _facial(name: str, folder: str = "99_autofacial/korean", rig: str = "1_phm") -> ClipEntry:
    return ClipEntry(f"character/motion/1_pc/{rig}/{folder}/{name}.paa", f"1_pc/{rig}", "other", False, None)


def test_the_facial_list_finds_expressions_behind_thousands_of_other_clips(window) -> None:
    from tools.placement_studio.clips import ClipIndex

    window._ensure_tab("edit")
    body = [ClipEntry(f"character/motion/1_pc/1_phm/cd_phm_eclipse_{i:03}.paa", "1_pc/1_phm", "idle", False, None)
            for i in range(400)]
    lines = [_facial(f"line_{i:03}") for i in range(100)]
    window._on_clip_index_ready(ClipIndex((*body, *lines, _facial("f_cd_phm_emo_anger", "99_facial/99_emotion"))))
    combo = window._facial_clip_combo
    assert combo.itemData(0).name == "f_cd_phm_emo_anger"
    assert combo.count() == 60 and all(combo.itemData(i).facial for i in range(60))
    window._facial_clip_search.setText("line_099")
    assert [combo.itemData(i).name for i in range(combo.count())] == ["line_099"]


def test_starting_over_on_an_imported_clip_keeps_its_own_target(window) -> None:
    other = ClipEntry("character/motion/1_pc/1_phm/cd_phm_other.paa", "1_phm", "idle", False, None)
    window._begin_clip_edit(_clip(), "from_blender", other, other.path, from_game=False)
    _wait(lambda: window._playback.clip is window._clip_edit_rendered)
    window._confirm_replace_edit = lambda: True
    window._start_clip_edit()
    assert window._clip_edit_target == other.path and window._clip_edit_entry is other
    assert window._clip_edit_label == "from_blender"
    # Compared with itself, the import would look like no change and never reach the mod.
    assert not window._clip_edit_from_game


def test_a_label_from_blender_becomes_a_file_name(window, monkeypatch) -> None:
    from tools.placement_studio import window_animation_editor as editor

    asked = []
    monkeypatch.setattr(editor.QFileDialog, "getSaveFileName",
                        lambda _parent, _title, name, _filter: asked.append(name) or ("", ""))
    window._begin_clip_edit(_clip(), 'Armature|walk: "fast"/2', None, "")
    _wait(lambda: window._clip_edit_rendered_for is window._clip_edit)
    window._export_clip_edit()
    window._run_export_for_blender()
    window._export_motion_pack()
    assert asked == ["Armature_walk_ _fast_2.paa", "Armature_walk___fast_2.glb", "Armature_walk_ _fast_2.fapspack"]


def test_an_animation_sent_from_blender_goes_back_over_the_one_it_came_from(window, monkeypatch, tmp_path) -> None:
    from tools.paa_motion.gltf import write_glb

    monkeypatch.setattr(window, "_confirm_replace_edit", lambda: True)
    source = "character/motion/1_pc/1_phm/cd_phm_opened_in_blender.paa"
    window._start_clip_edit()
    assert window._clip_edit_target == TARGET
    path = tmp_path / "back.glb"
    write_glb(path, _skeleton(), _clip(), name="back", armature=True)
    assert window.apply_blender_hub_animation(str(path), source_path=source) == ""
    assert window._clip_edit_target == source
    assert window.apply_blender_hub_animation(str(path), source_path=str(tmp_path / "loose.paa")) == ""
    assert "loose" not in window._clip_edit_target


def test_an_animation_of_another_character_is_read_on_its_own_skeleton(window, monkeypatch, tmp_path) -> None:
    from tools.paa_motion.gltf import write_glb

    monkeypatch.setattr(window, "_confirm_replace_edit", lambda: True)
    other = _skeleton()
    for bone in other.bones:
        bone.position = tuple(value * 1.5 for value in bone.position)
    monkeypatch.setattr(window, "_archive_bytes", lambda path: b"pab" if path.endswith("other.pab") else b"",
                        raising=False)
    monkeypatch.setattr("cdmw.modding.skeleton_parser.parse_pab", lambda data, path="": other)
    path = tmp_path / "other.glb"
    write_glb(path, other, _clip(), name="other", armature=True)
    window._start_clip_edit()
    window.apply_blender_hub_animation(
        str(path), source_path="character/motion/2_mon/cd_other.paa", skeleton_path="character/other.pab")
    before = {t.name_hash: t for t in _clip().tracks}
    for track in window._clip_edit.base.tracks:
        for (_f, got), (_g, want) in zip(track.translation[:1], before[track.name_hash].translation[:1]):
            assert got == pytest.approx(want, abs=1e-3)
    assert "another character" in window._clip_edit_status.text()


def test_a_clip_picked_for_editing_starts_one_edit_only(window, monkeypatch) -> None:
    picked = ClipEntry("character/motion/1_pc/1_phm/cd_phm_picked.paa", "1_phm", "idle", False, None)
    window._clip_edit_autoload_entry = picked
    monkeypatch.setattr("tools.placement_studio.window_clips.coverage", lambda *_a: 1.0)
    clip = window._playback.clip
    window._clip_prepared((window._session, ClipEntry(TARGET, "1_phm", "idle", False, None), clip, False), "")
    assert window._clip_edit is None
    window._clip_prepared((window._session, picked, clip, False), "")
    assert window._clip_edit is None
