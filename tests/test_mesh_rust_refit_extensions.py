"""Rust Morph & Refit page: port, jiggle-transfer, body-hiding and batch commands, and the live
jiggle preview the viewport's Show jiggle regions and Jiggle motion preview read."""

from __future__ import annotations

from pathlib import Path
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from cdmw.domain.mesh.body_hiding import BODY_HIDING_KEY
from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY
from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY, JiggleTransferSettings
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.modding.pac_jiggle_transfer import BodySurface, transfer_body_jiggle
from cdmw.services import mesh_rust_refit_extensions as ext
from cdmw.services.mesh_asset_context import MeshAsset, MeshAssetContext
from tests.test_mesh_refit_jiggle_transfer import BODY_NAMES, GARMENT_NAMES, _fixture

BODY_PATH = "character/model/1_pc/2_phw/nude/phw_00_nude_0001.pac"
OUTFIT_PATH = "character/model/1_pc/1_phm/armor/phm_00_upperbody_0001.pac"
RUST_SESSION = Path(__file__).resolve().parents[1] / "tools/rust_mesh_lab/apps/cdmw_mesh_lab/src/cdmw_session.rs"
PORT = {"version": 1, "source_rig": "character/model/1_pc/1_phm", "target_rig": "character/model/1_pc/2_phw",
        "proportion_warp": True, "surface_warp": True, "retarget": "hybrid", "target_weight_blend": 0.0,
        "strict_palette": True, "source_body": ""}


def _entry(path):
    return SimpleNamespace(path=path, identity=("test", path), basename=path.rsplit("/", 1)[-1])


def _part(points):
    return SimpleNamespace(vertices=[tuple(map(float, p)) for p in points], topology_provenance=None,
                           source_vertex_map=None, name="part")


class _Service:
    def __init__(self, session, morph):
        self.session = session
        self.morph = morph

    def _session(self, _sid):
        return self.session

    def cached_morph_state(self, _sid):
        return self.morph

    def cached_morph_state_from_runtime(self, _sid):
        raise AssertionError("the remembered morph state is enough")


def _authoring(*, garment_offset=0.0, body=None, garment=None):
    """A Morph & Refit session: one body (session Part 0) and one outfit (session Part 1)."""
    body = body if body is not None else _fixture(jiggle_low=0)
    garment = garment if garment is not None else _fixture(jiggle_low=15, z=655)
    body_lod = pac_cloth_lods(body)[0]
    garment_lod = pac_cloth_lods(garment)[0]
    shown_body = [_part(part.vertices) for part in body_lod.submeshes]
    shown_garment = [_part(np.asarray(part.vertices) + np.array([0.0, 0.0, garment_offset]))
                     for part in garment_lod.submeshes]
    body_asset = MeshAsset(_entry(BODY_PATH), SimpleNamespace(original_data=body),
                           tuple(range(len(shown_body))), "body")
    outfit_asset = MeshAsset(_entry(OUTFIT_PATH), SimpleNamespace(original_data=garment),
                             tuple(range(len(shown_body), len(shown_body) + len(shown_garment))), "armor")
    garments = outfit_asset.part_indices
    morph = SimpleNamespace(driver_submesh_indices=body_asset.part_indices,
                            refit=SimpleNamespace(garment_submesh_indices=garments, garment_settings=()))
    session = SimpleNamespace(archive_refit_context=MeshAssetContext((body_asset, outfit_asset)),
                              working_mesh=SimpleNamespace(submeshes=[*shown_body, *shown_garment]),
                              export_lock=threading.RLock())
    return SimpleNamespace(shadow_service=_Service(session, morph), shadow_session_id="s",
                           mesh_change_generation=0, refit_jiggle_preview=None, refit_shrink_tags=None,
                           refit_shrink_tags_error="", refit_batch_outfits=[]), garment


@pytest.fixture
def resolved(monkeypatch):
    """Skeleton and palette resolution as for a real archive set; the names are the fixture's."""
    import cdmw.services.mesh_refit_reference_lookup as lookup
    import cdmw.services.mesh_service_morph_jiggle as jiggle

    monkeypatch.setattr(lookup, "_dependencies", lambda context: object())
    monkeypatch.setattr(lookup, "_skeleton", lambda asset, deps, read: SimpleNamespace(skeleton=asset.entry.path))
    monkeypatch.setattr(jiggle, "palette_names",
                        lambda data, skeleton: BODY_NAMES if skeleton == BODY_PATH else GARMENT_NAMES)


def _run(authoring, command, **args):
    return ext.run_command(authoring, command, args)


# -- the live preview ----------------------------------------------------------------------------


def test_lod0_points_measure_the_garment_where_the_editor_shows_it():
    surface = BodySurface(_fixture(jiggle_low=0), BODY_NAMES)
    near = _fixture(jiggle_low=15, z=655)
    far = _fixture(jiggle_low=15, z=6553)  # about 20 cm away: beyond the cutoff
    settings = JiggleTransferSettings(blend_bone_weights=False)
    near_lod = pac_cloth_lods(near)[0]
    shown = {index: part.vertices for index, part in enumerate(near_lod.submeshes)}
    expected, _ = transfer_body_jiggle(near, surface, GARMENT_NAMES, settings, lod_limit=1)
    moved, report = transfer_body_jiggle(far, surface, GARMENT_NAMES, settings, lod0_points=shown, lod_limit=1)
    untouched, _ = transfer_body_jiggle(far, surface, GARMENT_NAMES, settings, lod_limit=1)
    offsets = [o for part in pac_cloth_lods(far)[0].submeshes for o in part.source_vertex_offsets]
    assert [moved[o + 38] & 0x0F for o in offsets] == [expected[o + 38] & 0x0F for o in offsets]
    assert [untouched[o + 38] for o in offsets] == [far[o + 38] for o in offsets]
    assert sum(row.raised for row in report.parts) > 0
    assert {row.lod for row in report.parts} == {0}


def test_body_current_points_place_the_surface():
    body = _fixture(jiggle_low=0)
    lod = pac_cloth_lods(body)[0]
    shifted = [np.asarray(part.vertices) + np.array([0.0, 0.0, 0.5]) for part in lod.submeshes]
    surface = BodySurface(body, BODY_NAMES, current_points=shifted)
    assert np.allclose(surface.points, np.concatenate(shifted))
    with pytest.raises(ValueError, match="no longer matches"):
        BodySurface(body, BODY_NAMES, current_points=[shifted[0][:1]])


def test_apply_previews_the_build_values_on_the_shown_parts_and_undo_redo_follow(resolved):
    authoring, garment = _authoring()
    settings = {"strength": 1.0, "max_distance": 0.03, "region": "all", "selected_parts": [],
                "exclude_rigid": True, "blend_bone_weights": True}
    result = _run(authoring, "refit_jiggle_transfer", action="apply", settings=settings)
    assert result["jiggle_transfer"]["strength"] == 1.0 and not result["error"]
    overlay = ext.jiggle_refit_overlay(authoring)
    assert overlay["available"] and not overlay["stale"] and overlay["experimental"]
    rows = overlay["overlay_parts"]
    session_parts = authoring.shadow_service.session.archive_refit_context.assets[1].part_indices
    assert [row["index"] for row in rows] == list(session_parts)
    built, _ = transfer_body_jiggle(garment, BodySurface(_fixture(jiggle_low=0), BODY_NAMES), GARMENT_NAMES,
                                    JiggleTransferSettings(blend_bone_weights=False))
    for row, part in zip(rows, pac_cloth_lods(garment)[0].submeshes, strict=True):
        preview = row["preview"]
        assert preview["available"] and preview["vertex_count"] == len(part.vertices)
        assert preview["current_bytes"] == [built[o + 38] for o in part.source_vertex_offsets]
        assert preview["original_bytes"] == [garment[o + 38] for o in part.source_vertex_offsets]
    assert any(row["preview"]["current_vertices"] for row in rows)
    context = authoring.shadow_service.session.archive_refit_context
    assert context.refit_extension(JIGGLE_TRANSFER_KEY)["strength"] == 1.0
    state = ext.refit_extensions_ui_state(authoring)
    assert state["available"] and state["jiggle_transfer"]["can_undo"]
    assert state["jiggle_transfer"]["summary"].startswith("Preview:")
    _run(authoring, "refit_jiggle_transfer", action="undo")
    assert authoring.shadow_service.session.archive_refit_context.refit_extension(JIGGLE_TRANSFER_KEY) is None
    assert ext.jiggle_refit_overlay(authoring) is None
    _run(authoring, "refit_jiggle_transfer", action="redo")
    assert ext.jiggle_refit_overlay(authoring)["available"]
    _run(authoring, "refit_jiggle_transfer", action="restore")
    assert authoring.refit_jiggle_preview is None


def test_the_preview_uses_the_fitted_shape_and_goes_stale_when_the_mesh_changes(resolved):
    authoring, _garment = _authoring(garment_offset=0.3)  # the fit moved the outfit 30 cm off the skin
    _run(authoring, "refit_jiggle_transfer", action="apply", settings={"strength": 1.0})
    rows = ext.jiggle_refit_overlay(authoring)["overlay_parts"]
    assert all(row["preview"]["current_bytes"] == row["preview"]["original_bytes"] for row in rows)
    authoring.mesh_change_generation += 1
    stale = ext.jiggle_refit_overlay(authoring)
    assert stale["stale"] and not stale["available"] and stale["overlay_parts"] == []
    assert ext.refit_extensions_ui_state(authoring)["jiggle_transfer"]["stale"]
    _run(authoring, "refit_jiggle_transfer", action="preview")
    assert ext.jiggle_refit_overlay(authoring)["available"]


def test_changed_topology_is_left_unknown_not_guessed(resolved):
    authoring, _garment = _authoring()
    garment_index = authoring.shadow_service.session.archive_refit_context.assets[1].part_indices[0]
    authoring.shadow_service.session.working_mesh.submeshes[garment_index].topology_provenance = "subdivide"
    _run(authoring, "refit_jiggle_transfer", action="apply", settings={"strength": 1.0})
    preview = authoring.refit_jiggle_preview
    unknown = [row for row in preview["parts"] if row["index"] == garment_index]
    assert unknown == [{"index": garment_index, "preview": {"available": False}}]
    assert any("Build Mod still transfers" in note for note in preview["notes"])


def test_a_refused_transfer_reports_instead_of_raising(resolved):
    authoring, _garment = _authoring(body=_fixture(jiggle_low=15))  # a body without jiggle
    result = _run(authoring, "refit_jiggle_transfer", action="apply", settings={"strength": 1.0})
    assert "no jiggle" in result["error"]
    overlay = ext.jiggle_refit_overlay(authoring)
    assert not overlay["available"] and "no jiggle" in overlay["reason"]


def test_invalid_jiggle_settings_and_actions_are_refused():
    authoring, _garment = _authoring()
    with pytest.raises(ext.RefitExtensionError, match="strength"):
        _run(authoring, "refit_jiggle_transfer", action="apply", settings={"strength": 2.0})
    with pytest.raises(ext.RefitExtensionError, match="Unknown"):
        _run(authoring, "refit_jiggle_transfer", action="bake")
    with pytest.raises(ext.RefitExtensionError, match="before previewing"):
        _run(authoring, "refit_jiggle_transfer", action="preview")


def test_no_refit_session_has_no_panel_state():
    authoring = SimpleNamespace(shadow_service=_Service(
        SimpleNamespace(archive_refit_context=None, export_lock=threading.RLock()), None), shadow_session_id="s")
    assert ext.refit_extensions_ui_state(authoring)["available"] is False
    assert ext.jiggle_refit_overlay(authoring) is None


# -- port and body hiding -------------------------------------------------------------------------


def test_the_port_is_detected_chosen_made_lenient_and_cleared():
    authoring, _garment = _authoring()
    state = ext.refit_extensions_ui_state(authoring)
    assert state["cross_body"]["detected"]["source_label"] == "Kliff (1_phm)"
    assert state["cross_body"]["detected"]["target_label"] == "Damiane (2_phw)"
    with pytest.raises(ext.RefitExtensionError, match="Port Outfit window"):
        _run(authoring, "refit_port_outfit", action="choose")
    assert _run(authoring, "refit_port_outfit", action="choose", _cancelled=True)["cancelled"]
    _run(authoring, "refit_port_outfit", action="choose", _cross_body=PORT)
    context = authoring.shadow_service.session.archive_refit_context
    assert context.refit_extension(CROSS_BODY_KEY)["strict_palette"] is True
    _run(authoring, "refit_port_outfit", action="strict", strict=False)
    record = authoring.shadow_service.session.archive_refit_context.refit_extension(CROSS_BODY_KEY)
    assert record["strict_palette"] is False
    assert ext.refit_extensions_ui_state(authoring)["cross_body"]["label"] == "Kliff (1_phm) to Damiane (2_phw)"
    _run(authoring, "refit_port_outfit", action="clear")
    assert authoring.shadow_service.session.archive_refit_context.refit_extension(CROSS_BODY_KEY) is None


def test_body_hiding_takes_only_shipped_tags_once_they_are_loaded(monkeypatch):
    authoring, _garment = _authoring()
    monkeypatch.setattr(ext, "_load_shrink_tags", lambda authoring, context, stop: [
        {"group": "Upper body", "tags": [{"tag": "Upperbody", "hides": ["Nude", "Underwear"]}]}])
    _run(authoring, "refit_body_hiding", action="load_tags")
    assert ext.refit_extensions_ui_state(authoring)["body_hiding"]["tags"][0]["tags"][0]["tag"] == "Upperbody"
    with pytest.raises(ext.RefitExtensionError, match="not a shipped shrink tag"):
        _run(authoring, "refit_body_hiding", action="set", choice={"tag": "Invented"})
    _run(authoring, "refit_body_hiding", action="set",
         choice={"tag": "Upperbody", "custom": True, "add": [], "remove": ["Underwear"]})
    record = authoring.shadow_service.session.archive_refit_context.refit_extension(BODY_HIDING_KEY)
    assert record == {"version": 1, "tag": "Upperbody", "custom": True, "add": [], "remove": ["Underwear"]}
    _run(authoring, "refit_body_hiding", action="clear")
    assert authoring.shadow_service.session.archive_refit_context.refit_extension(BODY_HIDING_KEY) is None


def test_a_failed_tag_load_is_shown_not_raised(monkeypatch):
    authoring, _garment = _authoring()

    def refuse(*_args):
        raise ext.RefitExtensionError("The mounted game has no character/descriptors/partshrinkdesc.xml.")

    monkeypatch.setattr(ext, "_load_shrink_tags", refuse)
    _run(authoring, "refit_body_hiding", action="load_tags")
    assert "partshrinkdesc" in ext.refit_extensions_ui_state(authoring)["body_hiding"]["tags_error"]


# -- the batch list -------------------------------------------------------------------------------


def test_the_batch_list_reads_outfits_on_the_worker_and_refuses_unprepared_runs(monkeypatch):
    import cdmw.services.archive_read_service as reader

    authoring, _garment = _authoring()
    monkeypatch.setattr(reader, "read_archive_entry_data", lambda entry, stop=None: (b"PAC:" + entry.path.encode(), None))
    foot = _entry("character/model/1_pc/1_phm/armor/phm_00_foot_0001.pac")
    with pytest.raises(ext.RefitExtensionError, match="archive picker"):
        _run(authoring, "refit_batch", action="add_outfit", _outfit_entry=foot)
    added = _run(authoring, "refit_batch", action="add_outfit", _prepared=True, _outfit_entry=foot,
                 _outfit_dependencies="deps")
    assert added["batch_outfits"] == [foot.path]
    assert authoring.refit_batch_outfits[0].data == b"PAC:" + foot.path.encode()
    assert authoring.refit_batch_outfits[0].dependencies == "deps"
    with pytest.raises(ext.RefitExtensionError, match="already in the batch"):
        _run(authoring, "refit_batch", action="add_outfit", _prepared=True, _outfit_entry=foot)
    with pytest.raises(ext.RefitExtensionError, match="cannot also be"):
        _run(authoring, "refit_batch", action="add_outfit", _prepared=True, _outfit_entry=_entry(BODY_PATH))
    with pytest.raises(ext.RefitExtensionError, match="PAC outfits"):
        _run(authoring, "refit_batch", action="add_outfit", _prepared=True, _outfit_entry=_entry("a/b.pam"))
    assert ext.refit_extensions_ui_state(authoring)["batch"]["outfits"] == [foot.path]
    with pytest.raises(ext.RefitExtensionError, match="Morph & Refit page starts it"):
        _run(authoring, "refit_batch", action="start")
    assert _run(authoring, "refit_batch", action="start", _prepared=True)["batch_outfits"] == [foot.path]
    with pytest.raises(ext.RefitExtensionError, match="Choose an outfit"):
        _run(authoring, "refit_batch", action="remove", index=4)
    _run(authoring, "refit_batch", action="remove", index=0)
    assert authoring.refit_batch_outfits == []


# -- the authoring dispatcher ---------------------------------------------------------------------


def test_the_authoring_session_routes_the_commands_as_state_only():
    import ast

    from cdmw.services import mesh_rust_authoring as authoring

    assert authoring._REFIT_EXTENSION_COMMANDS == ext.COMMANDS
    source = Path(authoring.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    starred = [node for node in ast.walk(tree) if isinstance(node, ast.Starred)
               and isinstance(node.value, ast.Name) and node.value.id == "_REFIT_EXTENSION_COMMANDS"]
    assert starred, "refit extension commands must not change the mesh revision kind"


def test_the_contract_names_the_batch_capability():
    from cdmw.services.mesh_rust_contract import RUST_HOST_REFIT_BATCH_CAPABILITY

    assert f'"{RUST_HOST_REFIT_BATCH_CAPABILITY}"' in RUST_SESSION.read_text(encoding="utf-8")


def test_an_edit_session_can_hold_the_jiggle_history():
    # The session is a slotted dataclass: Build Mod and the jiggle commands store the history on it.
    from dataclasses import fields

    from cdmw.services.mesh_service_state import _MeshEditSession

    assert "jiggle_transfer_history" in {item.name for item in fields(_MeshEditSession)}


# -- a real authoring session ---------------------------------------------------------------------


def test_the_commands_run_in_a_real_session_and_their_records_survive_finish_and_undo(tmp_path):
    """Load body + outfit in a real Rust authoring session: dispatch, reply state, Undo, Finish."""
    from tests.test_mesh_archive_refit import _load_pair
    from tests.test_mesh_rust_authoring_exact_output import _request, _rig_command

    _source, authority, editor, _outfit, _body, loaded = _load_pair(tmp_path, assign_body=False, role="body")
    try:
        parts = loaded["state"]["archive_refit_assets"]
        outfit_parts = next(row["part_indices"] for row in parts if row["role"] != "body")
        _rig_command(editor, 3, "refit_bind", {"submesh_indices": outfit_parts})
        reply = _rig_command(editor, 4, "refit_port_outfit", {"action": "choose", "_cross_body": PORT})
        assert reply["state"]["morph_refit_extensions"]["cross_body"]["settings"]["target_rig"].endswith("2_phw")
        reply = _rig_command(editor, 5, "refit_body_hiding", {"action": "set", "choice": {"tag": "Upperbody"}})
        assert reply["state"]["morph_refit_extensions"]["body_hiding"]["choice"]["tag"] == "Upperbody"
        reply = _rig_command(editor, 6, "refit_jiggle_transfer", {"action": "apply", "settings": {"strength": 0.5}})
        extensions = reply["state"]["morph_refit_extensions"]
        assert extensions["available"] and extensions["jiggle_transfer"]["settings"]["strength"] == 0.5
        assert extensions["jiggle_transfer"]["can_undo"]
        jiggle = reply["state"]["jiggle"]
        assert jiggle["blocked_by"] == "morph_refit"
        # The owned fixture body carries no jiggle: the preview says why instead of guessing.
        assert jiggle["refit_transfer"]["available"] is False and jiggle["refit_transfer"]["reason"]
        # Settings commands never change the mesh, so mesh Undo leaves them as they are.
        undone = _rig_command(editor, 7, "undo", {})
        assert undone["state"]["morph_refit_extensions"]["jiggle_transfer"]["settings"]["strength"] == 0.5
        assert undone["state"]["morph_refit_extensions"]["body_hiding"]["choice"]["tag"] == "Upperbody"
        _rig_command(editor, 8, "redo", {})
        editor.finish(_request(editor, "finish_request", 9))
        context = authority._session(editor.authoritative_session_id).archive_refit_context
        assert context.refit_extension(JIGGLE_TRANSFER_KEY)["strength"] == 0.5
        assert context.refit_extension(BODY_HIDING_KEY)["tag"] == "Upperbody"
        assert context.refit_extension(CROSS_BODY_KEY)["source_rig"].endswith("1_phm")
    finally:
        editor.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_an_unfitted_garment_is_shown_at_its_pac_lod0_positions(tmp_path):
    """The preview measures the editor's positions as PAC LOD 0 records: both must agree before a Fit."""
    from cdmw.services.mesh_archive_refit import archive_refit_body_assets
    from tests.test_mesh_archive_refit import _load_pair

    _source, authority, editor, _outfit, _body, _loaded = _load_pair(tmp_path, assign_body=False, role="body")
    try:
        session = editor.shadow_service._session(editor.shadow_session_id)
        context = session.archive_refit_context
        bodies = {asset.entry.identity for asset in archive_refit_body_assets(context, None)}
        for asset in context.assets:
            levels = pac_cloth_lods(asset.source.original_data)
            lod = levels[0] if asset.neutral_appearance is None else asset.neutral_appearance.to_neutral(levels[0])
            for session_index, part in zip(asset.part_indices, lod.submeshes, strict=True):
                shown = np.asarray(session.working_mesh.submeshes[session_index].vertices, dtype=np.float64)
                assert np.allclose(shown, np.asarray(part.vertices, dtype=np.float64), atol=1e-5), (
                    asset.entry.identity in bodies, session_index)
    finally:
        editor.cancel()
        authority.close_edit_session("authoritative-rust-exact", force_without_saving=True)
