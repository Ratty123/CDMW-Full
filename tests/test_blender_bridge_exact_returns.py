"""Exercise exact PAC and texture output through the bridge's real review and history path."""

import hashlib
import struct
import zlib
from contextlib import contextmanager

import pytest
from PIL import Image

from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify, protocol
from cdmw.domain.mesh.operations import MeshEditOperation
from cdmw.modding.mesh_parser import ParsedMesh, parse_pac
from cdmw.services.blender_bridge.controller import BlenderBridgeController
from cdmw.services.blender_bridge.returns import copy_edited_channels
from tests.blender_bridge_helpers import FakeBlender, move_glb_vertex
from tests.test_blender_bridge_link import fake_blender_exe, run
from tests.test_mesh_interchange_identity import _quad
from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit, _open_exact_session


@contextmanager
def _bridge(tmp_path, *, prior_edit=False, include_textures=True, include_rig=True):
    """Use CDMW's real exact PAC editor and its ordinary bridge command path."""
    _, service, session = _open_exact_session(tmp_path / "session", resolved_rig=True)
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    try:
        session.blender_bridge = controller
        if prior_edit:
            _apply_position_edit(session)
        run(session, "blender_bridge_edit", {
            "_blender": fake_blender_exe(tmp_path), "include_textures": include_textures, "include_rig": include_rig,
            "include_poses": include_rig, "material_preview": include_textures,
        })
        peer = FakeBlender(controller.link.root, controller.link.link_id)
        peer.hello()
        controller.poll()
        peer.receive()
        assert peer.package["send_options"]["include_textures"] == include_textures
        assert peer.package["send_options"]["include_rig"] == include_rig
        yield session, controller, peer
    finally:
        controller.close()
        if not session.closed:
            session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def _review_apply(session, controller, peer, **options):
    controller.poll()
    result = run(session, "blender_bridge_review")["result"]
    assert result["outcome"] == "review"
    review = result["blender_bridge"]["review"]
    run(session, "blender_bridge_apply", {"token": review["token"], **options})
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied"
    return review


def _accessor_location(doc, ident):
    accessor = doc["accessors"][ident]
    view = doc["bufferViews"][accessor["bufferView"]]
    return accessor, view, view.get("byteOffset", 0) + accessor.get("byteOffset", 0)


def _swap_vertex_storage(data):
    """Swap rows 0 and 1 across every attribute, then remap all triangle indices."""
    doc, raw = glb_verify.parse_glb(data)
    edited = bytearray(raw)
    primitive = doc["meshes"][0]["primitives"][0]
    for ident in set(primitive["attributes"].values()):
        acc, view, at = _accessor_location(doc, ident)
        assert acc["count"] == 4 and not view.get("byteStride")
        width = view["byteLength"] // acc["count"]
        edited[at:at + width] = raw[at + width:at + 2 * width]
        edited[at + width:at + 2 * width] = raw[at:at + width]
    acc, _, at = _accessor_location(doc, primitive["indices"])
    fmt = {5121: "<B", 5123: "<H", 5125: "<I"}[acc["componentType"]]
    for i in range(acc["count"]):
        offset = at + i * struct.calcsize(fmt)
        old = struct.unpack_from(fmt, raw, offset)[0]
        struct.pack_into(fmt, edited, offset, {0: 1, 1: 0}.get(old, old))
    result = glb_verify.pack_glb_chunks(doc, bytes(edited))
    assert glb_verify.part_tables(result) == glb_verify.part_tables(data)
    return result


@pytest.mark.parametrize("full", [True, False], ids=["full", "mesh-only"])
@pytest.mark.parametrize("move", [False, True])
def test_review_and_pac_write_use_vertex_ids_when_blender_reorders_rows(tmp_path, full, move):
    with _bridge(tmp_path, include_textures=full, include_rig=full) as (session, controller, peer):
        shadow, sid = session.shadow_service, session.shadow_session_id
        before = shadow.working_mesh(sid, clone=True).submeshes[0]
        data = peer.original_glb()
        if move:
            data = move_glb_vertex(data, peer.package["parts"][0]["mesh"], 0, (0.125, 0.0, 0.0))
        peer.send_glb(_swap_vertex_storage(data))
        review = _review_apply(session, controller, peer)
        assert shadow.validate_export(sid).ok
        rebuilt, _ = shadow.rebuild_result_from_snapshot(shadow.capture_export_snapshot(sid))
        final = parse_pac(rebuilt.data, "check.pac").submeshes[0]
        assert final.faces == before.faces
        assert final.vertices[1:] == before.vertices[1:]
        assert final.vertices[0] == pytest.approx((0.125 if move else 0.0, 0.0, 0.0), abs=2e-5)
        assert final.bone_indices == before.bone_indices
        assert final.bone_weights == before.bone_weights
        assert review["parts"][0]["moved"] == int(move)
        assert review["parts"][0]["largest_move"] == (0.125 if move else 0.0)
        assert review["parts"][0]["weights"] == 0


@pytest.mark.parametrize(("prior", "textures", "rig"), [
    pytest.param(False, False, False, id="mesh-only-fresh"),
    pytest.param(True, True, True, id="full-after-move"),
    pytest.param(True, False, False, id="mesh-only-after-move"),
    pytest.param(True, True, False, id="mesh-and-textures-after-move"),
    pytest.param(True, False, True, id="mesh-and-rig-after-move"),
])
def test_selective_bridge_preserves_reviewed_uv_after_local_position_edit(tmp_path, prior, textures, rig):
    with _bridge(tmp_path, prior_edit=prior, include_textures=textures, include_rig=rig) as (session, controller, peer):
        shadow, sid = session.shadow_service, session.shadow_session_id
        before = shadow.working_mesh(sid, clone=True).submeshes[0]
        doc, raw = glb_verify.parse_glb(peer.original_glb())
        attrs = doc["meshes"][0]["primitives"][0]["attributes"]
        acc, _, at = _accessor_location(doc, attrs["TEXCOORD_0"])
        edited = bytearray(raw)
        x = struct.unpack_from("<f", raw, at)[0] + 0.125
        struct.pack_into("<f", edited, at, x)
        if "max" in acc:
            acc["max"][0] = max(acc["max"][0], x)
        peer.send_glb(glb_verify.pack_glb_chunks(doc, bytes(edited)))
        review = _review_apply(session, controller, peer)
        assert review["parts"][0]["uv0"] == 1
        assert shadow.validate_export(sid).ok
        accepted = shadow.working_mesh(sid).submeshes[0]
        assert accepted.vertices == before.vertices
        assert accepted.uvs[0][0] == pytest.approx(before.uvs[0][0] + 0.125)
        run(session, "undo")
        assert shadow.working_mesh(sid).submeshes[0].uvs == before.uvs
        run(session, "redo")
        assert shadow.working_mesh(sid).submeshes[0].uvs == accepted.uvs
        rebuilt, report = shadow.rebuild_result_from_snapshot(shadow.capture_export_snapshot(sid))
        assert "uv0" in report.changed_channels
        written = parse_pac(rebuilt.data, "check.pac").submeshes[0]
        assert written.uvs == accepted.uvs
        assert written.vertices[0] == pytest.approx(before.vertices[0], abs=2e-5)
        assert written.bone_indices == before.bone_indices
        assert written.bone_weights == before.bone_weights


@pytest.mark.parametrize("omit_weights", [True, False])
def test_selective_merge_keeps_only_copied_operations_and_maps_them_to_source_part_and_lod(omit_weights):
    working = ParsedMesh(submeshes=[_quad("collar"), _quad("belt"), _quad("shirt")])
    edited = ParsedMesh(submeshes=[_quad("shirt"), _quad("collar")])
    previous = MeshEditOperation("replace_positions_same_count", submesh_index=0, vertex_count=4)
    working._cdmw_edit_operations = (previous.to_dict(),)
    edited._cdmw_edit_operations = (
        MeshEditOperation("replace_uv0_same_count", submesh_index=0, vertex_count=4).to_dict(),
        MeshEditOperation("replace_uv0_same_count", submesh_index=1, vertex_count=4).to_dict(),
        MeshEditOperation("replace_normals_same_count", submesh_index=0, vertex_count=4).to_dict(),
        MeshEditOperation("replace_skin_weights_same_count", submesh_index=0, vertex_count=4,
                          metadata={"palette_size": 2}).to_dict(),
    )
    for part in edited.submeshes:
        part.uvs[0] = (0.25, 0.125)
        part.bone_indices = [(1, 0, 0, 0)] * 4
        part.bone_weights = [(255, 0, 0, 0)] * 4
    package_rows = [
        {"part_index": 0, "source_part_index": 2, "weights_omitted": omit_weights},
        {"part_index": 1, "source_part_index": 0},
    ]
    merged = copy_edited_channels(working, edited, {0}, package_rows=package_rows, lod_index=1)

    assert merged.submeshes[0].uvs == working.submeshes[0].uvs
    assert merged.submeshes[2].uvs == edited.submeshes[0].uvs != working.submeshes[2].uvs
    expected_skin = working.submeshes[2] if omit_weights else edited.submeshes[0]
    assert merged.submeshes[2].bone_indices == expected_skin.bone_indices
    assert merged.submeshes[2].bone_weights == expected_skin.bone_weights
    expected = [previous.to_dict(), dict(edited._cdmw_edit_operations[0], submesh_index=2, lod_index=1)]
    if not omit_weights:
        expected.append(dict(edited._cdmw_edit_operations[3], submesh_index=2, lod_index=1))
    assert merged._cdmw_edit_operations == tuple(expected)
    assert working._cdmw_edit_operations == (previous.to_dict(),)


@pytest.mark.parametrize(("returned_size", "alpha"), [(1024, 0), (512, 0), (512, 1)])
def test_resizing_normal_map_preserves_independent_channels(tmp_path, returned_size, alpha):
    from cdmw.ui.mesh_editor.live_texture_updates import rgba8_dds_bytes
    from cdmw.ui.mesh_editor.textures_panel import TexturePartGroup, TextureRow

    with _bridge(tmp_path) as (session, controller, peer):
        source = tmp_path / "original.dds"
        source.write_bytes(rgba8_dds_bytes(1024, 1024, bytes((128, 128, 255, 0)) * (1024 ** 2)))
        sha = hashlib.sha256(source.read_bytes()).hexdigest()
        row = TextureRow("coat", "normal", "character/coat_n.dds", str(source), source_sha256=sha)
        context = "document", {0: TexturePartGroup(0, "Panel", "coat.pac", (row,))}, {}
        folder = peer.root / "returns" / "paint"
        folder.mkdir(parents=True)
        glb, png = folder / "asset.glb", folder / "normal.png"
        glb.write_bytes(peer.original_glb())
        color = (128, 168, 249, alpha)
        Image.new("RGBA", (returned_size, returned_size), color).save(png)
        files = [protocol.file_ref(peer.root, glb, role="asset", asset_id="asset"),
                 protocol.file_ref(peer.root, png, role="texture", texture_role="normal",
                                   normal_space="directx", asset_id="asset", part_index=0)]
        peer.mailbox.send("return_ready", {"route": "edit", "files": files, "generation": peer.generation,
                                           "include_textures": True})
        review = _review_apply(session, controller, peer, _texture_context=context)
        assert review["textures"] == [{"part_index": 0, "role": "normal"}]
        state = session.shadow_service._session(session.shadow_session_id)
        direction, (change,) = state.pending_bridge_textures
        assert direction == "apply"
        pixels = zlib.decompress(change.after)
        assert len(pixels) == 1024 * 1024 * 4
        assert tuple(pixels[:4]) == color
        assert pixels == bytes(color) * (1024 ** 2)
        run(session, "undo")
        direction, (restored,) = state.pending_bridge_textures
        assert direction == "undo"
        assert zlib.decompress(restored.before) == bytes((128, 128, 255, 0)) * (1024 ** 2)
        run(session, "redo")
        direction, (reapplied,) = state.pending_bridge_textures
        assert direction == "redo"
        assert zlib.decompress(reapplied.after) == pixels
