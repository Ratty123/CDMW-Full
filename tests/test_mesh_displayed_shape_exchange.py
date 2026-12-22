"""A character model leaves CDMW in the shape it is displayed in and comes back to the right place.

A character PAC is stored on its skeleton's bind pose and displayed through a
PABC appearance. Exports hold the displayed shape, so every way back in has to
know which of the two shapes a file is in.
"""

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from cdmw.domain.mesh.skin_policy import SkinningChoice
from cdmw.modding.mesh_glb_assets import skeleton_skin
from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar
from cdmw.modding.mesh_neutral_appearance import NeutralMeshAppearance, displayed_skeleton
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.modding.mesh_skinning import pack_pac_skin_weights
from cdmw.modding.scene_importer import import_scene_mesh_with_report
from cdmw.modding.skeleton_parser import Bone, Skeleton
from cdmw.services.mesh_replacement_import import (
    compose_import, initial_replacement_state, mesh_with_part_ids, prepare_import,
)
from cdmw.services.mesh_replacement_output import prepare_replacement_output
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from cdmw.services.mesh_service import MeshService
from cdmw.services.mesh_skinning_preflight import preflight_imported_skin
from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette
from tests.test_mesh_rust_authoring_exact_output import _request
from tests.test_static_mesh_replacer_preview import _minimal_two_part_pac_original

PATH = "character/model/armor/target.pac"
#: palette slot -> skeleton bone, deliberately not the identity
ORDER = (7, 5, 2, 0, 1, 3, 4, 6)
IDENTITY = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
JOINTS = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 0, 1), (0, 1, 1), (2, 1, 1), (-1, 0, 0), (-1, 1, 0)]
PARENTS = [-1, 0, 1, 0, 3, 4, 0, 6]


def _moved(angle, offset):
    c, s = np.cos(angle), np.sin(angle)
    return (c, s, 0., 0., -s, c, 0., 0., 0., 0., 1., 0., *offset, 1.)


@pytest.fixture
def character():
    """A two-part rigged PAC, its bind-pose skeleton and the shape it is displayed in."""
    bones = []
    for index, (joint, parent) in enumerate(zip(JOINTS, PARENTS)):
        bind = (*IDENTITY[:12], *map(float, joint), 1.)
        bones.append(Bone(index=index, name=f"bone{index}", name_hash=0x12340000 + index, parent_index=parent,
                          position=tuple(map(float, joint)), bind_matrix=bind))
    skeleton = Skeleton(path="character/model/target.pab", bones=bones, bone_count=len(bones))
    data = bytearray(_with_resolvable_bone_palette(
        _minimal_two_part_pac_original()[0], tuple(bones[index].name_hash for index in ORDER)))
    parsed = parse_mesh(bytes(data), PATH)
    for level in parsed.lod_levels or [parsed.submeshes]:
        for part in level:
            for (_x, y, z), offset in zip(part.vertices, part.source_vertex_offsets):
                # Slots 5 and 0 are bones 3 and 7, blended by place so the Parts agree where they meet.
                record = data[offset:offset + 40]
                record[39] = 63
                pack_pac_skin_weights(record, (5, 0), (1 - .5 * y - .2 * z, .5 * y + .2 * z), context="test vertex")
                data[offset:offset + 40] = record
    matrices = [_moved(.05 * index, (.03 * index, -.02 * index, .01)) for index in range(8)]
    appearance = NeutralMeshAppearance("character/target.pabc", ORDER, tuple(matrices))
    return SimpleNamespace(data=bytes(data), skeleton=skeleton, appearance=appearance,
                           bind=parse_mesh(bytes(data), PATH))


@pytest.fixture
def opened(character):
    """The character open in the Mesh Editor service."""
    service = MeshService()
    mesh = parse_mesh(character.data, PATH)
    mesh._cdmw_original_data = character.data
    mesh._cdmw_mesh_asset_inferred_bone_count = 8
    mesh._cdmw_no_op_roundtrip_report = {"result": "PASS", "byte_identical": True, "unexpected_differences": 0}
    sid = service.open_edit_session(mesh, mode="edit").session_id
    service.attach_skeleton(sid, character.skeleton, source_path=character.skeleton.path)
    try:
        yield SimpleNamespace(service=service, sid=sid)
    finally:
        service.close_edit_session(sid, force_without_saving=True)


def _exported(character, folder, *, displayed):
    mesh = parse_mesh(character.data, PATH)
    if displayed:
        mesh = character.appearance.to_neutral(mesh)
        mesh._cdmw_neutral_appearance = character.appearance
    return Path(export_glb(mesh, folder, "model", skeleton=character.skeleton, bone_palette=ORDER)[0])


def _read(path):
    return import_scene_mesh_with_report(path).mesh


def _rest_matrices(skin):
    """Each joint's inverse rest matrix by bone name; a file lists joints in palette order."""
    names = [skin["nodes"][node]["name"] for node in skin["joints"]]
    return np.asarray([matrix for _name, matrix in sorted(zip(names, skin["inverse_bind_matrices"]))], dtype=float)


def _points(mesh):
    return np.concatenate([np.asarray(part.vertices, dtype=float) for part in mesh.submeshes])


def test_displayed_rig_rests_where_the_appearance_puts_each_bone(character):
    posed = displayed_skeleton(character.skeleton, character.appearance)
    for bone, source, matrix in zip(posed.bones, character.skeleton.bones, character.appearance.skin_matrices):
        wanted = np.asarray((*source.bind_matrix[12:15], 1.)) @ np.asarray(matrix).reshape(4, 4)
        assert bone.bind_matrix[12:15] == pytest.approx(wanted[:3])
        both = np.asarray(bone.bind_matrix).reshape(4, 4) @ np.asarray(bone.inv_bind_matrix).reshape(4, 4)
        np.testing.assert_allclose(both, np.eye(4), atol=1e-9)
    assert character.skeleton.bones[5].bind_matrix[12:15] == (2., 1., 1.), "the shared skeleton stays in the bind pose"
    assert displayed_skeleton(character.skeleton, None) is character.skeleton


@pytest.mark.parametrize("displayed", [False, True])
def test_glb_companion_names_the_pose_and_the_rig_matches_the_geometry(character, tmp_path, displayed):
    path = _exported(character, tmp_path, displayed=displayed)
    companion = json.loads(Path(f"{path}.meta.json").read_text(encoding="utf-8"))
    assert companion["interchange_rig_pose"] == ("displayed" if displayed else "bind")
    skin = _read(path).submeshes[0].interchange_skin
    expected = skeleton_skin(displayed_skeleton(character.skeleton, character.appearance)
                             if displayed else character.skeleton)
    np.testing.assert_allclose(_rest_matrices(skin), _rest_matrices(expected), atol=1e-5)


@pytest.mark.parametrize("companion", [True, False])
@pytest.mark.parametrize("policy", ["preserve", "transfer"])
@pytest.mark.parametrize("session_displayed", [True, False])
@pytest.mark.parametrize("file_displayed", [True, False])
def test_import_replacement_puts_either_shape_back_in_place(
        character, opened, tmp_path, file_displayed, session_displayed, policy, companion):
    path = _exported(character, tmp_path, displayed=file_displayed)
    if not companion:
        Path(f"{path}.meta.json").unlink()
    snapshot = opened.service.capture_export_snapshot(opened.sid)
    state = replace(initial_replacement_state(snapshot), neutral_appearance=character.appearance,
                    neutral_coordinates=session_displayed)
    mesh = mesh_with_part_ids(snapshot, state)
    if session_displayed:
        mesh = character.appearance.to_neutral(mesh)
    snapshot = replace(snapshot, mesh=mesh, replacement_state=state)
    composed, state = compose_import(prepare_import(snapshot, path), state_targets(state), skin_policy=policy)
    np.testing.assert_allclose(_points(composed), _points(mesh), atol=2e-4)
    output = parse_mesh(prepare_replacement_output(replace(snapshot, mesh=composed, replacement_state=state)).data, PATH)
    np.testing.assert_allclose(_points(output), _points(character.bind), atol=2e-3)


def state_targets(state):
    return tuple(part.part_id for part in state.parts)


@pytest.mark.parametrize("policy", ["preserve", "transfer"])
@pytest.mark.parametrize("displayed", [True, False])
def test_new_item_stores_either_shape_in_the_bind_pose(character, tmp_path, displayed, policy):
    mesh = _read(_exported(character, tmp_path, displayed=displayed))
    choices = tuple(SkinningChoice(index, policy) for index in range(len(mesh.submeshes)))
    mapped, _reports = preflight_imported_skin(mesh, character.data, character.skeleton, PATH,
                                               choices=choices, appearance=character.appearance)
    np.testing.assert_allclose(_points(mapped), _points(character.bind), atol=2e-3)
    shown = character.appearance.to_neutral(mapped)
    np.testing.assert_allclose(_points(shown), _points(character.appearance.to_neutral(character.bind)), atol=2e-3)


def test_glb_from_an_older_version_gets_its_rig_moved_to_the_shape_it_holds(character, tmp_path):
    """Before the rig followed the shape, a displayed export kept bind-pose bones."""
    current = _exported(character, tmp_path, displayed=True)
    mesh = character.appearance.to_neutral(parse_mesh(character.data, PATH))
    old = Path(export_glb(mesh, tmp_path / "old", "model", skeleton=character.skeleton, bone_palette=ORDER)[0])
    companion = Path(f"{old}.meta.json")
    payload = json.loads(companion.read_text(encoding="utf-8"))
    del payload["interchange_rig_pose"]
    payload["neutral_appearance"] = json.loads(
        Path(f"{current}.meta.json").read_text(encoding="utf-8"))["neutral_appearance"]
    companion.write_text(json.dumps(payload), encoding="utf-8")
    skin = import_glb_with_sidecar(old).submeshes[0].interchange_skin
    expected = skeleton_skin(displayed_skeleton(character.skeleton, character.appearance))
    np.testing.assert_allclose(_rest_matrices(skin), _rest_matrices(expected), atol=1e-5)


# -- the open Mesh Editor session ------------------------------------------------------

@pytest.fixture
def displayed_session(character, opened, tmp_path):
    """The character open in the Rust editor, in the shape it is displayed in."""
    opened.service._session(opened.sid).neutral_appearance = character.appearance
    host = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=opened.service, active_session_id=opened.sid), tmp_path / "rust", process_generation=1)
    calls = iter(range(1, 100))

    def run(command, **arguments):
        message = _request(host, "command_request", next(calls))
        message.update(command=command, arguments=arguments)
        return host.run_command(message)

    def working():
        return host.shadow_service.working_mesh(host.shadow_session_id)

    def finished():
        host.finish(_request(host, "finish_request", next(calls)))
        snapshot = opened.service.capture_export_snapshot(opened.sid)
        return opened.service.rebuild_result_from_snapshot(snapshot)[0].data

    try:
        yield SimpleNamespace(host=host, run=run, working=working, finished=finished)
    finally:
        if not host.closed:
            host.cancel()


@pytest.mark.parametrize("format_name", ["glb", "obj"])
def test_open_package_returns_the_editors_own_export_unchanged(character, displayed_session, tmp_path, format_name):
    path = tmp_path / "out" / f"edited.{format_name}"
    displayed_session.run("export_mesh", format=format_name, path=str(path))
    assert json.loads(Path(f"{path}.meta.json").read_text(encoding="utf-8")).get("neutral_appearance")
    before = _points(displayed_session.working())
    displayed_session.run("import_editable_package", path=str(path))
    np.testing.assert_allclose(_points(displayed_session.working()), before, atol=1e-5)
    np.testing.assert_allclose(_points(parse_mesh(displayed_session.finished(), PATH)), _points(character.bind), atol=2e-3)


def test_open_package_shows_a_bind_pose_file_in_the_displayed_shape(character, displayed_session, tmp_path):
    path = _exported(character, tmp_path / "bind", displayed=False)
    before = _points(displayed_session.working())
    displayed_session.run("import_editable_package", path=str(path))
    np.testing.assert_allclose(_points(displayed_session.working()), before, atol=1e-5)


def test_open_package_keeps_a_move_made_on_the_displayed_shape(character, displayed_session, tmp_path):
    path = tmp_path / "out" / "edited.obj"
    displayed_session.run("export_mesh", format="obj", path=str(path))
    before = _points(displayed_session.working())
    lines = path.read_text(encoding="utf-8").splitlines()
    first = next(index for index, line in enumerate(lines) if line.startswith("v "))
    x, y, z = map(float, lines[first].split()[1:4])
    lines[first] = f"v {x + .05:.6f} {y:.6f} {z:.6f}"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    displayed_session.run("import_editable_package", path=str(path))
    wanted = before.copy()
    wanted[0, 0] += .05
    np.testing.assert_allclose(_points(displayed_session.working()), wanted, atol=1e-5)
    shown = character.appearance.to_neutral(parse_mesh(displayed_session.finished(), PATH))
    np.testing.assert_allclose(_points(shown), wanted, atol=2e-3)
