"""Morph & Refit cross-body port: alias solver, Hybrid retarget rules and PAC lanes."""

from __future__ import annotations

import struct
from types import SimpleNamespace

import numpy as np
import pytest

from cdmw.domain.mesh.cross_body import (
    CrossBodySettings, RetargetDiagnostics, bone_alias_key, climb_to_slot, fold_to_matched, match_bone_names,
    plan_slot_moves, retarget_row,
)
from cdmw.modding.mesh_cross_body import hybrid_retarget_pac, proportion_report, skeleton_parents
from cdmw.modding.mesh_parser import _decode_pac_skin_influences
from cdmw.modding.pac_cloth import decode_pac_cloth_binding, pac_cloth_lods
from cdmw.services.mesh_refit_cross_body import (
    detect_cross_body, fit_uses_body_weights, port_wearer, rig_folder, summary_line,
)
from tests.test_mesh_refit_jiggle_transfer import _fixture


# -- alias solver ---------------------------------------------------------------------------------


def test_alias_key_ignores_case_separators_and_padding():
    assert bone_alias_key("Bip01 L Elbow_In") == bone_alias_key("Bip01 L Elbow In")
    assert bone_alias_key("Bip01 L ForeTwist1") == bone_alias_key("Bip01 L ForeTwist01")
    assert bone_alias_key("Bip01 L Finger01 Joint") == bone_alias_key("Bip01 L Finger01 joint")
    assert bone_alias_key("Bip01 L Finger1", digits=False) != bone_alias_key("Bip01 L Finger01", digits=False)


def test_tiered_matching_resolves_case_before_padding_and_refuses_ties():
    source = ["Root", "Bip01 L Finger1 Joint", "Bip01 L Finger01 Joint", "Bip01 L ForeTwist1", "Beard",
              "Twin_A", "Twin A"]
    target = ["Root", "Bip01 L Finger1 joint", "Bip01 L Finger01 joint", "Bip01 L ForeTwist01", "twin a"]
    match = match_bone_names(source, target)
    assert match.mapping["Root"] == "Root" and match.exact == ("Root",)
    assert match.mapping["Bip01 L Finger1 Joint"] == "Bip01 L Finger1 joint"
    assert match.mapping["Bip01 L Finger01 Joint"] == "Bip01 L Finger01 joint"
    assert match.mapping["Bip01 L ForeTwist1"] == "Bip01 L ForeTwist01"
    # Two source bones share one key: neither matches.
    assert "Twin_A" not in match.mapping and set(match.ambiguous) == {"Twin_A", "Twin A"}
    assert "Beard" in match.source_only


def test_folding_and_palette_climb():
    parents = {"Beard": "Head", "Head": "Neck", "Neck": ""}
    assert fold_to_matched("Beard", parents, {"Neck": "Neck"}) == ("Neck", 2)
    assert fold_to_matched("Beard", parents, {}) == (None, 3)
    assert climb_to_slot("Head", {"Head": "Neck", "Neck": ""}, {"Neck": 4}) == (4, "Neck")
    assert climb_to_slot("Head", {"Head": ""}, {}) == (None, "")


def test_slot_plan_and_row_retarget_with_caps():
    names = ["Neck", "Head", "Beard", "Hair"]
    match = match_bone_names(["Neck", "Head", "Beard", "Hair"], ["Neck", "Head"])
    diagnostics = RetargetDiagnostics()
    plan = plan_slot_moves(names, match, {"Beard": "Head", "Hair": "Head", "Head": "Neck"},
                           ["Neck", "Head"], {"Head": "Neck"}, diagnostics)
    assert plan.moves == {0: 0, 1: 1, 2: 1, 3: 1}
    assert plan.unresolved == {2: "Beard", 3: "Hair"}
    assert retarget_row((1, 2), (0.5, 0.5), plan, 6) == ((1,), (1.0,))
    slots, weights = retarget_row((0, 1, 2), (0.2, 0.3, 0.5), plan, 1)
    assert slots == (1,) and weights == (1.0,)
    assert diagnostics.rows["Beard"]["how"].startswith("folded")


def test_a_row_with_nowhere_to_go_is_refused():
    plan = plan_slot_moves(["Tail"], match_bone_names(["Tail"], ["Root"]), {"Tail": ""}, ["Root"], {})
    assert retarget_row((0,), (1.0,), plan, 6) is None


def test_settings_validate_and_round_trip():
    settings = CrossBodySettings("character/model/1_pc/1_phm", "character/model/1_pc/2_phw", retarget="full",
                                 target_weight_blend=0.5, strict_palette=False)
    assert CrossBodySettings.from_dict(settings.to_dict()) == settings
    with pytest.raises(ValueError):
        CrossBodySettings("character/model/1_pc/1_phm", "character/model/1_pc/1_phm")
    with pytest.raises(ValueError):
        CrossBodySettings("x", "character/model/1_pc/2_phw")
    with pytest.raises(ValueError):
        CrossBodySettings.from_dict({**settings.to_dict(), "version": 3})


def test_rig_detection_and_wearers():
    assert rig_folder("character/model/1_pc/1_phm/armor/x.pac") == "character/model/1_pc/1_phm"
    assert detect_cross_body("character/model/1_pc/1_phm/armor/x.pac",
                             "character/model/1_pc/2_phw/nude/y.pac") == (
        "character/model/1_pc/1_phm", "character/model/1_pc/2_phw")
    assert detect_cross_body("character/model/1_pc/1_phm/a.pac", "character/model/1_pc/1_phm/nude/b.pac") is None
    assert detect_cross_body("character/model/x.pac", "character/model/1_pc/2_phw/nude/y.pac") is None
    assert port_wearer("character/model/1_pc/2_phw") == "damiane" and port_wearer("character/model/2_mon/x") is None
    # Oongka's body is in 5_pom; 14_ptm is another race with its own armour.
    assert port_wearer("character/model/1_pc/5_pom") == "oongka" and port_wearer("character/model/1_pc/14_ptm") is None


def test_hybrid_keeps_authored_weights_unless_asked():
    hybrid = CrossBodySettings("character/model/1_pc/1_phm", "character/model/1_pc/2_phw")
    assert fit_uses_body_weights(None, True) and not fit_uses_body_weights(hybrid, True)
    assert fit_uses_body_weights(CrossBodySettings(hybrid.source_rig, hybrid.target_rig, retarget="full"), True)
    assert fit_uses_body_weights(CrossBodySettings(hybrid.source_rig, hybrid.target_rig, target_weight_blend=1.0), True)
    assert not fit_uses_body_weights(CrossBodySettings(hybrid.source_rig, hybrid.target_rig, retarget="full"), False)


# -- skeleton helpers -----------------------------------------------------------------------------


def _skeleton(rows):
    bones = []
    for index, (name, parent, position) in enumerate(rows):
        matrix = list(np.eye(4).ravel())
        matrix[12:15] = position
        bones.append(SimpleNamespace(index=index, name=name, parent_index=parent, bind_matrix=tuple(matrix)))
    return SimpleNamespace(bones=bones)


def test_proportion_report_ratios():
    source = _skeleton([("Bip01 Pelvis", -1, (0, 1, 0)), ("Bip01 Neck", 0, (0, 1.5, 0)),
                        ("Bip01 L Thigh", 0, (0.1, 1, 0)), ("Bip01 R Thigh", 0, (-0.1, 1, 0)),
                        ("Bip01 Head", 1, (0, 1.7, 0)), ("Bip01 L Foot", 2, (0.1, 0, 0))])
    target = _skeleton([("Bip01 Pelvis", -1, (0, 0.9, 0)), ("Bip01 Neck", 0, (0, 1.35, 0)),
                        ("Bip01 L Thigh", 0, (0.12, 0.9, 0)), ("Bip01 R Thigh", 0, (-0.12, 0.9, 0)),
                        ("Bip01 Head", 1, (0, 1.53, 0)), ("Bip01 L Foot", 2, (0.12, 0, 0))])
    report = proportion_report(source, target)
    assert report["height"]["ratio"] == pytest.approx(0.9)
    assert report["hip_width"]["ratio"] == pytest.approx(1.2)
    assert report["torso_length"]["ratio"] == pytest.approx(0.9)
    assert np.isnan(report["shoulder_width"]["ratio"])
    assert skeleton_parents(source)["Bip01 Head"] == "Bip01 Neck"


def test_reference_retarget_uses_the_alias_map_only_when_given():
    from cdmw.modding.mesh_refit_reference import retarget_transforms

    source = _skeleton([("Root", -1, (0, 0, 0)), ("Bip01 L ForeTwist1", 0, (0, 1, 0))])
    target = _skeleton([("Root", -1, (0, 0, 0)), ("Bip01 L ForeTwist01", 0, (0, 2, 0))])
    plain, plain_palette, plain_notes = retarget_transforms((1,), source, target)
    assert plain_palette.tolist() == [0] and plain_notes == ("Bip01 L ForeTwist1->Root",)
    mapped, palette, notes = retarget_transforms((1,), source, target, {"Bip01 L ForeTwist1": "Bip01 L ForeTwist01"})
    assert palette.tolist() == [1] and notes == ("Bip01 L ForeTwist1=>Bip01 L ForeTwist01",)
    assert mapped[0][3, 1] == pytest.approx(1.0)  # moved up by the target's longer bone


def test_driver_slots_follow_the_alias_map():
    from cdmw.services.mesh_refit_weights import driver_bone_slots

    source = _skeleton([("Root", -1, (0, 0, 0)), ("Bip01 L ForeTwist1", 0, (0, 1, 0))])
    target = _skeleton([("Root", -1, (0, 0, 0)), ("Bip01 L ForeTwist01", 0, (0, 2, 0))])
    assert driver_bone_slots(target, source, (0, 1)) == (0, 0)
    assert driver_bone_slots(target, source, (0, 1), {"Bip01 L ForeTwist1": "Bip01 L ForeTwist01"}) == (0, 1)


# -- PAC lanes ------------------------------------------------------------------------------------

PALETTE = ("", "", "", "Bip01 Beard", "", "", "", "Bip01 Head")
SOURCE = ["Root", "Bip01 Head", "Bip01 Beard"]
PARENTS = {"Root": "", "Bip01 Head": "Root", "Bip01 Beard": "Bip01 Head"}
TARGET = ["Root", "Bip01 Head"]


def _retarget(data, strict=True):
    match = match_bone_names(SOURCE, TARGET)
    return hybrid_retarget_pac(data, PALETTE, match, PARENTS, TARGET, {"Bip01 Head": "Root"}, strict_palette=strict)


def test_strict_validation_refuses_a_palette_slot_the_target_lacks():
    result = _retarget(_fixture(jiggle_low=15))
    assert not result.ok and result.diagnostics.unresolved_slots == {3: "Bip01 Beard"}


def test_relaxed_validation_moves_every_used_influence_onto_valid_slots_at_every_lod():
    source = _fixture(jiggle_low=15)
    result = _retarget(source, strict=False)
    assert result.ok and result.diagnostics.changed_rows > 0
    for level in pac_cloth_lods(result.data):
        for part in level.submeshes:
            for offset in part.source_vertex_offsets:
                slots, weights = _decode_pac_skin_influences(result.data, offset)
                assert set(slots) <= {7} and abs(sum(weights) - 1) < 1e-6
                # Only skin lanes changed.
                assert result.data[offset:offset + 20] == source[offset:offset + 20]
                assert result.data[offset + 36:offset + 40] == source[offset + 36:offset + 40]
    assert any(row["how"] == "dormant palette slot" or row["source"] == "Bip01 Beard"
               for row in result.diagnostics.table())


def test_cloth_records_keep_guides_and_four_influences():
    from tests.test_mesh_refit_jiggle_transfer import _fixture as fixture

    source = fixture(jiggle_low=15, cloth=True)
    result = _retarget(source, strict=False)
    assert result.ok and result.diagnostics.cloth_rows > 0
    for level in pac_cloth_lods(source):
        for index, offset in enumerate(level.submeshes[0].source_vertex_offsets):
            if index:
                assert decode_pac_cloth_binding(result.data, offset)[1:] == decode_pac_cloth_binding(source, offset)[1:]
                assert result.data[offset + 32:offset + 36] == source[offset + 32:offset + 36]
                assert len(_decode_pac_skin_influences(result.data, offset)[0]) <= 4


def test_unplaceable_rows_refuse_their_part():
    match = match_bone_names(SOURCE, ["Other"])
    result = hybrid_retarget_pac(_fixture(jiggle_low=15), PALETTE, match, PARENTS, ["Other"], {}, strict_palette=False)
    assert not result.ok and result.diagnostics.refused_parts


def test_an_already_valid_palette_is_unchanged():
    names = ("", "", "", "Bip01 Head", "", "", "", "Root")
    match = match_bone_names(SOURCE, TARGET)
    source = _fixture(jiggle_low=15)
    result = hybrid_retarget_pac(source, names, match, PARENTS, TARGET, {"Bip01 Head": "Root"})
    assert result.ok and result.data == source and result.diagnostics.changed_rows == 0


def test_summary_line():
    line = summary_line({"exact": 417, "alias": 26, "source_only": ["a"] * 5,
                         "proportions": {"height": {"ratio": 0.94}}})
    assert "417 exact" in line and "26 alias" in line and "x0.94" in line
    assert summary_line(None) == ""
