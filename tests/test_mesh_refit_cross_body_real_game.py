"""Read-only corpus checks for the Morph & Refit cross-body port (1_phm, 2_phw, 14_ptm).

Nothing is written. These are corpus checks of matching, retargeting and
palette validation; they do not prove in-game skinning or deformation.
"""

from __future__ import annotations

from collections import Counter
from functools import lru_cache

import pytest

pytestmark = pytest.mark.real_game

RIGS = {"phm": "character/model/1_pc/1_phm/phm_01.pab", "phw": "character/model/1_pc/2_phw/phw_01.pab",
        "ptm": "character/model/1_pc/14_ptm/ptm_01.pab"}
NUDES = {"phm": "character/model/1_pc/1_phm/nude/phm_00_nude_00_0001.pac"}
ARMOR = "character/model/1_pc/1_phm/armor/"
ARMORS = {"phm": ARMOR, "phw": "character/model/1_pc/2_phw/armor/"}


def _root():
    from tools.placement_studio import corpus

    root = corpus.game_root()
    if not root.is_dir():
        pytest.skip("needs the installed game")
    return root


@lru_cache(maxsize=1)
def _entries():
    from cdmw.services.mesh_layer_visibility import mounted_entries

    wanted = set(RIGS.values()) | set(NUDES.values())
    return mounted_entries(_root(), lambda p: p in wanted or (
        p.endswith(".pac") and any(p.startswith(folder) for folder in ARMORS.values())))


def _read(entry):
    from cdmw.core.archive_extraction import read_archive_entry_data

    return read_archive_entry_data(entry, None)[0]


@lru_cache(maxsize=None)
def _skeleton(key):
    from cdmw.modding.skeleton_parser import parse_pab

    return parse_pab(_read(_entries()[RIGS[key]]), RIGS[key])


def _names(key):
    return [str(bone.name) for bone in _skeleton(key).bones]


def test_protagonist_skeletons_match_exactly_and_by_alias():
    from cdmw.domain.mesh.cross_body import match_bone_names

    assert [len(_names(k)) for k in ("phm", "phw", "ptm")] == [448, 462, 430]
    assert len(set(_names("phm")) & set(_names("phw")) & set(_names("ptm"))) == 398
    pair = match_bone_names(_names("phm"), _names("phw"))
    assert len(pair.exact) == 417 and len(pair.aliases) >= 18 and not pair.ambiguous
    # What stays unmatched on Kliff is face hair, the FPS camera and the eye IK target.
    assert set(pair.source_only) <= {"B_Camera_FPS_00", "B_IK_Eyes_00", "Bip01 F Beard", "Bip01 L Beard",
                                     "Bip01 R Beard"}
    for source, target in (("phw", "phm"), ("phm", "ptm"), ("phw", "ptm"), ("ptm", "phw")):
        match = match_bone_names(_names(source), _names(target))
        assert len(match.mapping) >= 398 and not match.ambiguous, (source, target)
        assert all(name in set(_names(target)) for name in match.mapping.values())


def test_proportion_report_is_finite_on_real_rigs():
    from cdmw.modding.mesh_cross_body import proportion_report

    report = proportion_report(_skeleton("phm"), _skeleton("phw"))
    for key in ("height", "shoulder_width", "hip_width", "torso_length", "arm_length", "leg_length"):
        assert 0.6 < report[key]["ratio"] < 1.5, (key, report[key])


def test_alias_map_lowers_reference_substitutions():
    from cdmw.domain.mesh.cross_body import match_bone_names
    from cdmw.modding.mesh_parser import resolve_pac_bone_palette
    from cdmw.modding.mesh_refit_reference import retarget_transforms

    palette = resolve_pac_bone_palette(_read(_entries()[NUDES["phm"]]), _skeleton("phm"))
    assert palette
    _t, _p, plain = retarget_transforms(palette, _skeleton("phm"), _skeleton("phw"))
    mapping = match_bone_names(_names("phm"), _names("phw")).mapping
    _t, _p, mapped = retarget_transforms(palette, _skeleton("phm"), _skeleton("phw"), mapping)
    folded = [row for row in mapped if "->" in row]
    assert len(folded) <= len([row for row in plain if "->" in row])


def _outfits(limit=60, rig="phm"):
    rows = []
    for path, entry in sorted(_entries().items()):
        if path.startswith(ARMORS[rig]) and path.endswith(".pac"):
            rows.append((path, entry))
            if len(rows) >= limit:
                break
    return rows


@pytest.mark.parametrize("source,target", [("phm", "phw"), ("phm", "ptm"), ("phw", "phm")])
def test_hybrid_retarget_validates_every_used_bone_and_caps(source, target):
    from cdmw.domain.mesh.cross_body import match_bone_names
    from cdmw.modding.mesh_cross_body import hybrid_retarget_pac, skeleton_parents, target_valid_slots
    from cdmw.modding.mesh_parser import (
        PAC_SKIN_GATE_DISABLED, PAC_SKIN_GATE_MASK, _decode_pac_skin_influences, resolve_pac_bone_palette,
    )
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.services.mesh_service_morph_jiggle import palette_names

    source_sk, target_sk = _skeleton(source), _skeleton(target)
    target_names = set(_names(target))
    match = match_bone_names(_names(source), _names(target))
    outcomes = Counter()
    for path, entry in _outfits(120, source):
        data = _read(entry)
        names = palette_names(data, source_sk)
        if not names:
            outcomes["no palette"] += 1
            continue
        try:
            pac_cloth_lods(data)
        except ValueError:
            outcomes["layout"] += 1
            continue
        valid = target_valid_slots(data, target_sk)
        strict = hybrid_retarget_pac(data, names, match, skeleton_parents(source_sk), _names(target),
                                     skeleton_parents(target_sk), strict_palette=True, valid_slots=valid)
        outcomes["strict ok" if strict.ok else "strict refused"] += 1
        # The game resolves palettes by bone hash: strict acceptance must agree with that.
        resolves = bool(resolve_pac_bone_palette(strict.data, target_sk))
        if strict.ok:
            assert resolves, path
        elif strict.diagnostics.unresolved_slots:
            assert not resolves, path
        if valid is not None:
            # Names and hashes agree on which slots the target has.
            assert valid == frozenset(slot for slot, name in enumerate(names) if name in target_names), path
        relaxed = hybrid_retarget_pac(data, names, match, skeleton_parents(source_sk), _names(target),
                                      skeleton_parents(target_sk), strict_palette=False, valid_slots=valid)
        if not relaxed.ok:
            outcomes["relaxed refused"] += 1
            continue
        outcomes["relaxed ok"] += 1
        assert len(relaxed.data) == len(data)
        for level in pac_cloth_lods(relaxed.data):
            for part in level.submeshes:
                for offset in part.source_vertex_offsets:
                    slots, _weights = _decode_pac_skin_influences(relaxed.data, offset)
                    assert all(names[slot] in target_names for slot in slots), (path, slots)
                    cap = 6 if (relaxed.data[offset + 39] & PAC_SKIN_GATE_MASK) == PAC_SKIN_GATE_DISABLED else 4
                    assert len(slots) <= cap
    assert outcomes["relaxed ok"] >= 5, outcomes
    if source == "phw":
        # Damiane's armour names female-only helper bones Kliff's skeleton lacks: refused, not shipped.
        assert outcomes["strict refused"] > 0, outcomes
    print(source, "->", target, dict(outcomes))


def test_a_multi_pac_set_round_trips():
    from cdmw.domain.mesh.cross_body import match_bone_names
    from cdmw.modding.mesh_cross_body import hybrid_retarget_pac, skeleton_parents
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.services.mesh_service_morph_jiggle import palette_names

    by_set = {}
    for path, entry in _outfits(400):
        stem = path.rsplit("/", 1)[-1]
        number = stem.rsplit("_", 1)[-1].split(".")[0]
        by_set.setdefault(number, []).append((path, entry))
    pieces = next((rows for rows in by_set.values() if len(rows) >= 2), None)
    if pieces is None:
        pytest.skip("no two armour pieces share a set number in the sample")
    match = match_bone_names(_names("phm"), _names("phw"))
    written = 0
    for path, entry in pieces[:4]:
        data = _read(entry)
        names = palette_names(data, _skeleton("phm"))
        if not names:
            continue
        result = hybrid_retarget_pac(data, names, match, skeleton_parents(_skeleton("phm")), _names("phw"),
                                     skeleton_parents(_skeleton("phw")), strict_palette=False)
        if result.ok:
            pac_cloth_lods(result.data)
            again = hybrid_retarget_pac(result.data, names, match, skeleton_parents(_skeleton("phm")), _names("phw"),
                                        skeleton_parents(_skeleton("phw")), strict_palette=False)
            assert again.data == result.data  # a second pass changes nothing
            written += 1
    assert written >= 1
