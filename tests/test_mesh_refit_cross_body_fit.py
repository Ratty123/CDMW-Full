"""The cross-body port through the real Fit seams: reference lookup and Fit to body."""

from __future__ import annotations

import numpy as np

from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY, CrossBodySettings
from cdmw.modding.skeleton_parser import Bone, Skeleton
from cdmw.services import mesh_refit_reference_lookup as lookup
from tests.test_mesh_refit_reference_lookup import (  # noqa: F401 - the archive fixture
    DRIVER, OUTFIT, PHM_NUDE, PHM_PAB, PHW_NUDE, PHW_PAB, SKELETONS, _Dependencies, _asset, _context, _matrix, archive,
)
from tests.test_mesh_refit_reference_service import _reference, _rows, _skin_operations, _weights, editor  # noqa: F401
from tests.test_mesh_rust_authoring_exact_output import _rig_command

PORT = CrossBodySettings("character/model/1_pc/1_phm", "character/model/1_pc/1_phw")


def _respelt(monkeypatch):
    # The target spells the arm bone differently: only the alias solver can match it.
    target = Skeleton(path=PHW_PAB, bones=[
        Bone(index=0, name="Bip01", parent_index=-1, bind_matrix=_matrix()),
        Bone(index=1, name="Bip01_arm", parent_index=0, bind_matrix=_matrix((0., 1.1, 0.))),
    ])
    monkeypatch.setitem(SKELETONS, PHW_PAB, target)


def test_without_a_port_the_respelt_bone_folds_to_the_root(archive, monkeypatch):
    _respelt(monkeypatch)
    read, _reads = archive
    dependencies = _Dependencies((PHM_NUDE, PHW_NUDE, OUTFIT, DRIVER))
    context = _context(_asset(OUTFIT, (0, 1), "loaded"), _asset(DRIVER, (2,), "body", dependencies))
    found = lookup.find_refit_reference_body(context, (0, 1), (2,), read_entry=read)
    np.testing.assert_allclose(found.reference.fitted_positions[:2, 1], [1.5, 1.5])
    assert found.cross_body is None


def test_a_port_matches_the_alias_and_reports_its_summary(archive, monkeypatch):
    _respelt(monkeypatch)
    read, _reads = archive
    dependencies = _Dependencies((PHM_NUDE, PHW_NUDE, OUTFIT, DRIVER))
    context = _context(_asset(OUTFIT, (0, 1), "loaded"), _asset(DRIVER, (2,), "body", dependencies))
    context = context.with_refit_extension(CROSS_BODY_KEY, PORT.to_dict())
    found = lookup.find_refit_reference_body(context, (0, 1), (2,), read_entry=read)
    # The arm vertices follow the target's longer arm joint through the alias match.
    np.testing.assert_allclose(found.reference.fitted_positions, [[0., 1.6, 0.], [.1, 1.6, 0.], [0., .5, 0.]])
    assert found.cross_body["exact"] == 1 and found.cross_body["alias"] == 1
    assert "Bip01 Arm=>Bip01_arm" in found.reference.substituted_bones


def test_hybrid_port_fits_without_the_body_weights_and_says_so(editor, monkeypatch):
    session = editor.shadow_service._session(editor.shadow_session_id)
    session.archive_refit_context = session.archive_refit_context.with_refit_extension(CROSS_BODY_KEY, PORT.to_dict())
    summary = {"exact": 417, "alias": 26, "source_only": [], "proportions": {}}
    monkeypatch.setattr(lookup, "find_refit_reference_body", lambda *_a, **_k: lookup.RefitReferenceLookup(
        _reference(editor, 1.), weights=_weights(editor), cross_body=summary))
    own = _rows(editor)
    result = _rig_command(editor, 4, "refit_fit_to_body", {})
    assert _rows(editor) == own and not _skin_operations(editor)
    assert "Cross-body port: 417 exact and 26 alias bone matches" in str(result)


def test_full_transfer_port_takes_the_body_weights(editor, monkeypatch):
    session = editor.shadow_service._session(editor.shadow_session_id)
    full = CrossBodySettings(PORT.source_rig, PORT.target_rig, retarget="full")
    session.archive_refit_context = session.archive_refit_context.with_refit_extension(CROSS_BODY_KEY, full.to_dict())
    monkeypatch.setattr(lookup, "find_refit_reference_body", lambda *_a, **_k: lookup.RefitReferenceLookup(
        _reference(editor, 1.), weights=_weights(editor)))
    own = _rows(editor)
    _rig_command(editor, 4, "refit_fit_to_body", {})
    assert _rows(editor) != own and _skin_operations(editor)
