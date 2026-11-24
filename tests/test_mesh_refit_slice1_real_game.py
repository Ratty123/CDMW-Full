"""Read-only corpus checks for Morph & Refit Slice 1 against the installed game.

Nothing is written to the game or to DMM. These are source/corpus checks; they
do not prove in-game jiggle, shrink rendering or deformation.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_game

PGW_NUDE = "character/model/1_pc/10_pgw/nude/cd_pgw_00_nude_00_0001.pac"
PHW_NUDE = "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001.pac"
PHW_RIG = "character/model/1_pc/2_phw/phw_01.pab"
SHRINK = "character/descriptors/partshrinkdesc.xml"


def _root() -> Path:
    from tools.placement_studio import corpus

    root = corpus.game_root()
    if not root.is_dir():
        pytest.skip("needs the installed game")
    return root


@lru_cache(maxsize=1)
def _entries():
    from cdmw.services.mesh_layer_visibility import mounted_entries

    def wanted(path):
        return path in {PGW_NUDE, PHW_NUDE, PHW_RIG, SHRINK} or (
            path.startswith("character/bin__/prefab/1_pc/") and path.endswith(".prefab"))

    return mounted_entries(_root(), wanted)


def _read(entry) -> bytes:
    from cdmw.core.archive_extraction import read_archive_entry_data

    return read_archive_entry_data(entry, None)[0]


def _game_fingerprint():
    root = _root()
    rows = []
    for path in sorted(root.glob("*/*.pamt")) + sorted((root / "meta").glob("*.papgt")):
        stat = path.stat()
        rows.append((str(path), stat.st_size, stat.st_mtime_ns))
    return rows


def test_shipped_descriptor_has_44_grouped_tags():
    from cdmw.core.equipment_visibility import shrink_rules
    from cdmw.domain.mesh.body_hiding import OTHER_GROUP, grouped_shrink_tags

    rules = shrink_rules(_read(_entries()[SHRINK]))
    assert len(rules) == 44
    assert {"Hair", "LongHair", "Underwear", "Helm", "Helm_Mask", "Upperbody", "Lowerbody", "Foot", "Hand"} <= {
        rule.name for rule in rules}
    grouped = dict(grouped_shrink_tags(rules))
    assert OTHER_GROUP not in grouped, [rule.name for rule in grouped.get(OTHER_GROUP, ())]
    assert any(rule.hides_skin for rule in rules)


def test_custom_rule_on_the_shipped_descriptor_reads_back():
    from cdmw.core.equipment_visibility import author_custom_shrink_rule, shrink_rules

    data = _read(_entries()[SHRINK])
    before = {rule.name: rule.receivers for rule in shrink_rules(data)}
    source = before["Upperbody"]
    added = next(name for name in ("Lowerbody", "Foot", "Hand") if name not in source)
    result = author_custom_shrink_rule(data, "Upperbody", "CDMW_Test", add=(added,), remove=(source[0],))
    after = {rule.name: rule.receivers for rule in shrink_rules(result)}
    assert after["CDMW_Test"] == (*source[1:], added)
    for name, receivers in before.items():
        assert tuple(n for n in after[name] if n != "CDMW_Test") == receivers


def test_byte38_transfer_restores_the_pgw_nude_jiggle_at_lod0_and_raises_every_lod():
    from cdmw.domain.mesh.jiggle_transfer import JiggleTransferSettings, jiggle_numerator
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.modding.pac_jiggle_transfer import BodySurface, transfer_body_jiggle
    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.services.mesh_service_morph_jiggle import palette_names

    before = _game_fingerprint()
    body = _read(_entries()[PGW_NUDE])
    names = palette_names(body, parse_pab(_read(_entries()[PHW_RIG]), PHW_RIG))
    assert names
    stripped = bytearray(body)
    levels = pac_cloth_lods(body)
    for level in levels:
        for part in level.submeshes:
            for offset in part.source_vertex_offsets:
                stripped[offset + 38] |= 0x0F
    surface = BodySurface(body, names)
    result, report = transfer_body_jiggle(bytes(stripped), surface, names,
                                          JiggleTransferSettings(blend_bone_weights=False))
    lod0 = levels[0]
    jiggly = 0
    for part in lod0.submeshes:
        for offset in part.source_vertex_offsets:
            original = jiggle_numerator(body[offset + 38])
            jiggly += original > 0
            assert jiggle_numerator(result[offset + 38]) == original
            assert result[offset + 38] & 0xF0 == body[offset + 38] & 0xF0
    assert jiggly == 1761
    assert {row.lod for row in report.parts if row.raised} == set(range(len(levels)))
    # With the weight blend on, moving the body's own rows towards the body is a no-op
    # within one byte step: shares already there are never added again.
    from cdmw.modding.mesh_parser import _decode_pac_skin_influences

    blended, _ = transfer_body_jiggle(bytes(stripped), surface, names, JiggleTransferSettings())
    worst = 0.0
    for part in lod0.submeshes:
        for offset in part.source_vertex_offsets:
            before_row = dict(zip(*_decode_pac_skin_influences(body, offset)))
            after_row = dict(zip(*_decode_pac_skin_influences(blended, offset)))
            for slot in set(before_row) | set(after_row):
                worst = max(worst, abs(before_row.get(slot, 0.0) - after_row.get(slot, 0.0)))
    assert worst <= 2.5 / 255, worst
    assert _game_fingerprint() == before


def test_real_outfit_prefabs_retag_exactly_or_refuse():
    from cdmw.core.prefab_binary import decode_prefab_binary
    from cdmw.services.mesh_body_hiding import BodyHidingRefused, retag_prefab_shrink

    retagged = refused = 0
    for path, entry in sorted(_entries().items()):
        if "/2_phw/" not in path and "/02_phw/" not in path:
            continue
        data = _read(entry)
        try:
            doc = decode_prefab_binary(data)
        except Exception:
            continue
        meshes = [value.text for obj in doc.objects if obj.component_type == "SkinnedMeshComponent"
                  for name, value in obj.values if name in {"_skinnedMeshFile", "_skinnedMeshFileName"}]
        tags = [value.text for obj in doc.objects if obj.component_type == "SkinnedMeshComponent"
                for name, value in obj.values if name == "_shrinkTag"]
        if len(meshes) != 1 or len(tags) != 1 or not tags[0]:
            continue
        new = "Upperbody_Up" if tags[0] != "Upperbody_Up" else "Hand"
        try:
            result = retag_prefab_shrink(path, data, meshes, new)
        except BodyHidingRefused:
            refused += 1
            continue
        after = decode_prefab_binary(result.data)
        assert [v.text for o in after.objects for n, v in o.values if n == "_shrinkTag"] == [new]
        assert hashlib.sha256(data).hexdigest() == hashlib.sha256(_read(entry)).hexdigest()
        retagged += 1
        if retagged >= 40:
            break
    assert retagged >= 10, (retagged, refused)


def test_installed_dmm_body_scan_writes_nothing():
    from cdmw.services.dmm_send import dmm_mods_folder, find_dmm
    from cdmw.services.mesh_refit_body_sources import scan_dmm_body_mods

    install = find_dmm()
    if install is None:
        pytest.skip("needs an installed DMM")
    mods = dmm_mods_folder(install)

    def stamps():
        rows = []
        for path in sorted(mods.rglob("*"))[:20000]:
            stat = path.stat()
            rows.append((str(path), stat.st_size, stat.st_mtime_ns))
        return rows

    before = stamps()
    found = scan_dmm_body_mods(str(install))
    assert stamps() == before
    assert all(candidate.file.is_file() and candidate.game_path.endswith(".pac") for candidate in found)
