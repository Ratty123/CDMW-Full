"""Add imported parts to a PAC as parts of their own, on owned fixtures."""

import copy
import re
import struct
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from cdmw.domain.mesh.replacement import ReplacementFile
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.modding.pac_part_extension import (
    PART_LIMIT, AddedPart, PacPartExtension, _write, add_pac_parts, add_pac_xml_parts, extended_pac, pac_part_layout,
    remove_pac_parts,
)
from cdmw.services.mesh_new_parts import NEW_PARTS_NEED_MATERIALS, archive_source, with_new_parts
from cdmw.services.mesh_replacement_draft import load_replacement_state
from cdmw.services.mesh_replacement_import import (
    commit_replacement, compose_import, initial_replacement_state, prepare_import, set_part_inclusion,
)
from cdmw.services.mesh_replacement_output import prepare_replacement_output
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from cdmw.services.mesh_service import MeshService
from tests.test_mesh_cloth_influence import shadow_output
from tests.test_mesh_cloth_transfer import _session, _source
from tests.test_mesh_part_joining import _bindings, _ids, _records, _saved, _shape, _state
from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit, _request
from tests.test_mesh_rust_replacement import command

CLOTH, PLAIN = 0, 1  # The two parts of _source(): the first has moving cloth.
PLATE = "o Leg Plate\nv 0.25 0.25 1\nv 0.75 0.25 1\nv 0.25 0.75 1\nf 1 2 3\n"
STRAPS = PLATE + "o strap\nv 0 0 2\nv 1 0 2\nv 0 1 2\nv 1 1 2\nf 4 5 6\nf 5 7 6\n"


def _wrapper(name, item):
    return (f'\n\t\t\t\t<SkinnedMeshMaterialWrapper ItemID="{item}" _subMeshName="{name}">\n'
            '\t\t\t\t\t<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">\n'
            '\t\t\t\t\t\t<MaterialParameterTexture StringItemID="_normalTexture" ItemID="7" _name="_normalTexture" Index="0">\n'
            f'\t\t\t\t\t\t\t<ResourceReferencePath_ITexture Name="_value" _path="character/texture/{name}_n.dds"/>\n'
            '\t\t\t\t\t\t</MaterialParameterTexture>\n\t\t\t\t\t</Material>\n\t\t\t\t</SkinnedMeshMaterialWrapper>')


def _xml(names=("guide0", "guide1"), variants=2):
    blocks = "".join(
        f'\t<ModelProperty Index="{index}" Version="Reflection">\n\t\t<SkinnedMeshProperty>\n'
        f'\t\t\t<Vector Name="_subMeshResources" IdBase="{index * 100 + len(names)}" isOverrided="true">'
        + "".join(_wrapper(name, index * 100 + i + 1) for i, name in enumerate(names))
        + "\n\t\t\t</Vector>\n\t\t</SkinnedMeshProperty>\n\t</ModelProperty>\n" for index in range(variants))
    return f"<ModelPropertyList>\n{blocks}</ModelPropertyList>\n"


def _walk(data):
    """(name, vertex counts, index counts) of each part, read in sequence as the game does."""
    end = 80 + struct.unpack_from("<I", data, 20)[0]
    lods = data[84]
    at = 85 + 8 * lods
    count, = struct.unpack_from("<H", data, at)
    at += 2
    parts = []
    for _part in range(count):
        texts = []
        for _name in range(2):
            texts.append(data[at + 1:at + 1 + data[at]].decode("ascii"))
            at += 1 + data[at]
        stored = data[at + 35]
        assert data[at] == 1 and 1 <= stored <= lods
        blank = (0,) * (lods - stored)
        parts.append((texts[0], struct.unpack_from(f"<{stored}H", data, at + 40) + blank,
                      struct.unpack_from(f"<{stored}I", data, at + 40 + 2 * stored) + blank))
        at += 40 + 6 * stored
    vertices, indices = (struct.unpack_from(f"<{lods}I", data, 85 + 4 * lods * table) for table in (0, 1))
    assert vertices[-1] == end
    for lod in range(lods):
        assert indices[lod] == vertices[lod] + 40 * sum(part[1][lod] for part in parts)
        stop = indices[lod] + 2 * sum(part[2][lod] for part in parts)
        assert stop == (vertices[lod - 1] if lod else len(data))
    return parts


def _shorter_part(data):
    """The fixture with a second part that has nothing at the lowest detail, as some game parts."""
    layout = pac_part_layout(data)
    (first, _d, first_end), (start, descriptor, _end) = layout.records
    counts = struct.unpack_from("<3H3I", data, descriptor + 40)
    record = (data[start:descriptor + 35] + b"\x02" + data[descriptor + 36:descriptor + 40]
              + struct.pack("<2H2I", *counts[:2], *counts[3:5]))
    stops = (2, 2, 1)
    return _write(data, layout, [data[first:first_end], record],
                  [data[lod.vertices[0]:lod.vertices[stop]] for lod, stop in zip(layout.lods, stops)],
                  [data[lod.indices[0]:lod.indices[stop]] for lod, stop in zip(layout.lods, stops)])


@pytest.mark.parametrize("build", [_source, lambda: _shorter_part(_source())])
def test_a_new_part_is_a_copy_behind_the_others_at_every_lod(build):
    source = build()
    before = _walk(source)
    result, contract = add_pac_parts(source, [AddedPart("Plate", PLAIN), AddedPart("Strap", CLOTH)])
    after = _walk(result)
    assert after[:2] == before and [row[0] for row in after[2:]] == ["Plate", "Strap"]
    assert [row[1:] for row in after[2:]] == [before[PLAIN][1:], before[CLOTH][1:]]
    for part, copied in ((0, 0), (1, 1), (2, PLAIN), (3, CLOTH)):
        levels = zip(pac_cloth_lods(result), pac_cloth_lods(source))
        for new, old in ((level.submeshes[part], original.submeshes[copied]) for level, original in levels):
            assert new.faces == old.faces
            assert [result[at:at + 40] for at in new.source_vertex_offsets] == [
                source[at:at + 40] for at in old.source_vertex_offsets]
    assert remove_pac_parts(result, contract) == source
    assert extended_pac(source, PacPartExtension.from_dict(contract.to_dict())) == result
    with pytest.raises(ValueError, match="no longer match"):
        remove_pac_parts(source, contract)


def test_metadata_that_cannot_be_decoded_is_refused_in_plain_words():
    source = _source()
    layout = pac_part_layout(source)
    data = bytearray(source)
    flags, = struct.unpack_from("<I", data, layout.metadata)
    struct.pack_into("<I", data, layout.metadata, flags | 0x20)  # bone groups, which CDMW does not decode
    with pytest.raises(ValueError, match="cannot read this .pac") as refusal:
        pac_part_layout(bytes(data))
    assert "bone-group" in str(refusal.value.__cause__)


def test_part_limits_and_names_are_checked():
    source = _source()
    full, _contract = add_pac_parts(source, [AddedPart(f"p{index}", 0) for index in range(PART_LIMIT - 2)])
    assert len(_walk(full)) == PART_LIMIT
    with pytest.raises(ValueError, match=f"up to {PART_LIMIT} parts"):
        add_pac_parts(full, [AddedPart("one_more", 0)])
    for parts, reason in (([AddedPart("GUIDE1", 0)], "already has a part"), ([AddedPart("a b", 0)], "Invalid"),
                          ([AddedPart("a", 2)], "Invalid"), ([AddedPart("a", 0), AddedPart("A", 0)], "already has a part")):
        with pytest.raises(ValueError, match=reason):
            add_pac_parts(source, parts)
    with pytest.raises(ValueError, match="cannot read this .pac"):
        pac_part_layout(source[:40])
    value = add_pac_parts(source, [AddedPart("a", 0)])[1].to_dict()
    for broken in ({"parts": []}, {"parts": [["a b", 0]]}, {"parts": [["a", -1]]}, {"result_sha256": "0"}, {"extra": 1}):
        with pytest.raises(ValueError, match="Invalid new part"):
            PacPartExtension.from_dict({**value, **broken})


def test_every_colour_variant_gets_the_wrapper():
    text = _xml()
    grown = add_pac_xml_parts(text, [("guide1", "Plate"), ("guide0", "Strap")])
    assert re.findall(r'_subMeshName="([^"]*)"', grown) == ["guide0", "guide1", "plate", "strap"] * 2
    assert re.findall(r'Wrapper ItemID="(\d+)"', grown) == [*"1234", "101", "102", "103", "104"]
    assert re.findall(r'IdBase="(\d+)"', grown) == ["4", "104"]
    assert grown.count("guide1_n.dds") == 4
    # A material file that was edited takes the game's own wrapper, not the edited one.
    edited = text.replace("guide1_n.dds", "mine_n.dds")
    grown = add_pac_xml_parts(edited, [("guide1", "Plate")], donor=text)
    assert grown.count("guide1_n.dds") == 2 and grown.count("mine_n.dds") == 2
    for broken, names in ((_xml(variants=0), ["guide1"]), (text, ["guide9"])):
        with pytest.raises(ValueError, match="material file"):
            add_pac_xml_parts(broken, [(name, "Plate") for name in names])


@pytest.fixture
def opened(tmp_path, monkeypatch):
    sidecar = ReplacementFile("owned-rust-exact.pac_xml", _xml().encode())
    monkeypatch.setattr("cdmw.services.mesh_replacement_materials.capture_replacement_dependencies",
                        lambda *_: (sidecar,))
    with _session(tmp_path, monkeypatch, _source()) as (host, archive):
        yield host, archive


def _choose(host, archive, tmp_path, text=PLATE, name="new.obj", scope=None):
    path = tmp_path / name
    path.write_text(text)
    chosen = {"scope": "selected", "part_ids": [_ids(host)[index] for index in scope]} if scope else {"scope": "entire"}
    command(host, "replacement_choose", {**chosen, "source_path": str(path), **archive})
    return _state(host)["pending"]


def _output(host):
    return prepare_replacement_output(host.shadow_service.capture_export_snapshot(host.shadow_session_id))


@pytest.mark.parametrize("template", [CLOTH, PLAIN])
def test_an_import_becomes_a_part_of_its_own(tmp_path, opened, template):
    host, archive = opened
    source, before, ids = _source(), _shape(host), _ids(host)
    assert _choose(host, archive, tmp_path)["new_part_reason"] == ""
    response = command(host, "replacement_apply",
                       {"targets": [ids[template]], "materials": "original", "new_parts": True})
    rows = response["state"]["replacement"]["parts"]
    assert [(row["name"], row["included"]) for row in rows] == [("guide0", True), ("guide1", True), ("Leg_Plate", True)]
    assert [row["id"] for row in rows[:2]] == ids and len({row["id"] for row in rows}) == 3
    after = _shape(host)
    assert after[:2] == before and len(after[2][0]) == 3
    made = _output(host)
    assert [row[0] for row in _walk(made.data)] == ["guide0", "guide1", "Leg_Plate"]
    for part in (CLOTH, PLAIN):
        assert _records(made.data, part) == _records(source, part)
    assert parse_mesh(made.data, "owned-rust-exact.pac").submeshes[2].material == (
        parse_mesh(source, "owned-rust-exact.pac").submeshes[template].material)
    assert not any(any(level) for level in _bindings(made.data, 2))
    (sidecar,) = made.companion_files
    assert re.findall(r'_subMeshName="([^"]*)"', sidecar.data.decode()) == ["guide0", "guide1", "leg_plate"] * 2

    command(host, "undo")
    assert shadow_output(host) == source and _shape(host) == before and _ids(host) == ids
    command(host, "redo")
    assert _output(host).data == made.data and _shape(host) == after

    # A new part is edited, left out and exported like the others.
    command(host, "replacement_include", {"part_ids": [rows[2]["id"]], "included": False})
    assert len(_walk(_output(host).data)) == 3 and _records(_output(host).data, PLAIN) == _records(source, PLAIN)
    command(host, "undo")
    _apply_position_edit(host)
    final = _output(host)
    assert final.data != made.data and _records(final.data, 1 - CLOTH) == _records(source, 1 - CLOTH)
    host.finish(_request(host, "finish_request", 62))
    service, sid = host.authoritative_service, host.authoritative_session_id
    snapshot = service.capture_export_snapshot(sid)
    assert service.rebuild_result_from_snapshot(snapshot)[0].data == final.data
    assert archive_source(service._session(sid)) == source
    service.undo(sid)
    session = service._session(sid)
    assert session.original_data == source and len(session.base_mesh.submeshes) == 2


def test_new_parts_can_start_from_one_part_and_be_added_again(tmp_path, opened):
    host, archive = opened
    ids = _ids(host)
    pending = _choose(host, archive, tmp_path, STRAPS)
    assert [row["name"] for row in pending["sources"]] == ["Leg Plate", "strap"]
    command(host, "replacement_apply", {"targets": [ids[PLAIN]] * 2, "materials": "original", "new_parts": True})
    first = _output(host).data
    assert [len(vertices) for vertices, _faces in _shape(host)] == [4, 4, 3, 4]
    # The same names again, one of them started from a part that is new itself.
    _choose(host, archive, tmp_path, STRAPS, "again.obj")
    command(host, "replacement_apply",
            {"targets": [_ids(host)[2], ids[CLOTH]], "materials": "original", "new_parts": True})
    second = _output(host)
    names = ["guide0", "guide1", "Leg_Plate", "strap", "Leg_Plate_02", "strap_02"]
    assert [row[0] for row in _walk(second.data)] == names
    for part in range(4):
        assert _records(second.data, part) == _records(first, part)
    wrappers = re.findall(r'_subMeshName="([^"]*)"', second.companion_files[0].data.decode())
    assert wrappers == [name.casefold() for name in names] * 2
    # A replacement of a new part leaves the part count alone.
    _choose(host, archive, tmp_path, PLATE, "replace.obj", scope=[3])
    command(host, "replacement_apply", {"targets": [_ids(host)[3]], "materials": "original"})
    assert [len(vertices) for vertices, _faces in _shape(host)] == [4, 4, 3, 3, 3, 4]
    for expected in (second.data, first, _source()):
        command(host, "undo")
        assert shadow_output(host) == expected


def test_a_new_part_can_take_the_cloth_of_the_part_it_starts_from(tmp_path, opened):
    host, archive = opened
    flat = "o flat\nv 0 0 0\nv 1 0 0\nv 0 1 0\nv 1 1 0\nf 1 2 4\nf 1 4 3\n"
    _choose(host, archive, tmp_path, flat)
    command(host, "replacement_apply", {"targets": [_ids(host)[CLOTH]], "materials": "original", "new_parts": True,
                                        "preserve_cloth": True})
    output = _output(host).data
    assert _bindings(output, CLOTH) == _bindings(_source(), CLOTH)
    for new, kept in zip(_bindings(output, 2), _bindings(output, CLOTH), strict=True):
        assert sorted(map(repr, new)) == sorted(map(repr, kept))


def test_a_saved_state_names_its_new_parts(tmp_path, opened):
    host, archive = opened
    _choose(host, archive, tmp_path)
    command(host, "replacement_apply", {"targets": [_ids(host)[PLAIN]], "materials": "original", "new_parts": True})
    payload = _saved(host, tmp_path)
    assert payload["version"] == 22 and payload["part_extension"]["parts"] == [["Leg_Plate", PLAIN]]
    for broken in ({"version": 21}, {"part_extension": None}, {"part_extension": {**payload["part_extension"], "parts": []}},
                   {"part_extension": {**payload["part_extension"], "target_sha256": "0" * 64}}):
        with pytest.raises(ValueError, match="[Nn]ew part|joined"):
            load_replacement_state({**copy.deepcopy(payload), **broken}, tmp_path)


def _open_draft(tmp_path):
    seed = parse_mesh(_source(), "character/model/owned.pac")
    seed._cdmw_original_data = _source()
    seed._cdmw_mesh_layer_project_path = str(tmp_path / "draft" / "mesh_layers.json")
    service = MeshService()
    return service, service.open_edit_session(seed).session_id


def test_a_reopened_draft_keeps_new_parts_and_steps_back_to_the_game_file(tmp_path):
    sidecar = ReplacementFile("character/modelproperty/owned.pac_xml", _xml().encode())
    service, sid = _open_draft(tmp_path)
    snapshot = service.capture_export_snapshot(sid)
    ids = [part.part_id for part in initial_replacement_state(snapshot).parts]
    set_part_inclusion(service, snapshot, [ids[CLOTH]], False, dependencies=(sidecar,))
    service.retry_mesh_layer_autosave(sid)
    left_out = prepare_replacement_output(service.capture_export_snapshot(sid)).data
    snapshot = service.capture_export_snapshot(sid)
    path = tmp_path / "new.obj"
    path.write_text(PLATE)
    pending, targets = with_new_parts(prepare_import(snapshot, path), [ids[PLAIN]])
    mesh, state = compose_import(pending, targets)
    commit_replacement(service, replace(snapshot, original_data=pending.snapshot.original_data), mesh, state, label="Add")
    service.retry_mesh_layer_autosave(sid)
    expected = prepare_replacement_output(service.capture_export_snapshot(sid)).data
    assert len(_walk(expected)) == 3 and expected != left_out
    service.close_edit_session(sid)

    service, sid = _open_draft(tmp_path)
    session = service._session(sid)
    for step, parts, output in ((0, 3, expected), (-1, 2, left_out), (1, 3, expected)):
        if step:
            assert service.step_history_journal(sid, step).ok
        assert len(session.base_mesh.submeshes) == len(session.working_mesh.submeshes) == parts
        assert archive_source(session) == _source()
        assert prepare_replacement_output(service.capture_export_snapshot(sid)).data == output
    # An editor opens over the saved parts, and Undo there removes only its own edit.
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid),
                                           tmp_path / "editor", process_generation=1)
    try:
        assert [row["name"] for row in _state(host)["parts"]] == ["guide0", "guide1", "Leg_Plate"]
        assert shadow_output(host) == expected
        _choose(host, {}, tmp_path, STRAPS, "more.obj")
        command(host, "replacement_apply", {"targets": [ids[PLAIN]] * 2, "materials": "original", "new_parts": True})
        assert [row[0] for row in _walk(shadow_output(host))][2:] == ["Leg_Plate", "Leg_Plate_02", "strap"]
        command(host, "undo")
        assert shadow_output(host) == expected
    finally:
        host.cancel()
        service.close_edit_session(sid, force_without_saving=True)


def test_new_parts_refuse_what_they_cannot_do(tmp_path, monkeypatch, opened):
    host, archive = opened
    ids = _ids(host)
    _choose(host, archive, tmp_path, STRAPS)
    good = {"targets": [ids[PLAIN]] * 2, "materials": "original", "new_parts": True}
    for wrong, reason in (({"new_parts": 1}, "enabled or disabled"), ({"add_to_part": True}, "enabled or disabled"),
                          ({"targets": [ids[PLAIN]]}, "starts from"), ({"targets": [ids[PLAIN], "other"]}, "starts from")):
        with pytest.raises(ValueError, match=reason):
            command(host, "replacement_apply", {**good, **wrong})
    assert shadow_output(host) == _source()
    monkeypatch.setattr("cdmw.services.mesh_new_parts.PART_LIMIT", 3)
    _choose(host, archive, tmp_path, STRAPS)
    assert "up to 3 parts" in _state(host)["pending"]["new_part_reason"]
    with pytest.raises(ValueError, match="up to 3 parts"):
        command(host, "replacement_apply", good)


def test_new_parts_need_the_material_file(tmp_path, monkeypatch):
    with _session(tmp_path, monkeypatch, _source()) as (host, archive):
        assert _choose(host, archive, tmp_path)["new_part_reason"] == NEW_PARTS_NEED_MATERIALS
        with pytest.raises(ValueError, match="material file"):
            command(host, "replacement_apply",
                    {"targets": [_ids(host)[PLAIN]], "materials": "original", "new_parts": True})


def test_paint_on_a_new_part_reaches_its_own_material(tmp_path, monkeypatch):
    from cdmw.core.pac_xml_standard_material import STANDARD_SHADER, find_material_wrappers
    from cdmw.models import ArchiveEntry
    from cdmw.services.mesh_pbr_paint_output import BakedPbrMaterialOverride, apply_baked_pbr_xml_patch
    from cdmw.ui.mesh_editor.tab_rust_process import MeshEditorRustProcessMixin

    game = _xml(variants=1).encode()
    monkeypatch.setattr("cdmw.services.mesh_replacement_materials.capture_replacement_dependencies",
                        lambda *_: (ReplacementFile("owned-rust-exact.pac_xml", game),))
    monkeypatch.setattr("cdmw.services.archive_read_service.read_archive_entry_data", lambda *_a, **_k: (game, False, ""))
    entry, sidecar = (ArchiveEntry(f"owned-rust-exact{suffix}", tmp_path / "0.pamt", tmp_path / "0.paz", 0, 1, 1, 0, 0)
                      for suffix in (".pac", ".pac_xml"))
    pixels = np.full((4, 4, 4), 128, dtype=np.uint8)
    with _session(tmp_path, monkeypatch, _source()) as (host, archive):
        # The number at the end must not send the paint to guide1, the part of the same name.
        _choose(host, archive, tmp_path, PLATE.replace("Leg Plate", "guide1"))
        command(host, "replacement_apply", {"targets": [_ids(host)[CLOTH]], "materials": "original", "new_parts": True})
        added = _output(host)
        host.finish(_request(host, "finish_request", 62))
        tab = SimpleNamespace(
            standalone_controller=SimpleNamespace(mesh_service=host.authoritative_service,
                                                  active_session_id=host.authoritative_session_id),
            _baked_pbr_overrides={2: BakedPbrMaterialOverride(2, "guide1_02", "", 4, pixels, pixels)},
            _archive_texture_indexes=lambda: ({sidecar.path: (sidecar,)}, {}), _archive_sidecar_indexes=lambda: ({}, {}))
        tab._parts_in_build = lambda **kwargs: MeshEditorRustProcessMixin._parts_in_build(tab, **kwargs)
        plan = MeshEditorRustProcessMixin._baked_pbr_plan(tab, entry)
        assert plan.blocked == () and [row.wrapper_submesh_name for row in plan.outputs] == ["guide1_02"]
        written = apply_baked_pbr_xml_patch(added.companion_files[0].data.decode(), plan).decode()
        assert {row.submesh_name: row.shader for row in find_material_wrappers(written)} == {
            "guide0": "SkinnedMeshStandard_Ver2", "guide1": "SkinnedMeshStandard_Ver2", "guide1_02": STANDARD_SHADER}
        # Without the new part, its paint is left out and the game's own file is used again.
        host.authoritative_service.undo(host.authoritative_session_id)
        assert MeshEditorRustProcessMixin._baked_pbr_plan(tab, entry).outputs == ()
