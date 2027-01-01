"""Add an import to a part that stays, and combine parts, on owned fixtures."""

import copy
from contextlib import ExitStack
from dataclasses import replace

import pytest

from cdmw.modding.pac_cloth import pac_cloth_binding, pac_cloth_lods
from cdmw.services.mesh_part_joining import JOIN_NEEDS_NO_HAIR, JOIN_NEEDS_PAC, join_refusal
from cdmw.services.mesh_replacement_draft import load_replacement_state, save_replacement_state
from cdmw.services.mesh_replacement_output import prepare_replacement_output
from tests.test_mesh_cloth_influence import shadow_output
from tests.test_mesh_cloth_transfer import _editor, _rigged_return, _session, _source
from tests.test_mesh_editor_replacement_sequences import open_editor
from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit, _request
from tests.test_mesh_rust_replacement import command

CLOTH, PLAIN = 0, 1  # The two parts of _source(): the first has moving cloth.


def _state(host):
    return host.state_payload()["replacement"]


def _ids(host):
    return [row["id"] for row in _state(host)["parts"]]


def _mesh(host):
    return host.shadow_service.working_mesh(host.shadow_session_id)


def _shape(host):
    return [(list(part.vertices), list(part.faces)) for part in _mesh(host).submeshes]


def _records(data, part):
    """The 40 bytes of each vertex of a part, for every LOD."""
    return [[data[offset:offset + 40] for offset in level.submeshes[part].source_vertex_offsets]
            for level in pac_cloth_lods(data)]


def _bindings(data, part):
    return [[pac_cloth_binding(data, offset) for offset in level.submeshes[part].source_vertex_offsets]
            for level in pac_cloth_lods(data)]


def _choose(host, archive, tmp_path, part, name="added.obj", z=1):
    path = tmp_path / name
    path.write_text(f"o plate\nv 0.25 0.25 {z}\nv 0.75 0.25 {z}\nv 0.25 0.75 {z}\nf 1 2 3\n")
    command(host, "replacement_choose", {"scope": "selected", "part_ids": [_ids(host)[part]],
                                         "source_path": str(path), **archive})
    return {"targets": [_ids(host)[part]], "materials": "original", "add_to_part": True}


def _saved(host, tmp_path):
    snapshot = host.shadow_service.capture_export_snapshot(host.shadow_session_id)
    payload = save_replacement_state(snapshot.replacement_state, tmp_path, tmp_path)
    assert load_replacement_state(payload, tmp_path) == snapshot.replacement_state
    return payload


@pytest.mark.parametrize("part", [CLOTH, PLAIN])
def test_an_added_import_leaves_what_the_part_has(tmp_path, monkeypatch, part):
    source = _source()
    with _session(tmp_path, monkeypatch, source) as (host, archive):
        before = _shape(host)
        args = _choose(host, archive, tmp_path, part)
        assert _state(host)["pending"]["can_add"] is True
        response = command(host, "replacement_apply", args)
        after = _shape(host)
        assert after[1 - part] == before[1 - part]
        assert after[part][0][:4] == before[part][0] and len(after[part][0]) == 7
        assert after[part][1] == [*before[part][1], (4, 5, 6)]
        rows = response["state"]["replacement"]["parts"]
        assert [row["included"] for row in rows] == [True, True]
        output = shadow_output(host)
        assert _records(output, 1 - part) == _records(source, 1 - part)
        # Only LOD 0 keeps its own mesh; a rebuilt part has the full mesh at every level.
        first = _bindings(source, part)[0]
        assert _bindings(output, part) == [[*first, None, None, None]] * 3
        assert any(first) is (part == CLOTH)
        command(host, "undo")
        assert shadow_output(host) == source and _shape(host) == before
        command(host, "redo")
        assert shadow_output(host) == output and _shape(host) == after


def test_a_second_import_joins_the_first_and_a_replacement_starts_over(tmp_path, monkeypatch):
    source = _source()
    with _session(tmp_path, monkeypatch, source) as (host, archive):
        command(host, "replacement_apply", _choose(host, archive, tmp_path, CLOTH))
        command(host, "replacement_apply", _choose(host, archive, tmp_path, CLOTH, "again.obj"))
        assert len(_shape(host)[CLOTH][0]) == 10
        first = _bindings(source, CLOTH)[0]
        assert _bindings(shadow_output(host), CLOTH) == [[*first, *[None] * 6]] * 3
        payload = _saved(host, tmp_path)
        assert payload["version"] == 21 and payload["parts"][CLOTH]["kept_vertices"] == 4

        args = _choose(host, archive, tmp_path, CLOTH, "replace.obj")
        command(host, "replacement_apply", {**args, "add_to_part": False})
        assert len(_shape(host)[CLOTH][0]) == 3
        assert not any(any(level) for level in _bindings(shadow_output(host), CLOTH))
        assert "kept_vertices" not in _saved(host, tmp_path)["parts"][CLOTH]


def test_an_import_joined_to_a_replaced_part_keeps_its_transferred_cloth(tmp_path, monkeypatch):
    with _editor(tmp_path, monkeypatch, _source()) as (host, args):
        command(host, "replacement_apply", args)
        replaced = _bindings(shadow_output(host), CLOTH)
        archive = {}
        command(host, "replacement_apply", _choose(host, archive, tmp_path, CLOTH))
        assert len(_shape(host)[CLOTH][0]) == 8
        assert _bindings(shadow_output(host), CLOTH) == [[*replaced[0], None, None, None]] * 3


def _delete_first_sheet(host):
    command(host, "topology", {"action": "delete", "params": {}, "selection": {
        "vertices_by_submesh": {"0": [0, 1, 2, 3]}, "edges_by_submesh": {},
        "faces_by_submesh": {}, "source_indices": []}})


@pytest.mark.parametrize("join,added", [("add", 3), ("combine", 5)])
@pytest.mark.parametrize("trim", [False, True])
def test_join_after_reskin_uses_only_the_kept_vertices_for_cloth(tmp_path, join, added, trim):
    with _rigged_return(tmp_path, False, "reskinned", with_plate=True) as (host, source, _):
        if trim:
            # Remove one sheet. The other one keeps its own bindings, though it touched the first.
            _delete_first_sheet(host)
        kept = _shape(host)[CLOTH][0]
        assert len(kept) == (4 if trim else 8)
        before = host.shadow_service.capture_export_snapshot(host.shadow_session_id)
        mask = before.replacement_state.parts[CLOTH].cloth_rest_mask
        assert mask == bytes([1] * 8)
        expected = _bindings(prepare_replacement_output(before).data, CLOTH)[0]
        assert expected == _bindings(source, CLOTH)[0][4 if trim else 0:]
        if join == "add":
            command(host, "replacement_apply", _choose(host, {}, tmp_path, CLOTH))
        else:
            keep, moved = _ids(host)
            command(host, "replacement_combine", {"keep": keep, "part_ids": [moved]})

        snapshot = host.shadow_service.capture_export_snapshot(host.shadow_session_id)
        state = snapshot.replacement_state
        part = state.parts[CLOTH]
        # The part still names the whole import, also what was removed from it.
        assert part.kept_vertices == 8
        assert part.cloth_rest_mask == mask
        own = [row[0][0] for row in part.vertex_sources][:len(kept)] if trim else range(8)
        assert [part.import_positions[vertex] for vertex in own] == kept
        output = shadow_output(host)
        assert _bindings(output, CLOTH) == [[*expected, *[None] * added]] * 2
        payload = _saved(host, tmp_path)
        assert payload["version"] == (24 if trim else 23)
        reopened = load_replacement_state(payload, tmp_path)
        assert prepare_replacement_output(replace(snapshot, replacement_state=reopened)).data == output

        if trim:
            # A mask that is not about the whole import.
            broken = replace(state, parts=(replace(part, cloth_rest_mask=mask[:4]), *state.parts[1:]))
            with pytest.raises(ValueError, match="import placement"):
                prepare_replacement_output(replace(snapshot, replacement_state=broken))
            generation = tmp_path / "broken"
            generation.mkdir()
            with pytest.raises(ValueError, match="cloth transfer"):
                save_replacement_state(broken, tmp_path, generation)
            assert not list(generation.iterdir())

        # A full project reload must also retain the imported sibling's vertex
        # map authority after a topology edit, even when its map is 0, 1, 2...
        host.finish(_request(host, "finish_request", 62))
        service, sid = host.authoritative_service, host.authoritative_session_id
        draft = tmp_path / "draft" / "mesh_layers.json"
        service._session(sid).mesh_layer_project_path = draft
        service.retry_mesh_layer_autosave(sid)
    with ExitStack() as stack:
        service, sid = open_editor(stack, source, "cape.pac", draft)
        restored = service.capture_export_snapshot(sid)
        assert restored.original_data == source and restored.replacement_state == state
        assert service.rebuild_result_from_snapshot(restored)[0].data == output


def test_an_edit_between_two_joins_keeps_cloth_and_rigid_vertices_apart(tmp_path):
    with _rigged_return(tmp_path, False, "reskinned") as (host, source, _):
        # Rigid additions lie directly on the cloth, so a wrong boundary would
        # silently give them valid surface samples.
        sheets = _bindings(source, CLOTH)[0]
        for name in ("first.obj", "second.obj"):
            command(host, "replacement_apply", _choose(host, {}, tmp_path, CLOTH, name, z=0))
        assert _bindings(shadow_output(host), CLOTH) == [[*sheets, *[None] * 6]] * 2
        assert _saved(host, tmp_path)["version"] == 23
        command(host, "undo")
        before = _state_of(host)
        _delete_first_sheet(host)
        assert len(_shape(host)[CLOTH][0]) == 7
        assert _bindings(shadow_output(host), CLOTH) == [[*sheets[4:], *[None] * 3]] * 2
        command(host, "replacement_apply", _choose(host, {}, tmp_path, CLOTH, "third.obj", z=0))
        assert _bindings(shadow_output(host), CLOTH) == [[*sheets[4:], *[None] * 6]] * 2
        assert _saved(host, tmp_path)["version"] == 24
        command(host, "undo")
        command(host, "undo")
        assert _state_of(host).parts[CLOTH] == before.parts[CLOTH]
        assert _bindings(shadow_output(host), CLOTH) == [[*sheets, *[None] * 3]] * 2


def _state_of(host):
    return host.shadow_service.capture_export_snapshot(host.shadow_session_id).replacement_state


#: An edit of the second sheet (faces 2 and 3) and the added triangle (face 4), which lies on both
#: sheets, as: command, action, parameters, and the vertices it adds to the first sheet, the
#: second sheet and the triangle.
JOINED_EDITS = [
    ("topology", "subdivide", {}, (5, 5, 3)),
    ("topology", "refine_smooth", {"smooth_strength": 0.5, "smooth_iterations": 1}, (5, 5, 3)),
    ("topology", "extrude", {"offset": [0.0, 0.0, 0.1]}, (0, 4, 3)),
    ("topology", "inset", {"amount": 0.2}, (0, 4, 3)),
    ("topology", "duplicate", {}, (0, 4, 3)),
    ("topology", "edge_split", {}, None),
    ("mesh_action", "mirror", {"axis": "x"}, (0, 4, 3)),
    ("mesh_action", "uv_transform", {"auto_uv": True}, None),
]


@pytest.mark.parametrize("name,action,params,adds", JOINED_EDITS, ids=[row[1] for row in JOINED_EDITS])
def test_an_edit_of_a_joined_part_leaves_each_vertex_its_cloth(tmp_path, name, action, params, adds):
    with _rigged_return(tmp_path, False, "reskinned") as (host, source, _):
        command(host, "replacement_apply", _choose(host, {}, tmp_path, CLOTH, z=0))
        sheets = _bindings(source, CLOTH)[0]
        command(host, name, {"action": action, "params": params, "selection": {
            "vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {"0": [2, 3, 4]},
            "source_indices": []}})
        output = shadow_output(host)
        found = _bindings(output, CLOTH)
        assert found[1] == found[0]
        # Each sheet has a blend of its own, and the triangle has none.
        blends = [None if binding is None else binding[0] for binding in found[0]]
        first, second = sheets[0][0], sheets[4][0]
        if adds is not None:
            assert found[0][:11] == [*sheets, None, None, None]
            assert tuple(blends[11:].count(blend) for blend in (first, second, None)) == adds
        faces = [{blends[vertex] for vertex in face} for face in _shape(host)[CLOTH][1]]
        assert all(len(face) == 1 for face in faces)
        assert set().union(*faces) == {first, second, None}
        host.finish(_request(host, "finish_request", 63))



def test_combined_parts_free_one_for_another_import(tmp_path, monkeypatch):
    source = _source()
    with _session(tmp_path, monkeypatch, source) as (host, archive):
        before, (keep, moved) = _shape(host), _ids(host)
        response = command(host, "replacement_combine", {"keep": keep, "part_ids": [keep, moved], **archive})
        after = _shape(host)
        assert after[CLOTH][0] == before[CLOTH][0] + before[PLAIN][0]
        assert after[CLOTH][1] == [*before[CLOTH][1],
                                   *(tuple(i + 4 for i in face) for face in before[PLAIN][1])]
        rows = response["state"]["replacement"]["parts"]
        assert [row["included"] for row in rows] == [True, False]
        assert response["state"]["replacement"]["can_fit"] is False
        output = shadow_output(host)
        # The kept part's vertices still move with the cloth, the ones that joined it do not.
        assert _bindings(output, CLOTH) == [[*_bindings(source, CLOTH)[0], *[None] * 4]] * 3
        assert [bytes(record[20:24]) for record in _records(output, CLOTH)[0][4:]] == [
            bytes(record[20:24]) for record in _records(source, PLAIN)[0]]
        payload = _saved(host, tmp_path)
        assert payload["version"] == 21
        for broken in ({"version": 20}, {"parts": [{**payload["parts"][0], "kept_vertices": 99}, payload["parts"][1]]}):
            with pytest.raises(ValueError, match="joined part"):
                load_replacement_state({**copy.deepcopy(payload), **broken}, tmp_path)
        command(host, "undo")
        assert shadow_output(host) == source and _shape(host) == before
        command(host, "redo")
        assert shadow_output(host) == output

        # The part that was emptied takes the next import, with its own material.
        command(host, "replacement_apply", {**_choose(host, archive, tmp_path, PLAIN), "add_to_part": False})
        assert [row["included"] for row in _state(host)["parts"]] == [True, True]
        assert len(_shape(host)[PLAIN][0]) == 3 and _shape(host)[CLOTH] == after[CLOTH]
        assert _state(host)["can_fit"] is True
        final = shadow_output(host)
        assert _records(final, CLOTH) == _records(output, CLOTH)
        host.finish(_request(host, "finish_request", 62))
        snapshot = host.authoritative_service.capture_export_snapshot(host.authoritative_session_id)
        assert host.authoritative_service.rebuild_result_from_snapshot(snapshot)[0].data == final


def test_reset_puts_a_moved_joined_part_back_and_fit_leaves_it_alone(tmp_path, monkeypatch):
    with _session(tmp_path, monkeypatch, _source()) as (host, archive):
        keep, moved = _ids(host)
        command(host, "replacement_combine", {"keep": keep, "part_ids": [moved], **archive})
        joined = _shape(host)
        with pytest.raises(ValueError, match="Move a joined part by hand"):
            command(host, "replacement_fit")
        _apply_position_edit(host)
        assert _shape(host) != joined
        command(host, "replacement_reset")
        assert _shape(host) == joined


def test_joining_refuses_what_it_would_damage(tmp_path, monkeypatch):
    source = _source()
    with _session(tmp_path, monkeypatch, source) as (host, archive):
        cloth, plain = _ids(host)

        def combine(keep, *parts):
            command(host, "replacement_combine", {"keep": keep, "part_ids": list(parts), **archive})

        with pytest.raises(ValueError, match="moves with cloth physics"):
            combine(plain, cloth)
        for wrong in ((cloth, cloth), (cloth,), (cloth, "part-of-another-model"), ("", plain)):
            with pytest.raises(ValueError, match="at least one other part"):
                combine(*wrong)
        assert shadow_output(host) == source

        command(host, "replacement_include", {"part_ids": [plain], "included": False, **archive})
        with pytest.raises(ValueError, match="left out of the mod"):
            combine(cloth, plain)
        args = _choose(host, archive, tmp_path, PLAIN)
        with pytest.raises(ValueError, match="nothing to add to"):
            command(host, "replacement_apply", args)
        command(host, "replacement_cancel")
        command(host, "replacement_include", {"part_ids": [plain], "included": True})
        args = _choose(host, archive, tmp_path, PLAIN)
        for other in ({"materials": "imported"}, {"part_materials": ["existing"]}):
            with pytest.raises(ValueError, match="uses that part's material"):
                command(host, "replacement_apply", {**args, **other})
        with pytest.raises(ValueError, match="enabled or disabled"):
            command(host, "replacement_apply", {**args, "add_to_part": 1})


def test_only_a_pac_outside_hair_tools_joins_parts():
    assert join_refusal("pac", None) == ""
    assert join_refusal("pam", None) == join_refusal("pamlod", None) == JOIN_NEEDS_PAC
    assert join_refusal("pac", object()) == JOIN_NEEDS_NO_HAIR
