"""Tabs the user has not opened are built on first open, and nothing else notices.

Headless construction over the synthetic placement files. The window keeps a list of which
tab creates which attribute (`window._LAZY_TAB_NAMES`), so a read of an unbuilt tab's widget
builds that tab instead of failing; these tests keep the list honest and check that the
startup path builds nothing it does not show.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from tools.placement_studio import corpus
from tests.test_placement_studio_operations import FILES

_LAZY = ("animations", "edit", "armour", "replace", "timing", "mod", "advanced")


@pytest.fixture
def window(monkeypatch, tmp_path):
    QApplication.instance() or QApplication([])
    from tools.placement_studio.window import PlacementStudioWindow

    monkeypatch.setattr(PlacementStudioWindow, "_start_armour_index", lambda self: None)
    monkeypatch.setattr(PlacementStudioWindow, "_start_archive_content_load",
                        lambda *a, **k: None)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(PlacementStudioWindow, "_mod_settings", lambda self: settings)
    base = tmp_path / "vanilla"
    records = {path: corpus._pin(base, path, data, "0009") for path, data in FILES.items()}
    studio = PlacementStudioWindow(corpus.Baseline(base, records), background_loading=False)
    yield studio
    studio.close()
    studio.deleteLater()


def test_only_the_carry_tab_is_built_at_startup(window) -> None:
    QApplication.processEvents()
    assert window._lazy_built == set()
    assert window._lower.currentIndex() == 0
    assert window._lower.tabText(2) == "Your mod"


def test_the_attribute_list_matches_what_each_builder_creates(window) -> None:
    from tools.placement_studio.window import _LAZY_TAB_NAMES

    for key in _LAZY:
        before = set(window.__dict__)
        window._ensure_tab(key)
        made = set(window.__dict__) - before
        declared = set(_LAZY_TAB_NAMES[key].split())
        assert declared <= made, (key, sorted(declared - made))
        # Everything else a builder creates must be state other code may not read early,
        # which is none: list it, or create it in the tab's `_init_*_state`.
        assert made <= declared, (key, sorted(made - declared))


def test_opening_a_tab_builds_it_in_place(window) -> None:
    labels = [window._lower.tabText(i) for i in range(window._lower.count())]
    placeholder = window._lower.widget(3)
    window._lower.setCurrentIndex(3)
    assert "advanced" in window._lazy_built
    assert window._lower.currentIndex() == 3
    assert window._lower.widget(3) is not placeholder
    assert window._lower.indexOf(window._advanced_tabs.parentWidget()) == 3
    assert [window._lower.tabText(i) for i in range(window._lower.count())] == labels
    assert window._lower.tabToolTip(3).startswith("Rig and charts: attach points")


def test_reading_an_unbuilt_widget_builds_its_tab(window) -> None:
    assert "mod" not in window._lazy_built
    page = window._mod_page
    assert "mod" in window._lazy_built
    assert window._lower.indexOf(page) == 2
    # The open tab stays open.
    assert window._lower.currentIndex() == 0
    with pytest.raises(AttributeError):
        window._no_such_attribute


def test_the_mod_count_reaches_a_closed_tab(window, monkeypatch) -> None:
    from tools.placement_studio.save_mod import ModChange

    change = ModChange(key="op", title="Moved the sword", detail=(), saveable=True)
    monkeypatch.setattr(type(window), "_mod_changes", lambda self: [change, change])
    window._refresh_mod_list()
    assert "mod" not in window._lazy_built
    assert window._lower.tabText(2) == "Your mod (2)"
    assert window._mod_summary_button.text() == "Your mod: 2 changes"
    window._lower.setCurrentIndex(2)
    assert window._lower.tabText(2) == "Your mod (2)"
    assert window._mod_list.topLevelItemCount() == 2


def test_wave3_constraints_rig_behaviour_gizmo_viewport_and_key_timeline(window, monkeypatch) -> None:
    from types import SimpleNamespace
    from PySide6.QtCore import QPointF
    from tools.placement_studio.key_timeline import KeyTimeline, Lane
    from tools.placement_studio.model import Vec3

    # 1. Changing lower tab away from Carry resets edit mode in _mode_box
    if window._mode_box.count() > 1:
        window._mode_box.setCurrentIndex(1)
        window._lower.setCurrentIndex(1)
        assert str(window._mode_box.currentData() or "off") == "off"

    # 2. Rig constraints preserve Driven bones edits on identical (game_path, bytes) and _reselect refreshes
    window._ensure_tab("advanced")
    raw = b"<Constraints></Constraints>"
    window._rig_constraints = SimpleNamespace(game_path="rig/kliff.papr")
    window._rig_constraints_bytes = raw
    monkeypatch.setattr("tools.placement_studio.window_constraints.constraint_path_for_model", lambda *_a: "rig/kliff.papr")
    reloaded = []
    monkeypatch.setattr(window, "load_constraint_rig", lambda *a: reloaded.append(True))
    window.show_constraints_for(SimpleNamespace(constraint_paths=("rig/kliff.papr",), constraints={"rig/kliff.papr": raw}), "rig/kliff.pab", "Kliff")
    assert not reloaded

    reselected = []
    monkeypatch.setattr(window, "_on_chain_selected", lambda *a: reselected.append(True))
    window._reselect("chain_0")
    assert reselected == [True]

    # 3. Rig behaviour _refresh_behaviour_table refreshes selection and _on_behaviour_reset keeps current pab
    fake_doc = SimpleNamespace(settings=(), keys=lambda: (), for_key=lambda *_a: (), disabled={})
    window._behaviour = SimpleNamespace(
        settings=(),
        disabled_sections=lambda: (),
        pab="current.pab",
        changed=lambda: False,
        game_path="rig.xml",
        document=fake_doc,
    )
    window._behaviour_original = SimpleNamespace(
        document=fake_doc,
        pab="orig.pab",
        original=b"",
        game_path="rig.xml",
    )
    beh_selected = []
    monkeypatch.setattr(window, "_on_behaviour_selected", lambda *a: beh_selected.append(True))
    window._refresh_behaviour_table()
    assert beh_selected
    window._on_behaviour_reset()
    assert window._behaviour.pab == "current.pab"

    # 4. GizmoMixin._bone_gizmo_active gates on _edit_mode == "off" and _draw_rotation_rings draws clean segments
    vp = window._viewport
    vp._gizmo_anchor = Vec3(0.0, 1.0, 0.0)
    vp._bone_picking = True
    vp._picked_bone = "Bip01"
    vp._bone_gizmo_mode = "rotate"
    vp._edit_mode = "move"
    assert vp._bone_gizmo_active() is False
    vp._edit_mode = "off"
    assert vp._bone_gizmo_active() is True

    polylines = []
    painter = SimpleNamespace(
        setPen=lambda *a, **k: None,
        setBrush=lambda *a, **k: None,
        drawPolyline=lambda poly: polylines.append(len(poly)),
        drawText=lambda *a, **k: None,
    )
    vp._draw_rotation_rings(painter)
    assert len(polylines) > 0

    # 5. Viewport.pause_rendering pauses cleanly
    vp.pause_rendering()

    # 6. KeyTimeline.key_at filters keys outside visible window
    kt = KeyTimeline()
    kt.resize(400, 140)
    kt.set_length(120)
    kt.set_lanes([Lane("pose", "Pose", (5, 45, 110))])
    kt.set_view(zoom=4.0, scroll_seconds=1.0)
    assert kt.key_at(QPointF(kt.x_of(5), 29.0)) is None
    assert kt.key_at(QPointF(kt.x_of(45), 29.0)) == ("pose", 45)


def test_wave3_carry_worker_stale_model_and_guide_mirror(window, monkeypatch) -> None:
    from unittest.mock import MagicMock
    from tools.placement_studio import carry_plan

    # 1. _carry_cache_file is parameterized per model and stale _on_carry_index_ready is ignored
    assert window._carry_cache_file("1_phm") != window._carry_cache_file("2_phw")
    window._carry_model = "2_phw"
    stale_index = MagicMock()
    window._carry_index = None
    window._on_carry_index_ready(("1_phm", stale_index), "")
    assert window._carry_index is None

    # 2. _carry_plan passes hierarchy=self._session.bind_hierarchy to carry_plan.plan_mirrored_move
    binding = window._current_binding()
    if binding is not None and binding.part.in_socket:
        seen_hierarchies = []
        real_plan = carry_plan.plan_mirrored_move

        def spy_mirror(*args, **kwargs):
            seen_hierarchies.append(kwargs.get("hierarchy"))
            return real_plan(*args, **kwargs)

        monkeypatch.setattr(carry_plan, "plan_mirrored_move", spy_mirror)
        # Picking the already-current spot must not auto-check _carry_mirror
        window._carry_mirror.setChecked(False)
        spot_idx = window._carry_box.findData(binding.part.in_socket)
        if spot_idx >= 0:
            window._carry_box.setCurrentIndex(spot_idx)
            window._refresh_carry_plan()
            assert not window._carry_mirror.isChecked()
        window._plan_carry(binding.part.in_socket, True)
        assert seen_hierarchies and seen_hierarchies[0] is window._session.bind_hierarchy
