"""Morph & Refit Body-Hiding: shipped-tag selector, prefab retag and custom rules."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from cdmw.core.equipment_visibility import SHRINK_PATH, author_custom_shrink_rule, shrink_rules
from cdmw.core.prefab_binary import decode_prefab_binary
from cdmw.domain.mesh.body_hiding import (
    CONFLICT_WARNING, BodyHidingChoice, approximate_cover_band, approximate_covered_vertices, grouped_shrink_tags, shrink_tag_group,
)
from cdmw.services.mesh_body_hiding import (
    BodyHidingRefused, body_hiding_catalogue, component_tag_readout, prepare_body_hiding, retag_prefab_shrink,
)
from tests.test_keep_layers_underneath import OTHER_PAC, mesh_entries, mesh_files
from tests.test_new_item_body_visibility import SHRINK, prefab, receivers
from tests.test_new_item_service import PAC

ROOT = "character/bin__/prefab/1_pc/test/"


def _tags(data):
    return [(obj.name, dict(obj.values)["_shrinkTag"].text, dict(obj.values)["_label"].text)
            for obj in decode_prefab_binary(data).objects]


def test_rules_read_receivers_and_depth_bias_in_order():
    rules = {rule.name: rule for rule in shrink_rules(SHRINK)}
    assert set(rules) == {"Helm", "Shoulder", "Hand"}
    assert rules["Hand"].receivers == ("Nude", "Underwear")
    assert rules["Helm"].depth_bias is None  # the fixture's bias is an attribute, not text
    assert rules["Helm"].hides_skin


def test_selector_groups_by_slot():
    groups = dict(body_hiding_catalogue(SHRINK))
    assert [r.name for r in groups["Head"]] == ["Helm"]
    assert [r.name for r in groups["Hands"]] == ["Hand"]
    assert shrink_tag_group("Upperbody_Up_Hair") == "Upper body"
    assert shrink_tag_group("LongHair") == "Hair and face"
    assert shrink_tag_group("Abyss_Gauntlet") == "Hands"
    assert shrink_tag_group("Mystery") == "Other"


def test_approximate_highlight_is_a_height_band():
    rule = {r.name: r for r in shrink_rules(SHRINK)}["Helm"]
    assert approximate_cover_band(rule) == (0.86, 1.0)
    points = [(0, y / 10, 0) for y in range(11)]
    assert approximate_covered_vertices(points, rule) == (9, 10)


def test_retag_changes_only_the_shrink_tag_even_where_another_field_has_the_same_text():
    data = prefab(((PAC, "Hand"), (OTHER_PAC, "Hand")))
    result = retag_prefab_shrink("x.prefab", data, (PAC,), "Upperbody_Up")
    assert len(result.data) != len(data)  # a longer tag: pointers moved, not padded
    assert _tags(result.data) == [("CD_TestComponent_00", "Upperbody_Up", "Hand"),
                                  ("CD_TestComponent_01", "Hand", "Hand")]
    assert result.components == [{"component": "CD_TestComponent_00", "model_path": PAC.casefold(),
                                  "source_tag": "Hand", "tag": "Upperbody_Up"}]
    shorter = retag_prefab_shrink("x.prefab", data, (PAC,), "Foot")
    assert _tags(shorter.data)[0][1] == "Foot"
    same = retag_prefab_shrink("x.prefab", data, (PAC,), "Hand")
    assert same.data == data


def test_retag_refuses_an_undetermined_or_incomplete_walk(monkeypatch):
    data = prefab(((PAC, "Hand"),))
    monkeypatch.setattr("cdmw.core.prefab_binary.walk_is_determined", lambda _data: False)
    with pytest.raises(BodyHidingRefused, match="not determined"):
        retag_prefab_shrink("x.prefab", data, (PAC,), "Foot")
    with pytest.raises(Exception):
        retag_prefab_shrink("x.prefab", data[:-40], (PAC,), "Foot")


def test_retag_refuses_a_prefab_without_the_mesh():
    with pytest.raises(BodyHidingRefused, match="no SkinnedMeshComponent"):
        retag_prefab_shrink("x.prefab", prefab(((OTHER_PAC, "Hand"),)), (PAC,), "Foot")


def test_readout_lists_current_tags():
    data = prefab(((OTHER_PAC, "Helm"), (PAC, "Hand")))
    assert component_tag_readout(data, PAC) == ({"component": "CD_TestComponent_01", "tags": ["Hand"]},)


def test_shipped_tag_writes_only_prefabs():
    files = mesh_files()
    entries, read = mesh_entries(files)
    out = prepare_body_hiding((PAC,), BodyHidingChoice("Shoulder"), entries, read)
    patched = {entry.path: data for entry, data in out.patches}
    assert set(patched) == {ROOT + "garment.prefab", ROOT + "garment_set.prefab"}
    assert SHRINK_PATH not in patched and not out.record["ships_descriptor"]
    assert _tags(patched[ROOT + "garment_set.prefab"])[0][1] == "Helm"
    assert _tags(patched[ROOT + "garment_set.prefab"])[1][1] == "Shoulder"
    assert out.record["receivers"] == ["Helm", "Nude"]
    assert prepare_body_hiding((PAC,), BodyHidingChoice("Shoulder"), entries, read).record == out.record


def test_unknown_tag_and_missing_prefab_are_refused():
    files = mesh_files()
    entries, read = mesh_entries(files)
    with pytest.raises(ValueError, match="not a shipped"):
        prepare_body_hiding((PAC,), BodyHidingChoice("Nonexistent"), entries, read)
    with pytest.raises(ValueError, match="No prefab"):
        prepare_body_hiding(("character/model/none.pac",), BodyHidingChoice("Hand"), entries, read)


def test_custom_rule_adds_and_removes_receivers_and_warns():
    files = mesh_files()
    entries, read = mesh_entries(files)
    choice = BodyHidingChoice("Hand", custom=True, add_receivers=("Helm",), remove_receivers=("Underwear",))
    out = prepare_body_hiding((PAC,), choice, entries, read)
    patched = {entry.path: data for entry, data in out.patches}
    tag = out.record["tag"]
    assert tag.startswith("CDMW_Hand_") and out.record["ships_descriptor"]
    assert receivers(patched[SHRINK_PATH], tag) == {"Nude", "Helm"}
    assert receivers(patched[SHRINK_PATH], "Hand") == {"Nude", "Underwear"}
    assert CONFLICT_WARNING in out.notes
    assert _tags(patched[ROOT + "garment.prefab"])[0][1] == tag


def test_custom_rule_refuses_inexact_requests():
    with pytest.raises(ValueError, match="does not cut"):
        author_custom_shrink_rule(SHRINK, "Hand", "CDMW_X", remove=("Helm",))
    with pytest.raises(ValueError, match="already cuts"):
        author_custom_shrink_rule(SHRINK, "Hand", "CDMW_X", add=("Nude",))
    with pytest.raises(ValueError, match="Unknown layers"):
        author_custom_shrink_rule(SHRINK, "Hand", "CDMW_X", add=("Wings",))
    added = author_custom_shrink_rule(SHRINK, "Hand", "CDMW_X", add=("Mask",))
    assert [r.receivers for r in shrink_rules(added) if r.name == "CDMW_X"] == [("Nude", "Underwear", "Mask")]
    # Shipped rules keep their receivers; Shoulder-style rules cutting Hand would also cut the clone.
    assert [r.receivers for r in shrink_rules(added) if r.name == "Hand"] == [("Nude", "Underwear")]


def test_choice_validation_and_round_trip():
    choice = BodyHidingChoice("Hand", True, ("Helm",), ("Nude",))
    assert BodyHidingChoice.from_dict(choice.to_dict()) == choice
    assert BodyHidingChoice.from_dict(BodyHidingChoice("Hand").to_dict()) == BodyHidingChoice("Hand")
    with pytest.raises(ValueError):
        BodyHidingChoice("Hand", add_receivers=("Helm",))
    with pytest.raises(ValueError):
        BodyHidingChoice("Hand", custom=True)
    with pytest.raises(ValueError):
        BodyHidingChoice("bad tag")
    with pytest.raises(ValueError):
        BodyHidingChoice.from_dict({"version": 9, "tag": "Hand"})


def test_mod_export_dialog_keeps_layer_visibility_and_body_hiding_mutually_exclusive(tmp_path):
    import time
    from PySide6.QtWidgets import QApplication, QWidget
    from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog

    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    dialog_with_choice = MeshModExportDialog(
        parent,
        title="Test",
        description="Desc",
        output_parent=str(tmp_path),
        output_choice="dmm_loose",
        manager_profile="dmm",
        refit_panels={
            "load_descriptor": lambda _stop: SHRINK,
            "body_hiding": BodyHidingChoice("Hand"),
        },
    )
    try:
        assert dialog_with_choice.body_hiding_panel.enabled_box.isChecked()
        assert not dialog_with_choice.keep_layers.isEnabled()
    finally:
        deadline = time.monotonic() + 5.0
        while dialog_with_choice.body_hiding_panel._runner.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        dialog_with_choice.close()
        dialog_with_choice.deleteLater()

    dialog_async = MeshModExportDialog(
        parent,
        title="Test",
        description="Desc",
        output_parent=str(tmp_path),
        output_choice="dmm_loose",
        manager_profile="dmm",
        refit_panels={
            "load_descriptor": lambda _stop: SHRINK,
            "body_hiding": None,
        },
    )
    try:
        dialog_async.keep_layers.setChecked(True)
        dialog_async.body_hiding_panel.set_rules(shrink_rules(SHRINK))
        assert not dialog_async.body_hiding_panel.enabled_box.isEnabled()
        assert not dialog_async.body_hiding_panel.enabled_box.isChecked()
    finally:
        deadline = time.monotonic() + 5.0
        while dialog_async.body_hiding_panel._runner.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        dialog_async.close()
        dialog_async.deleteLater()
        parent.close()
        parent.deleteLater()
        app.processEvents()
