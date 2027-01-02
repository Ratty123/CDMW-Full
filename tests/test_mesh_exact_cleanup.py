"""Exact PAC cleanup preserves original records through the real native writer."""

import struct
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cdmw.domain.mesh.authoring_capability import action_authoring_capability
from cdmw.domain.mesh.topology import validate_topology_operation_history
from cdmw.modding.mesh_pac_topology_builder import (
    _section_payloads,
    build_pac_topology_rebuild,
    protected_byte_mask,
    topology_rebuild_blockers,
)
from cdmw.modding.mesh_parser import parse_pac
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession, RustMeshValidationError
from cdmw.services.mesh_service import MeshService
from tests.test_mesh_pac_topology_serializer import _pac_fixture
from tests.test_mesh_rust_authoring_exact_output import _candidate_reference, _request


def _duplicate_pac(*, matching_lods=False):
    data = bytearray(_pac_fixture(skinned=True, lower_matches_lod0=matching_lods))
    part = parse_pac(data).submeshes[0]
    # First triangle collapses; the surviving triangle must keep face origin 1.
    first, duplicate = part.source_vertex_offsets[:2]
    data[duplicate:duplicate + 6] = data[first:first + 6]
    if matching_lods:
        payloads, sections, lod_count, _metadata, _section = _section_payloads(bytes(data))
        for section in sections:
            if 0 < section["index"] < lod_count:
                data[section["offset"]:section["offset"] + section["size"]] = payloads[lod_count]
    return bytes(data)


@pytest.fixture
def exact_cleanup_session(tmp_path, request):
    source = _duplicate_pac(matching_lods=bool(getattr(request, "param", False)))
    service = MeshService()
    mesh = service.load_mesh_bytes(source, "owned-exact-cleanup.pac", run_roundtrip=True)
    mesh._cdmw_mesh_asset_inferred_bone_count = 8
    view = service.open_edit_session(mesh, session_id="exact-cleanup", mode="edit", load_layer_project=False)
    session = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=service, active_session_id=view.session_id),
        tmp_path / "session", process_generation=23)
    try:
        yield source, service, session
    finally:
        if not session.closed:
            session.cancel()
        service.close_edit_session(view.session_id, force_without_saving=True)


def _command(session, request_id, command, **arguments):
    request = _request(session, "command_request", request_id)
    request.update(command=command, arguments=arguments)
    return session.run_command(request)


def _cleanup(session, request_id=1, *, threshold=0.00001):
    return _command(session, request_id, "mesh_action", action="remove_doubles",
                    selection={"vertices_by_submesh": {"0": [0, 1]},
                               "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": []},
                    params={"threshold": threshold})


def _move_then_cleanup(session):
    request = _request(session, "transaction_request", 2)
    request.update(
        label="Move",
        candidate=_candidate_reference(session, request_id=2, first_x=0.125),
    )
    session.apply_candidate(request)
    _cleanup(session, 3, threshold=0.13)


@pytest.mark.parametrize("finish_between", [False, True])
@pytest.mark.parametrize("first", ["split", "edge_split", "subdivide"])
@pytest.mark.parametrize("exact_cleanup_session", [True], indirect=True)
def test_split_then_remove_doubles_then_a_stroke_can_finish(exact_cleanup_session, first, finish_between, tmp_path):
    source, service, session = exact_cleanup_session
    owner, passes = session.authoritative_session_id, [session]
    faces = {"vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {"0": [0]}, "source_indices": []}
    try:
        _command(session, 1, "topology", action=first, params={}, selection=faces)
        if finish_between:
            session.finish(_request(session, "finish_request", 2))
            session = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=owner),
                                                      tmp_path / "second", process_generation=24)
            passes.append(session)
        _command(session, 3, "mesh_action", action="remove_doubles", params={"threshold": 0.0005},
                 selection={**faces, "faces_by_submesh": {}, "source_indices": [0]})
        before = session.shadow_service.working_mesh(session.shadow_session_id, clone=True).submeshes[0].vertices[0][0]
        stroke = _request(session, "transaction_request", 4)
        stroke.update(candidate=_candidate_reference(session, request_id=4, first_x=before + 0.125), label="Move")
        session.apply_candidate(stroke)

        assert session.finish(_request(session, "finish_request", 5))["exact_output_validation"]["status"] == "passed"
        part = service.working_mesh(owner, clone=True).submeshes[0]
        rebuilt, _report = service.rebuild_result_from_snapshot(service.capture_export_snapshot(owner))
        written = parse_pac(rebuilt.data).submeshes[0]
        assert part.vertices[0][0] == pytest.approx(before + 0.125)
        assert (len(written.vertices), len(written.faces)) == (len(part.vertices), len(part.faces))
        assert service._session(owner).original_data == source
    finally:
        for opened in passes:
            if not opened.closed:
                opened.cancel()


@pytest.mark.parametrize("output_policy", ["exact_game_asset", "free_edit_rebuild"])
@pytest.mark.parametrize("exact_cleanup_session", [True], indirect=True)
def test_move_then_remove_doubles_can_finish_with_original_skin_rows(
    exact_cleanup_session, output_policy, tmp_path,
):
    source, service, session = exact_cleanup_session
    if output_policy == "free_edit_rebuild":
        _command(session, 1, "configure_output_policy", policy=output_policy,
                 destination=str(tmp_path / "output"))
    _move_then_cleanup(session)

    result = session.finish(_request(session, "finish_request", 4))

    evidence = "exact_output_validation" if output_policy == "exact_game_asset" else "free_edit_output_validation"
    assert result[evidence]["status"] == "passed"
    assert result[evidence]["fallback_used"] is False
    accepted = service.working_mesh(session.authoritative_session_id, clone=True)
    part = accepted.submeshes[0]
    assert len(part.vertices) == 3
    assert len(part.faces) == 1
    assert part.vertices[0][0] == pytest.approx(0.0625)
    original = parse_pac(source).submeshes[0]
    for row, origin in enumerate(part.topology_provenance.vertex_origins):
        assert part.bone_indices[row] == original.bone_indices[origin.direct_parent]
        assert part.bone_weights[row] == original.bone_weights[origin.direct_parent]
    assert service._session(session.authoritative_session_id).original_data == source


@pytest.mark.parametrize("damage", ["weights", "indices"])
def test_move_then_remove_doubles_still_rejects_skin_changes(exact_cleanup_session, damage):
    # Exact output only: a Free Edit package holds no weights (test_mesh_skinned_cleanup_finish).
    source, service, session = exact_cleanup_session
    _move_then_cleanup(session)
    original_prepare = service.prepare_working_mesh_replacement

    def prepare_with_changed_skin(session_id, candidate, **kwargs):
        # Tamper with the candidate at Finish's admission boundary; the native
        # shadow remains authoritative until this proposed replacement validates.
        part = candidate.submeshes[0]
        if damage == "weights":
            part.bone_weights[0] = (0.25, 0.75)
        else:
            part.bone_indices[0] = (2, 7)
        return original_prepare(session_id, candidate, **kwargs)

    with (
        patch.object(service, "prepare_working_mesh_replacement", side_effect=prepare_with_changed_skin),
        pytest.raises(RustMeshValidationError, match="Bone indices and weights must match"),
    ):
        session.finish(_request(session, "finish_request", 4))

    assert service.session_view(session.authoritative_session_id).revision == 0
    assert service._session(session.authoritative_session_id).original_data == source
    assert not session.closed


@pytest.mark.parametrize("mesh_format,lod,authorable", [
    ("pac", 0, True), ("pam", 0, False), ("pamlod", 0, False), ("pac", 1, False),
])
def test_exact_cleanup_is_only_advertised_for_pac_lod0(mesh_format, lod, authorable):
    capability = action_authoring_capability("remove_doubles", mesh_format=mesh_format, lod_index=lod)
    assert capability.authorable is authorable


@pytest.mark.parametrize("exact_cleanup_session", [False, True], indirect=True)
def test_exact_cleanup_keeps_native_history_original_faces_and_protected_records(exact_cleanup_session, tmp_path):
    source, service, session = exact_cleanup_session
    _cleanup(session)
    mesh = session.shadow_service.working_mesh(session.shadow_session_id, clone=True)
    part = mesh.submeshes[0]
    provenance = part.topology_provenance
    assert provenance is not None
    assert provenance.face_origins == (1,)
    assert tuple(origin.direct_parent for origin in provenance.vertex_origins) == (0, 2, 3)
    operations = session.shadow_service._session(session.shadow_session_id).edit_operations
    assert operations[-1].operation == "remove_doubles_topology"
    assert validate_topology_operation_history(operations) == ()
    _command(session, 2, "undo")
    assert len(session.shadow_service.working_mesh(session.shadow_session_id, clone=False).submeshes[0].vertices) == 4
    _command(session, 3, "redo")
    assert session.shadow_service.working_mesh(session.shadow_session_id, clone=True).submeshes[0].topology_provenance == provenance

    result = session.finish(_request(session, "finish_request", 4))
    assert result["exact_output_validation"]["status"] == "passed"
    snapshot = service.capture_export_snapshot(session.authoritative_session_id)
    rebuilt, report = service.rebuild_result_from_snapshot(snapshot)
    assert report.validation_status == "passed"
    assert rebuilt.report.topology_rebuild["serializer"] == "pac_lod0_topology_exact_v1"
    assert rebuilt.report.topology_rebuild["fallback_used"] is False
    payloads_before, _sections, count, _metadata, _section = _section_payloads(source)
    payloads_after, _sections, _count, _metadata, _section = _section_payloads(rebuilt.data)
    matching_lods = payloads_before[1] == payloads_before[count]
    assert rebuilt.report.topology_rebuild["synchronized_cleanup_lod_indices"] == ((1, 2, 3) if matching_lods else ())
    assert rebuilt.report.topology_rebuild["lower_lods_preserved"] is (not matching_lods)
    for index in range(1, count):
        assert payloads_after[index] == (payloads_after[count] if matching_lods else payloads_before[index])
    returned = parse_pac(rebuilt.data)
    original = parse_pac(source)
    assert len(returned.submeshes[0].vertices) == 3
    assert returned.submeshes[0].faces == part.faces
    assert returned.lod_levels[1:] == original.lod_levels[1:]
    mask = bytearray(protected_byte_mask(skinned=True))
    # Parent-blend admission also conservatively compares the normal Z sign.
    # Direct donor vertices may author normals; audit their foreign tangent Y
    # and handedness bits separately using the existing normal codec contract.
    mask[16:20] = bytes(4)
    for row, origin in enumerate(provenance.vertex_origins):
        before = original.submeshes[0].source_vertex_offsets[origin.direct_parent]
        after = returned.submeshes[0].source_vertex_offsets[row]
        assert bytes(value & bit for value, bit in zip(source[before:before + 40], mask)) == bytes(
            value & bit for value, bit in zip(rebuilt.data[after:after + 40], mask))
        assert source[before + 12:before + 16] == rebuilt.data[after + 12:after + 16]
        assert source[before + 20:before + 40] == rebuilt.data[after + 20:after + 40]
        normal_changed = struct.unpack_from("<I", source, before + 16)[0] ^ struct.unpack_from("<I", rebuilt.data, after + 16)[0]
        assert normal_changed & 0x800003FF == 0
        assert returned.submeshes[0].normals[row] == pytest.approx(part.normals[row], abs=0.003)
    assert service._session(session.authoritative_session_id).original_data == source

    reopened = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=service, active_session_id=session.authoritative_session_id),
        tmp_path / "reopened", process_generation=24)
    try:
        assert reopened.finish(_request(reopened, "finish_request", 5))["exact_output_validation"]["status"] == "passed"
    finally:
        if not reopened.closed:
            reopened.cancel()


@pytest.mark.parametrize("damage,blocker", [
    ("weights", "skinning_data_changed"), ("missing_provenance", "submesh_vertex_count_changed"),
    ("offset", "source_vertex_offsets_changed"),
])
def test_exact_cleanup_does_not_authorize_skin_or_source_tampering(exact_cleanup_session, damage, blocker):
    _source, service, session = exact_cleanup_session
    _cleanup(session)
    mesh = session.shadow_service.working_mesh(session.shadow_session_id, clone=True)
    part = mesh.submeshes[0]
    if damage == "weights":
        part.bone_weights[0] = (0.25, 0.75)
    elif damage == "missing_provenance":
        part.topology_provenance = None
    else:
        part.source_vertex_offsets[0] += 40
    prepared = service.prepare_working_mesh_replacement(session.authoritative_session_id, mesh)
    assert blocker in {issue.code for issue in prepared.validation_report.blockers}
    assert service.session_view(session.authoritative_session_id).revision == 0
    assert len(service.working_mesh(session.authoritative_session_id, clone=False).submeshes[0].vertices) == 4


@pytest.mark.parametrize("damage", ["payload", "split", "missing_operation"])
@pytest.mark.parametrize("exact_cleanup_session", [True], indirect=True)
def test_cleanup_leaves_lower_lods_alone_that_are_not_proven_copies(exact_cleanup_session, damage):
    source, _service, session = exact_cleanup_session
    _cleanup(session)
    mesh = session.shadow_service.working_mesh(session.shadow_session_id, clone=True)
    mesh._cdmw_edit_operations = session.shadow_service.capture_export_snapshot(session.shadow_session_id).edit_operations
    assert topology_rebuild_blockers(parse_pac(source), mesh, source) == ()
    if damage == "missing_operation":
        mesh._cdmw_edit_operations = ()
    else:
        data = bytearray(source)
        _payloads, sections, count, _metadata, section_0 = _section_payloads(source)
        lower = next(section for section in sections if section["index"] == 1)
        if damage == "payload":
            data[lower["offset"] + 6] ^= 1  # Same counts/positions do not prove the records match.
        else:
            split_pointer = section_0["offset"] + 5 + count * 4 + (count - 1) * 4
            struct.pack_into("<I", data, split_pointer, struct.unpack_from("<I", data, split_pointer)[0] + 40)
        source = bytes(data)
    original = parse_pac(source)
    report = {}
    rebuilt = build_pac_topology_rebuild(original, mesh, source, report=report)
    before, after = _section_payloads(source)[0], _section_payloads(rebuilt)[0]
    assert len(parse_pac(rebuilt).submeshes[0].vertices) == 3
    synchronized = {4 - lod for lod in report["synchronized_cleanup_lod_indices"]}
    assert synchronized == (set() if damage == "missing_operation" else {2, 3})
    assert all(after[section] == before[section] for section in {1, 2, 3} - synchronized)
