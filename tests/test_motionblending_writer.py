"""The `.motionblending` writer: in place, fail closed, and proven on every shipped blend space.

The synthetic tests drive the writer over a fake reflection document (no game bytes are
committed); the `real_game` gate edits and reverts a stored value in each of the 1,699 files the
blend model reads; it refuses the other 6 of the 1,705 (four bear and cube triangulations, a shark
space whose triangles disagree with its examples, and one NPC spear space with unordered phases).
"""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from cdmw.services.motionblending_edit_service import (
    MotionBlendEditError,
    blend_rows,
    edit_motionblending,
    edits_from_data,
)
from tools.placement_studio import motionblending as mb


def _number(name, type_name, offset, data, width):
    return SimpleNamespace(name=name, type_name=type_name, offset=offset, raw=bytes(data[offset:offset + width]))


@pytest.fixture
def fake(monkeypatch):
    """A 16-byte "file": _animationScale f32 at 0, _parameterMinMax f32[2] at 4, a phase u16[2] at 12."""

    state = {"version": 4, "revision": 15}

    def decode_doc(data):
        data = bytes(data)
        root = (_number("_animationScale", "float", 0, data, 4), _number("_parameterMinMax", "float[]", 4, data, 8))
        phase = SimpleNamespace(component_type="MotionPhaseInfo", type_source="stated",
                                numbers=(_number("_phases", "uint16[]", 12, data, 4),))
        return SimpleNamespace(version=state["version"], revision=state["revision"],
                               root_type="ParameterizedMotionSpace", walk_complete=True, walk_note="",
                               root_numbers=root, objects=(phase,))

    def model(data, *, path=""):
        lo, hi = struct.unpack_from("<ff", data, 4)
        a, b = struct.unpack_from("<HH", data, 12)
        if lo > hi:
            raise mb.BlendError("Invalid dimension bounds")
        if a > b:
            raise mb.BlendError("Phase boundaries are not ordered")
        return None

    monkeypatch.setattr(mb, "decode_prefab_binary", decode_doc)
    monkeypatch.setattr(mb, "decode", model)
    data = struct.pack("<fffHH", 1.0, -1.0, 1.0, 0, 30)
    return data, state


def test_stored_values_edit_in_place_and_only_their_bytes_change(fake):
    data, _state = fake
    rows = {(row.owner, row.member, row.element): row.value for row in blend_rows(data, "a.motionblending")}
    assert rows[("<root>", "_animationScale", 0)] == 1.0 and rows[("MotionPhaseInfo", "_phases", 1)] == 30
    result = edit_motionblending(data, "a.motionblending", edits_from_data([
        {"owner": "<root>", "member": "_animationScale", "value": 1.5},
        {"owner": "MotionPhaseInfo", "member": "_phases", "element": 1, "value": 45}]))
    assert struct.unpack_from("<f", result.data, 0)[0] == 1.5 and struct.unpack_from("<H", result.data, 14)[0] == 45
    assert result.data[4:12] == data[4:12] and len(result.data) == len(data)
    assert [change.text for change in result.changes] == [
        "<root>: _animationScale[0] 1.0 -> 1.5", "MotionPhaseInfo 0: _phases[1] 30 -> 45"]


@pytest.mark.parametrize(("edit", "message"), [
    (mb.BlendEdit("<root>", "_animationScale", 0.0), "above 0"),
    (mb.BlendEdit("<root>", "_animationScale", float("inf")), "finite"),
    (mb.BlendEdit("<root>", "_parameterMinMax", 5.0), "dimension bounds"),
    (mb.BlendEdit("MotionPhaseInfo", "_phases", 70000, element=0), "0 to 65535"),
    (mb.BlendEdit("MotionPhaseInfo", "_phases", 40, element=0), "not ordered"),
    (mb.BlendEdit("<root>", "_isLoopMotionBlending", True), "stores no"),
    (mb.BlendEdit("<root>", "_parameters", 1.0), "not an editable"),
])
def test_bad_edits_are_refused_and_nothing_is_written(fake, edit, message):
    data, _state = fake
    with pytest.raises(MotionBlendEditError, match=message):
        edit_motionblending(data, "a.motionblending", [edit])


def test_an_unknown_container_and_a_wrong_path_are_refused(fake):
    data, state = fake
    state["revision"] = 16
    with pytest.raises(MotionBlendEditError, match="revision 16"):
        blend_rows(data, "a.motionblending")
    state["revision"] = 15
    with pytest.raises(MotionBlendEditError, match="not a .motionblending"):
        edit_motionblending(data, "a.paac", [mb.BlendEdit("<root>", "_animationScale", 2.0)])
    with pytest.raises(MotionBlendEditError, match="No blend space value"):
        edit_motionblending(data, "a.motionblending", [])


@pytest.mark.real_game
def test_every_shipped_blend_space_edits_and_reverts_in_place():
    from cdmw.core.archive_extraction import read_archive_entry_data
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    seen = edited = refused_model = no_field = 0
    members = set()
    for _package, entry in corpus._iter_archive_entries(corpus.game_root()):
        path = corpus.normalize_game_path(entry.path)
        if not path.endswith(".motionblending"):
            continue
        data = read_archive_entry_data(entry)[0]
        seen += 1
        try:
            mb.decode(data, path=path)
        except mb.BlendError:
            refused_model += 1  # the writer refuses what the model cannot read
            with pytest.raises(mb.BlendError):
                mb.apply_blend_edits(data, [], path=path)
            continue
        assert mb.apply_blend_edits(data, [], path=path) == data
        for field in mb.blend_fields(data):
            if field.member == "_parameterMinMax":
                new = field.value - 0.5 if field.element % 2 == 0 else field.value + 0.5  # widen: stays ordered
            elif field.code == "?":
                new = not field.value
            elif field.code == "H":
                if field.member == "_phases":
                    continue  # ordering depends on the neighbours
                new = field.value + 1 if field.value < 0xFFFF else field.value - 1
            else:
                new = field.value * 1.5 + 0.25
            edit = mb.BlendEdit(field.owner, field.member, new, field.index, field.element)
            out = mb.apply_blend_edits(data, [edit], path=path)
            diff = [i for i, (a, b) in enumerate(zip(data, out)) if a != b]
            width = struct.calcsize("<" + field.code)
            assert diff and all(field.offset <= i < field.offset + width for i in diff), (path, field)
            back = mb.apply_blend_edits(out, [mb.BlendEdit(field.owner, field.member, field.value, field.index,
                                                           field.element)], path=path)
            assert back == data, (path, field)
            edited += 1
            members.add(field.member)
            break  # one field per file keeps the sweep quick
        else:
            no_field += 1  # nothing editable but _phases
    print(f"motionblending gate: {seen} files, {edited} edited and reverted, {refused_model} refused by the "
          f"model, {no_field} with no editable field but _phases")
    assert edited + refused_model + no_field == seen
    # Game 2.05 + dlc_01, 2026-11-25: 1,705 files, 1,699 edited and reverted, 6 refused by the model.
    assert seen >= 1705 and edited >= 1699 and refused_model <= 6
    assert {"_parameterMinMax"} <= members
