"""Authored GLB -> New Item import -> real shared PAC output, without a body."""

from dataclasses import replace
from pathlib import Path

import pytest

from cdmw.domain.mesh.skin_policy import SkinningChoice, reduce_influences
from cdmw.modding.mesh_parser import parse_pac
from cdmw.modding.mesh_skinning import pack_pac_skin_weights, ensure_final_target_skin_weights
from cdmw.modding.static_mesh_build import build_static_mesh_replacement
from cdmw.modding.static_mesh_types import StaticSubmeshMapping
from cdmw.services.mesh_replacement_output import manual_replacement_options
from cdmw.services.mesh_skinning_preflight import preflight_imported_skin
from cdmw.ui.new_item.model_import import ModelImportSource, ModelPlacement, load_model_import_source
from tests.test_mesh_replacement_imported_skinning import editor, source_glb
from tests.test_new_item_model_apply import studio, _finish


def _prepare(editor, path, choices=()):
    service, sid, _order = editor
    snapshot = service.capture_export_snapshot(sid)
    source = load_model_import_source(path)
    try:
        mapped, reports = preflight_imported_skin(source.scene.mesh, snapshot.original_data,
            snapshot.mesh.interchange_skeleton, snapshot.mesh.path, choices=choices)
        return snapshot, mapped, reports
    finally:
        source.cleanup()


def _write(snapshot, mapped):
    mappings = [StaticSubmeshMapping(i, part.name, [0] if i == 0 else [], i)
                for i, part in enumerate(snapshot.mesh.submeshes)]
    output, report = build_static_mesh_replacement(snapshot.original_data, snapshot.mesh, mapped,
                                                  manual_replacement_options(mappings))
    assert not report.errors
    return parse_pac(output, snapshot.mesh.path)


def test_new_item_reader_keeps_bind_geometry_and_authored_weights_through_pac(editor, tmp_path):
    snapshot, mapped, reports = _prepare(editor, source_glb(tmp_path))
    assert mapped.submeshes[0].vertices == [(10, 0, 0), (12, 0, 0), (10, 2, 0)]
    assert reports[0].policy == "preserve"
    result = _write(snapshot, mapped).submeshes[0]
    assert dict(zip(result.bone_indices[0], result.bone_weights[0])) == pytest.approx({1: .25, 2: .75}, abs=1/255)
    assert reports[0].maximum_quantization_change < .01


def test_multi_set_import_requires_explicit_reduction_and_reports_actual_loss(editor, tmp_path):
    path = source_glb(tmp_path, seven_influences=True)
    with pytest.raises(ValueError, match="at most six"):
        _prepare(editor, path)
    snapshot, mapped, reports = _prepare(editor, path, (SkinningChoice(0, "reduce"),))
    assert reports[0].reduced_vertices == 3
    assert reports[0].maximum_removed_mass == pytest.approx(1/7)
    assert reports[0].removed_bones == ("bone6",)
    result = _write(snapshot, mapped).submeshes[0]
    assert all(len(row) == 6 for row in result.bone_indices)
    assert all(sum(row) == pytest.approx(1) for row in result.bone_weights)


def test_reduction_combines_duplicate_identities_and_uses_stable_ties():
    result = reduce_influences((0, 1, 0, 2, 3), (.1, .2, .1, .2, .4), 2, ("z", "a", "b", "c"))
    assert result[:2] == ((3, 1), pytest.approx((2/3, 1/3)))
    assert result[2] == pytest.approx(.4)
    with pytest.raises(ValueError, match="zero"):
        reduce_influences((0,), (0.,), 6, ("z",))


def test_writer_never_silently_trims_seven_positive_influences():
    record = bytearray(40)
    record[39] = 63
    with pytest.raises(ValueError, match="explicitly reduce"):
        pack_pac_skin_weights(record, range(7), [1/7]*7, context="authored import")


def test_invalid_authored_rows_do_not_trigger_donor_transfer(editor):
    service, sid, _order = editor
    target = service.capture_export_snapshot(sid).mesh.submeshes[0]
    candidate = replace(target, bone_indices=[(0,)] * len(target.vertices),
                        bone_weights=[(.4,)] * len(target.vertices), source_vertex_map=[],
                        source_vertex_map_authority="topology")
    with pytest.raises(ValueError, match="explicit reduction or transfer"):
        ensure_final_target_skin_weights(candidate, target, target_index=0, summary=[])


def _controller_import(studio, editor, tmp_path, monkeypatch):
    app, tab = studio
    service, sid, _ = editor
    captured = service.capture_export_snapshot(sid)
    def prepare(mesh, _snapshot, _path, *, choices=(), stop_event=None, transfer_transform=None,
                palette_extension_bones=()):
        return preflight_imported_skin(mesh, captured.original_data, captured.mesh.interchange_skeleton,
            captured.mesh.path, choices=choices, transfer_transform=transfer_transform,
            palette_extension_bones=palette_extension_bones, stop_event=stop_event)
    monkeypatch.setattr("cdmw.services.mesh_skinning_preflight.prepare_new_item_skin", prepare)
    assert tab.controller.start_model_import(source_glb(tmp_path))
    _finish(app, tab.controller)
    assert tab.controller.model_import is not None
    return app, tab, prepare


def test_new_item_worker_publishes_authored_bind_geometry_with_identity_placement(studio, editor, tmp_path, monkeypatch):
    app, tab, _prepare = _controller_import(studio, editor, tmp_path, monkeypatch)
    source = tab.controller.model_import
    assert source.bake.is_identity and tab.controller.model_placement.is_identity
    assert source.scene.mesh.submeshes[0].vertices == [(10, 0, 0), (12, 0, 0), (10, 2, 0)]
    assert source.raw_import_mesh.submeshes[0].interchange_skin
    assert not source.scene.mesh.submeshes[0].interchange_skin
    assert tab.model_panel.skinning_button.isEnabled()
    tab.model_panel.skinning_button.click()
    dialog = tab.model_panel._skinning_dialog
    from PySide6.QtWidgets import QTableWidget
    table = dialog.findChild(QTableWidget)
    assert table.cellWidget(0, 1).currentData() == ("preserve", 6)
    dialog.reject()
    app.processEvents()


@pytest.mark.parametrize("change", ["mesh", "placement", "source", "failure", "cancel", "variant"])
def test_skinning_worker_keeps_previous_result_when_failed_or_stale(studio, editor, tmp_path, monkeypatch, change):
    import threading
    from cdmw.ui.new_item.model_import import ModelPlacement
    from cdmw.services.new_item_planning import ModelFiles
    app, tab, prepare = _controller_import(studio, editor, tmp_path, monkeypatch)
    controller, source = tab.controller, tab.controller.model_import
    scene, reports = source.scene, source.skinning_reports
    built = ModelFiles(b"last accepted result")
    controller.set_imported_model(controller.template_primary_entry(), built, source.scene)
    release = threading.Event()
    def blocked(*args, **kwargs):
        assert release.wait(3)
        if change == "failure":
            raise ValueError("owned preflight failure")
        return prepare(*args, **kwargs)
    monkeypatch.setattr("cdmw.services.mesh_skinning_preflight.prepare_new_item_skin", blocked)
    try:
        assert controller.start_model_skinning((SkinningChoice(0),))
        assert tab.model_panel.operation_label.text() == "Checking imported skin weights…"
        assert not tab.model_panel.skinning_button.isEnabled()
        if change == "mesh":
            source.mesh_generation += 1
        elif change == "placement":
            controller.set_model_placement(ModelPlacement(offset=(1., 0., 0.)))
        elif change == "source":
            controller.model_import = None
        elif change == "cancel":
            assert controller.cancel_operation("model_skinning")
        elif change == "variant":
            other = next(identity for identity, _ in controller.variant_choices()
                         if identity != controller.current_variant_identity())
            controller.select_variant(other)
    finally:
        release.set()
    _finish(app, controller)
    assert source.scene is scene and source.skinning_reports == reports
    if change == "cancel":
        assert controller.model_result is built
    if change == "failure":
        assert controller.model_result is built
        monkeypatch.setattr("cdmw.services.mesh_skinning_preflight.prepare_new_item_skin", prepare)
        assert controller.start_model_skinning((SkinningChoice(0),))
        _finish(app, controller)
        assert source.mesh_generation == 1
        assert controller.model_result is None


def test_explicit_donor_restriction_keeps_close_surfaces_from_overriding_the_choice():
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.modding.skeleton_parser import Skeleton, Bone
    from tests.test_pac_cloth_guide_builder import guide_free_pac, PALETTE
    raw = bytearray(guide_free_pac(parts=2))
    target = parse_pac(bytes(raw))
    for offset in target.submeshes[1].source_vertex_offsets:
        record = bytearray(raw[offset:offset+40])
        pack_pac_skin_weights(record, (6,), (1.,), context="restricted surface")
        raw[offset:offset+40] = record
    source = ParsedMesh(format="obj", submeshes=[SubMesh(name="close layers", vertices=target.submeshes[0].vertices,
                                                        faces=target.submeshes[0].faces)])
    rig = Skeleton(bones=[Bone(index=i,name=f"bone{i}",name_hash=h) for i,h in enumerate(PALETTE)])
    mapped, reports = preflight_imported_skin(source, bytes(raw), rig, "target.pac",
        choices=(SkinningChoice(0, "transfer", donor_parts=(1,)),))
    assert mapped.submeshes[0].bone_indices == [(6,)] * 4
    assert "surface-distance" in reports[0].summary()
    assert not source.submeshes[0].bone_weights


def test_hidden_companion_retains_every_lod_and_never_changes_other_family_payloads():
    from types import SimpleNamespace
    from cdmw.services.new_item_skinning import hide_variant_geometry
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.modding.pac_palette_extension import palette_layout
    from tests.test_pac_cloth_guide_builder import guide_free_pac
    raw = guide_free_pac(parts=2)
    files = {"selected.pac":raw,"other.pac":guide_free_pac(parts=1)}
    before = dict(files)
    snapshot = SimpleNamespace(payload=files.__getitem__,has_entry=lambda path:path in files)
    result = hide_variant_geometry(snapshot,"selected.pac")
    assert palette_layout(result.pac_data)[3] == palette_layout(raw)[3]
    assert [[len(p.vertices) for p in lod.submeshes] for lod in pac_cloth_lods(result.pac_data)] == [[3,3]]*4
    assert files == before


def test_explicit_body_transfer_uses_verified_snapshot_and_reports_filtering():
    from cdmw.services.mesh_skinning_preflight import prepare_new_item_skin
    from tests.test_new_item_armour_import import _body_transfer_request
    snapshot, appearance, _result, scene, body_path = _body_transfer_request()
    mesh, reports = prepare_new_item_skin(scene.mesh, snapshot, appearance.model_path,
        choices=tuple(SkinningChoice(i, "body_transfer") for i in range(len(scene.mesh.submeshes))))
    assert all(part.bone_weights for part in mesh.submeshes)
    assert all(report.donor_path == body_path and report.target_path == appearance.model_path for report in reports)
    assert all("Donor filtering:" in report.summary() for report in reports)
    assert all(report.skeleton_sha256 and report.target_sha256 for report in reports)


def test_six_influences_require_explicit_skeletal_physics_policy(editor, tmp_path):
    from cdmw.models import ArchiveEntry
    from cdmw.ui.new_item.model_import import ModelImportSource, ModelPlacement, build_placed_import
    from cdmw.modding.scene_import_result_ops import SceneImportResult
    from pathlib import Path
    snapshot, mesh, reports = _prepare(editor, source_glb(tmp_path, seven_influences=True), (SkinningChoice(0, "reduce"),))
    source = ModelImportSource(Path("source.glb"), Path("source.glb"), SceneImportResult(mesh=mesh), None, None,
                               skinning_reports=reports, skinning_target=snapshot.mesh.path)
    entry = ArchiveEntry(snapshot.mesh.path, Path("0.pamt"), Path("0.paz"), 0, 0, 0, 0, 0)
    with pytest.raises(ValueError, match="Turn off Template cloth"):
        build_placed_import(entry, source, ModelPlacement(), keep_template_physics=True)


def test_unticking_a_component_changes_only_that_slot_and_ticking_restores_it(studio, monkeypatch):
    from PySide6.QtCore import Qt
    from cdmw.services.new_item_planning import ModelFiles
    from cdmw.services.new_item_skinning import HiddenVariantRequest, resolve_hidden_variant_models
    app, tab = studio
    controller = tab.controller
    identity = controller.primary_variant_identity()
    controller.select_variant(identity)
    result = ModelFiles(b"owned hidden fixture", notes=("Hidden template geometry",))
    monkeypatch.setattr("cdmw.services.new_item_skinning.hide_variant_geometry", lambda *_a, **_k: result)
    components = tab.model_panel.components
    app.processEvents()  # the list rebuilds for a new template on the next event-loop turn
    components.item_for(identity).setCheckState(0, Qt.CheckState.Unchecked)
    _finish(app, controller)
    assert identity in controller.draft.excluded_bindings and not controller.busy
    request = controller.variant_plan_inputs()[0][identity]
    assert isinstance(request, HiddenVariantRequest)
    assert resolve_hidden_variant_models({identity: request}, controller.snapshot)[identity] is result
    assert not next(row for row in controller.component_rows() if row.selected).included
    components.item_for(identity).setCheckState(0, Qt.CheckState.Checked)
    assert identity not in controller.draft.excluded_bindings
    assert next(row for row in controller.component_rows() if row.selected).included


@pytest.mark.parametrize("change", ["cancel", "variant", "failure"])
def test_hide_worker_keeps_prior_output_on_cancel_switch_or_failure(studio, monkeypatch, change):
    import threading
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.new_item_planning import ModelFiles

    app, tab = studio
    controller = tab.controller
    controller.select_variant(controller.primary_variant_identity())
    identity = controller.current_variant_identity()
    previous = ModelFiles(b"last accepted variant")
    controller.set_imported_model(controller.template_primary_entry(), previous)
    release = threading.Event()

    def blocked(_snapshot, _path, *, stop_event=None):
        assert release.wait(3)
        raise_if_cancelled(stop_event)
        if change == "failure":
            raise ValueError("owned hide failure")
        return ModelFiles(b"stale hidden output")

    monkeypatch.setattr("cdmw.services.new_item_skinning.hide_variant_geometry", blocked)
    try:
        assert controller.start_hide_model_variant()
        assert tab.model_panel.operation_label.text() == "Hiding the selected variant…"
        if change == "cancel":
            assert controller.cancel_operation("model_hide")
        elif change == "variant":
            other = next(value for value, _ in controller.variant_choices() if value != identity)
            controller.select_variant(other)
    finally:
        release.set()
    _finish(app, controller)
    if change == "variant":
        controller.select_variant(identity)
    assert controller.model_result is previous


def test_skin_policy_does_not_restore_original_geometry_after_mesh_editor_edits(studio, editor, tmp_path, monkeypatch):
    _app, tab, _prepare = _controller_import(studio,editor,tmp_path,monkeypatch)
    source = tab.controller.model_import
    source.mesh_generation += 1
    tab.model_panel._show_model(None)
    tab.model_panel._busy_changed(False)
    assert not tab.model_panel.skinning_button.isEnabled()
    assert not tab.controller.start_model_skinning((SkinningChoice(0),))


@pytest.mark.parametrize("bake,placement", [
    (ModelPlacement(), ModelPlacement(offset=(3., 0., 0.))),
    (ModelPlacement(), ModelPlacement(offset=(4., 1., 0.), rotation=(0., 0., 180.))),
    (ModelPlacement(offset=(7., -2., 0.), rotation=(0., 0., 90.), scale=(2., 2., 2.)),
     ModelPlacement(offset=(-4., 2., 0.), rotation=(0., 0., -90.), scale=(.5, .5, .5))),
])
def test_weight_transfer_samples_the_displayed_fit_and_placement(studio, tmp_path, monkeypatch, bake, placement):
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.modding.scene_import_result_ops import SceneImportResult
    from tests.test_pac_cloth_guide_builder import guide_free_pac
    from tests.test_pac_palette_extension import rig

    app, tab = studio
    controller = tab.controller
    controller.select_variant(controller.primary_variant_identity())
    raw = bytearray(guide_free_pac(parts=2))
    for level in pac_cloth_lods(bytes(raw)):
        for index, part in enumerate(level.submeshes):
            for offset in part.source_vertex_offsets:
                record = bytearray(raw[offset:offset + 40])
                pack_pac_skin_weights(record, (0 if index == 0 else 6,), (1.,), context="placed donor fixture")
                raw[offset:offset + 40] = record
    target = parse_pac(bytes(raw), "target.pac")
    original = target.submeshes[0]
    mesh = ParsedMesh(format="obj", submeshes=[SubMesh(name="garment", vertices=list(original.vertices),
                                                     faces=list(original.faces))])
    source = ModelImportSource(tmp_path / "source.obj", tmp_path / "source.obj", SceneImportResult(mesh=mesh),
                               None, None, raw_import_mesh=mesh, skinning_target="target.pac")
    source.set_bake(bake)
    controller.model_import = source
    controller.set_model_placement(placement)

    def prepare(mesh, _snapshot, _path, **kwargs):
        return preflight_imported_skin(mesh, bytes(raw), rig(), "target.pac", **kwargs)

    monkeypatch.setattr("cdmw.services.mesh_skinning_preflight.prepare_new_item_skin", prepare)
    assert controller.start_model_skinning((SkinningChoice(0, "transfer"),))
    _finish(app, controller)
    # All three placements put this surface exactly over donor 1 (x=3..4).
    assert source.scene.mesh.submeshes[0].bone_indices == [(6,)] * len(original.vertices)
    assert source.scene.mesh.submeshes[0].vertices == original.vertices
    assert source.bake == bake and controller.model_placement == placement


@pytest.mark.parametrize("moved", [True, False])
def test_apply_placement_transfers_weights_again_where_the_model_was_moved_to(studio, tmp_path, monkeypatch, moved):
    """Transfer from template runs at import, before the model is placed. Apply placement
    must not build those weights once the model sits over another part of the template."""
    import time
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.modding.scene_import_result_ops import SceneImportResult
    from cdmw.services.new_item_planning import ModelFiles
    from tests.test_pac_cloth_guide_builder import guide_free_pac
    from tests.test_pac_palette_extension import rig

    app, tab = studio
    controller = tab.controller
    controller.select_variant(controller.primary_variant_identity())
    raw = bytearray(guide_free_pac(parts=2))
    for level in pac_cloth_lods(bytes(raw)):
        for index, part in enumerate(level.submeshes):
            for offset in part.source_vertex_offsets:
                record = bytearray(raw[offset:offset + 40])
                pack_pac_skin_weights(record, (0 if index == 0 else 6,), (1.,), context="placed donor fixture")
                raw[offset:offset + 40] = record
    original = parse_pac(bytes(raw), "target.pac").submeshes[0]
    mesh = ParsedMesh(format="obj", submeshes=[SubMesh(name="garment", vertices=list(original.vertices),
                                                     faces=list(original.faces))])
    prepared = []

    def prepare(mesh, _snapshot, _path, **kwargs):
        prepared.append(kwargs.get("transfer_transform"))
        return preflight_imported_skin(mesh, bytes(raw), rig(), "target.pac", **kwargs)

    monkeypatch.setattr("cdmw.services.mesh_skinning_preflight.prepare_new_item_skin", prepare)
    # As the import leaves it: weights transferred where the file put the model (over donor 0).
    choices = (SkinningChoice(0, "transfer"),)
    imported, reports = preflight_imported_skin(mesh, bytes(raw), rig(), "target.pac", choices=choices)
    source = ModelImportSource(tmp_path / "source.obj", tmp_path / "source.obj", SceneImportResult(mesh=imported),
                               None, None, preview_mesh=imported, raw_import_mesh=mesh, skinning_target="target.pac",
                               skinning_choices=choices, skinning_reports=reports)
    assert imported.submeshes[0].bone_indices == [(0,)] * len(original.vertices)
    controller.model_import = source
    if moved:
        controller.set_model_placement(ModelPlacement(offset=(3., 0., 0.)))  # now over donor 1 (x=3..4)
    built = []

    def build(_entry, build_source, placement, **_kwargs):
        built.append((list(build_source.scene.mesh.submeshes[0].bone_indices), placement))
        return ModelFiles(b"built")

    monkeypatch.setattr("cdmw.ui.new_item.controller.build_placed_import", build, raising=False)
    assert controller.start_model_apply()
    deadline = time.monotonic() + 5
    while not built and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.001)
    _finish(app, controller)
    assert len(built) == 1 and built[0][1] == controller.model_placement
    if moved:
        assert len(prepared) == 1 and prepared[0] is not None
        assert built[0][0] == [(6,)] * len(original.vertices), "sampled where the model sits now"
        assert source.skinning_transform is not None and controller.model_placement.offset == (3., 0., 0.)
        # A second Apply at the same placement builds straight away.
        assert controller.start_model_apply()
        _finish(app, controller)
        assert len(prepared) == 1 and len(built) == 2
    else:
        assert prepared == [] and built[0][0] == [(0,)] * len(original.vertices)
    assert controller.model_result is not None


@pytest.mark.parametrize("operation", ["skin", "hide"])
@pytest.mark.parametrize("change", ["keep", "keep_then_import", "draft", "discard", "none"])
def test_newer_model_choices_win_over_pending_skin_or_hide(studio, editor, tmp_path, monkeypatch, operation, change):
    import threading
    from cdmw.domain.new_item.spec import ModelSource
    from cdmw.services.new_item_planning import ModelFiles

    app, tab, prepare = _controller_import(studio, editor, tmp_path, monkeypatch)
    controller, source = tab.controller, tab.controller.model_import
    # The shared fixture switches work to async after construction. Cleanup must
    # use the same production mode when hiding retires a leased source.
    controller._model_cleanup_lane._synchronous = False
    scene, reports = source.scene, source.skinning_reports
    previous = ModelFiles(b"previous applied fixture")
    controller.set_imported_model(controller.template_primary_entry(), previous, source.scene)
    release, entered = threading.Event(), threading.Event()
    hidden = ModelFiles(b"hidden fixture")
    stops = []

    def blocked(*args, **kwargs):
        stops.append(kwargs["stop_event"])
        entered.set()
        assert release.wait(3)
        # A completed task may race cancellation; publication must reject it too.
        if operation == "hide":
            return hidden
        kwargs["stop_event"] = threading.Event()
        return prepare(*args, **kwargs)

    target = ("cdmw.services.mesh_skinning_preflight.prepare_new_item_skin" if operation == "skin"
              else "cdmw.services.new_item_skinning.hide_variant_geometry")
    monkeypatch.setattr(target, blocked)
    try:
        started = (controller.start_model_skinning((SkinningChoice(0),)) if operation == "skin"
                   else controller.start_hide_model_variant())
        assert started and entered.wait(3)
        if change in {"keep", "keep_then_import"}:
            assert tab.model_panel.keep_model.isEnabled()
            tab.model_panel.keep_model.setChecked(True)
            if change == "keep_then_import":
                tab.model_panel.import_model.setChecked(True)
        elif change == "draft":
            controller.draft.keep_template_physics = True
            controller.invalidate_plan()
        elif change == "discard":
            controller.discard_model()
        if change in {"keep", "keep_then_import", "discard"}:
            assert stops[0].is_set()
    finally:
        release.set()
    _finish(app, controller)
    if change == "none":
        if operation == "skin":
            assert source.scene is not scene and controller.model_result is None
        else:
            assert controller.model_import is None and controller.model_result is hidden
    else:
        assert source.scene is scene and source.skinning_reports is reports
        assert controller.model_result is (None if change == "discard" else previous)
        assert controller.draft.model_source is (ModelSource.TEMPLATE if change in {"keep", "discard"} else ModelSource.IMPORTED)
        if change == "draft":
            assert controller.draft.keep_template_physics


def _noncollinear_pab_bytes(bones) -> bytes:
    import struct

    data = bytearray(b"PAR " + bytes(18))
    struct.pack_into("<H", data, 20, len(bones))
    for index, (name, name_hash) in enumerate(bones):
        x = float(index)
        y = float((index % 3) * 0.5)
        z = float((index // 3) * 0.5)
        bind = (
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            x, y, z, 1.0,
        )
        inv_bind = (
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            -x, -y, -z, 1.0,
        )
        encoded_name = name.encode("ascii")
        data.extend(struct.pack("<IB", name_hash, len(encoded_name)) + encoded_name)
        data.extend(struct.pack("<i", -1))
        data.extend(struct.pack("<16f", *bind))
        data.extend(struct.pack("<16f", *inv_bind))
        data.extend(struct.pack("<16f", *bind))
        data.extend(struct.pack("<16f", *inv_bind))
        data.extend(struct.pack("<3f4f3f", 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0, x, y, z))
    return bytes(data)


def _pac_snapshot(entries_by_path: dict[str, bytes]):
    from collections import defaultdict
    from cdmw.models import ArchiveEntry

    by_path = {}
    by_basename = defaultdict(list)
    for idx, path in enumerate(entries_by_path):
        entry = ArchiveEntry(path=path, pamt_path="0.pamt", paz_file="0.paz", offset=idx * 100,
                             comp_size=len(entries_by_path[path]), orig_size=len(entries_by_path[path]),
                             flags=0, paz_index=0)
        by_path[path.casefold()] = (entry,)
        by_basename[path.rsplit("/", 1)[-1].casefold()].append(entry)

    class _Snap:
        def payload(self, path):
            key = str(path or "").replace("\\", "/").strip("/").casefold()
            for cand_path, data in entries_by_path.items():
                if cand_path.casefold() == key:
                    return data
            raise KeyError(path)

        def entry(self, path):
            key = str(path or "").replace("\\", "/").strip("/").casefold()
            return by_path[key][0]

        def archive_index_maps(self):
            return by_path, dict(by_basename)

    return _Snap()


def test_direct_pac_import_resolves_skeleton_preserves_weights_and_writes_pac(editor, tmp_path):
    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.services.mesh_skinning_preflight import attach_pac_import_skin
    from tests.test_mesh_rust_authoring import _pac_fixture, _with_resolvable_bone_palette

    service, sid, order = editor
    snapshot = service.capture_export_snapshot(sid)
    bones = [(f"bone{i}", 0x12340000 + i) for i in range(8)]
    pab_bytes = _noncollinear_pab_bytes(bones)
    source_pac_bytes = _with_resolvable_bone_palette(_pac_fixture(skinned=True), tuple(bones[i][1] for i in order))
    # Assign distinct non-zero weights on slots 1 and 2 in the source PAC.
    source_raw = bytearray(source_pac_bytes)
    parsed_src = parse_mesh(source_pac_bytes, "src.pac")
    for offset in parsed_src.submeshes[0].source_vertex_offsets:
        source_raw[offset + 20:offset + 28] = (1 | (2 << 10)).to_bytes(4, "little") + (0).to_bytes(4, "little")
        source_raw[offset + 28] = 64
        source_raw[offset + 29] = 191
        source_raw[offset + 39] = 63
    pac_path = tmp_path / "character" / "model" / "1_pc" / "1_phm" / "armor" / "custom_armor.pac"
    pac_path.parent.mkdir(parents=True)
    pac_path.write_bytes(bytes(source_raw))

    # Align target snapshot's original PAC + PAB to the same non-collinear bones.
    target_path = "character/model/1_pc/1_phm/armor/template_armor.pac"
    pab_path = "character/model/1_pc/1_phm/phm_01.pab"
    snap = _pac_snapshot({target_path: snapshot.original_data, pab_path: pab_bytes})

    source = load_model_import_source(pac_path)
    try:
        attached, notes = attach_pac_import_skin(source.scene.mesh, pac_path, snap, target_path)
        assert attached.has_bones
        assert attached.submeshes[0].interchange_skin
        assert attached.submeshes[0].source_vertex_offsets == []
        assert attached.submeshes[0].source_skin_weight_layout == ""
        assert any("resolved" in n.casefold() for n in notes)

        mapped, reports = preflight_imported_skin(attached, snapshot.original_data, attached_skel := parse_pab_for_test(pab_bytes, pab_path), target_path)
        assert reports[0].policy == "preserve"
        # Export into target PAC format.
        snapshot.mesh.interchange_skeleton = attached_skel
        written = _write(snapshot, mapped).submeshes[0]
        assert dict(zip(written.bone_indices[0], written.bone_weights[0])) == pytest.approx({1: 64 / 255, 2: 191 / 255}, abs=1 / 255)
    finally:
        source.cleanup()


def parse_pab_for_test(data: bytes, path: str):
    from cdmw.modding.skeleton_parser import parse_pab

    return parse_pab(data, path)


def test_direct_pac_import_tiebreaks_custom_path_to_template_and_refuses_conflicting_rig(editor, tmp_path):
    from cdmw.services.mesh_skinning_preflight import attach_pac_import_skin, prepare_new_item_skin
    from tests.test_mesh_rust_authoring import _pac_fixture, _with_resolvable_bone_palette

    service, sid, order = editor
    snapshot = service.capture_export_snapshot(sid)
    bones = [(f"bone{i}", 0x12340000 + i) for i in range(8)]
    pab_phm = _noncollinear_pab_bytes(bones)
    pab_phw = _noncollinear_pab_bytes(bones)
    # Give phw a distinct position on bone1 so rest-joint check detects rig mismatch.
    bones_shifted = [(name, h) for name, h in bones]
    import struct
    pab_phw_ba = bytearray(pab_phw)
    # Shift bone1 (second bone) translation in bind_matrix and position by +5.0 on X.
    bone_stride = 4 + 1 + len(b"bone1") + 4 + 64 * 4 + 40
    bone0_len = 4 + 1 + len(b"bone0") + 4 + 64 * 4 + 40
    off1 = 22 + bone0_len
    bind_off = off1 + 4 + 1 + len(b"bone1") + 4
    struct.pack_into("<f", pab_phw_ba, bind_off + 12 * 4, 6.0)
    struct.pack_into("<f", pab_phw_ba, bind_off + 64 + 12 * 4, -6.0)
    pab_phw = bytes(pab_phw_ba)

    pac_bytes = _with_resolvable_bone_palette(_pac_fixture(skinned=True), tuple(bones[i][1] for i in order))
    phm_pab_path = "character/model/1_pc/1_phm/phm_01.pab"
    phw_pab_path = "character/model/1_pc/2_phw/phw_01.pab"
    phw_target = "character/model/1_pc/2_phw/armor/cd_phw_00_ub_0001.pac"
    snap = _pac_snapshot({phw_target: snapshot.original_data, phm_pab_path: pab_phm, phw_pab_path: pab_phw})

    # Bare/custom path that ties both phm_01 and phw_01 resolves to template's phw_01.
    bare_pac = tmp_path / "custom_bare_armor.pac"
    bare_pac.write_bytes(pac_bytes)
    src_bare = load_model_import_source(bare_pac)
    try:
        attached_bare, _notes = attach_pac_import_skin(src_bare.scene.mesh, bare_pac, snap, phw_target)
        mapped, _reports = prepare_new_item_skin(attached_bare, snap, phw_target)
        assert mapped.has_bones
    finally:
        src_bare.cleanup()

    # Path explicitly naming phm resolves phm_01 and is refused by phw template rest-joint comparison.
    phm_named_pac = tmp_path / "cd_phm_00_ub_0001.pac"
    phm_named_pac.write_bytes(pac_bytes)
    src_phm = load_model_import_source(phm_named_pac)
    try:
        attached_phm, _notes = attach_pac_import_skin(src_phm.scene.mesh, phm_named_pac, snap, phw_target)
        with pytest.raises(ValueError, match="Rest-joint positions|bind frames"):
            prepare_new_item_skin(attached_phm, snap, phw_target)
    finally:
        src_phm.cleanup()


def test_direct_pac_import_handles_rigid_weapon_and_unresolved_transfer_fallback(editor, tmp_path):
    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.services.mesh_skinning_preflight import attach_pac_import_skin
    from tests.test_mesh_rust_authoring import _pac_fixture, _with_resolvable_bone_palette

    service, sid, _order = editor
    snapshot = service.capture_export_snapshot(sid)
    # Rigid single-slot weapon PAC (slot 0, weight 255, no bone palette) on template without .pab.
    rigid_raw = bytearray(_pac_fixture(skinned=True))
    parsed_rigid = parse_mesh(bytes(rigid_raw), "rigid.pac")
    for offset in parsed_rigid.submeshes[0].source_vertex_offsets:
        rigid_raw[offset + 20:offset + 28] = bytes(8)
        rigid_raw[offset + 28:offset + 34] = bytes([255, 0, 0, 0, 0, 0])
        rigid_raw[offset + 39] = 63
    rigid_pac = tmp_path / "weapon_rigid.pac"
    rigid_pac.write_bytes(bytes(rigid_raw))
    weapon_target = "character/model/1_pc/1_phm/weapon/sword_01.pac"
    weapon_snap = _pac_snapshot({weapon_target: snapshot.original_data})

    src_rigid = load_model_import_source(rigid_pac)
    try:
        attached_rigid, notes = attach_pac_import_skin(src_rigid.scene.mesh, rigid_pac, weapon_snap, weapon_target)
        assert not attached_rigid.has_bones
        assert all(not p.bone_indices and not p.source_skin_weight_layout for p in attached_rigid.submeshes)
        assert any("rigid single-slot" in n.casefold() for n in notes)
    finally:
        src_rigid.cleanup()

    # Skinned PAC with non-matching palette refuses preserve and clears weights when transfer is requested.
    foreign_hashes = tuple(0x99990000 + i for i in range(8))
    skinned_pac = tmp_path / "foreign_armor.pac"
    skinned_pac.write_bytes(_with_resolvable_bone_palette(_pac_fixture(skinned=True), foreign_hashes))
    bones = [(f"bone{i}", 0x12340000 + i) for i in range(8)]
    pab_bytes = _noncollinear_pab_bytes(bones)
    armor_target = "character/model/1_pc/1_phm/armor/cd_phm_00_ub_0001.pac"
    armor_snap = _pac_snapshot({armor_target: snapshot.original_data, "character/model/1_pc/1_phm/phm_01.pab": pab_bytes})

    src_foreign = load_model_import_source(skinned_pac)
    try:
        with pytest.raises(ValueError, match="skeleton"):
            attach_pac_import_skin(src_foreign.scene.mesh, skinned_pac, armor_snap, armor_target)
        cleared, notes = attach_pac_import_skin(
            src_foreign.scene.mesh, skinned_pac, armor_snap, armor_target, allow_unresolved_for_transfer=True
        )
        assert not cleared.has_bones
        assert all(not p.bone_indices and not p.interchange_skin for p in cleared.submeshes)
        assert any("transfer" in n.casefold() for n in notes)
    finally:
        src_foreign.cleanup()


def test_new_item_controller_import_pac_retains_interchange_skin_for_skinning_dialog(studio, editor, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QTableWidget
    from cdmw.services.mesh_skinning_preflight import attach_pac_import_skin, preflight_imported_skin
    from tests.test_mesh_rust_authoring import _pac_fixture, _with_resolvable_bone_palette

    app, tab = studio
    service, sid, order = editor
    captured = service.capture_export_snapshot(sid)
    bones = [(f"bone{i}", 0x12340000 + i) for i in range(8)]
    pab_bytes = _noncollinear_pab_bytes(bones)
    pac_path = tmp_path / "imported_armor.pac"
    pac_path.write_bytes(_with_resolvable_bone_palette(_pac_fixture(skinned=True), tuple(bones[i][1] for i in order)))

    entry = tab.controller.template_primary_entry()
    snap = _pac_snapshot({entry.path: captured.original_data, "character/model/1_pc/1_phm/phm_01.pab": pab_bytes})

    monkeypatch.setattr(
        "cdmw.services.mesh_skinning_preflight.attach_pac_import_skin",
        lambda mesh, path, _s, _t, **kw: attach_pac_import_skin(mesh, path, snap, entry.path, **kw),
    )
    monkeypatch.setattr(
        "cdmw.services.mesh_skinning_preflight.prepare_new_item_skin",
        lambda mesh, _s, _t, **kw: preflight_imported_skin(
            mesh, captured.original_data, parse_pab_for_test(pab_bytes, "character/model/1_pc/1_phm/phm_01.pab"),
            entry.path, choices=kw.get("choices", ()), stop_event=kw.get("stop_event"),
        ),
    )

    assert tab.controller.start_model_import(pac_path)
    _finish(app, tab.controller)
    source = tab.controller.model_import
    assert source is not None
    assert source.raw_import_mesh.submeshes[0].interchange_skin
    assert source.skinning_reports and source.skinning_reports[0].policy == "preserve"
    assert tab.model_panel.skinning_button.isEnabled()

    tab.model_panel.skinning_button.click()
    dialog = tab.model_panel._skinning_dialog
    table = dialog.findChild(QTableWidget)
    assert table.cellWidget(0, 1).currentData() == ("preserve", 6)
    combo = table.cellWidget(0, 1)
    transfer_idx = [combo.itemData(i) for i in range(combo.count())].index(("transfer", 6))
    combo.setCurrentIndex(transfer_idx)
    from PySide6.QtWidgets import QDialogButtonBox
    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
    _finish(app, tab.controller)
    assert tab.controller.model_import.skinning_reports[0].policy == "transfer"
    assert tab.controller.model_import.raw_import_mesh.submeshes[0].interchange_skin


def _rigid_single_slot_pac(pac_bytes: bytes) -> bytes:
    from cdmw.modding.mesh_parser import parse_mesh

    raw = bytearray(pac_bytes)
    parsed = parse_mesh(pac_bytes, "rigid.pac")
    for sub in parsed.submeshes:
        for offset in sub.source_vertex_offsets:
            raw[offset + 20:offset + 28] = bytes(8)
            raw[offset + 28:offset + 34] = bytes([255, 0, 0, 0, 0, 0])
            raw[offset + 39] = 63
    return bytes(raw)


def _rigid_single_slot_no_palette_pac(service, sid):
    from tests.test_mesh_rust_authoring import _pac_fixture

    return _rigid_single_slot_pac(_pac_fixture(skinned=True))


def test_sidecar_glb_from_pac_exports_imports_cleanly_for_armor_with_and_without_skeleton(editor, tmp_path):
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.mesh_totals import refresh_mesh_totals
    from cdmw.modding.scene_importer import import_scene_mesh_with_report
    from cdmw.services.mesh_skinning_preflight import (
        attach_pac_import_skin,
        has_authored_skin,
        prepare_new_item_skin,
    )

    service, sid, order = editor
    snapshot = service.capture_export_snapshot(sid)
    bones = [(f"bone{i}", 0x12340000 + i) for i in range(8)]
    pab_bytes = _noncollinear_pab_bytes(bones)
    pab_path = "character/model/1_pc/1_phm/phm_01.pab"
    target_path = "character/model/1_pc/1_phm/armor/template_armor.pac"
    skel = parse_pab_for_test(pab_bytes, pab_path)
    snap = _pac_snapshot({target_path: snapshot.original_data, pab_path: pab_bytes})

    # 1. Sidecar GLB exported WITH skeleton: load_model_import_source keeps GLB format + flip_v and preserves weights.
    mesh_sk = service.working_mesh(sid, clone=True)
    mesh_sk.interchange_skeleton = skel
    for sub in mesh_sk.submeshes:
        sub.bone_indices = [(1, 2)] * len(sub.vertices)
        sub.bone_weights = [(0.25, 0.75)] * len(sub.vertices)
    out_sk = tmp_path / "with_skel"
    paths_sk = export_glb(mesh_sk, out_sk, "armor_with_skel", skeleton=skel, bone_palette=order)
    glb_sk = Path(paths_sk[0])
    assert Path(str(glb_sk) + ".meta.json").is_file()

    src_sk = load_model_import_source(glb_sk)
    try:
        assert str(src_sk.scene.mesh.format).casefold() == "glb"
        assert src_sk.flip_texture_v is True
        assert getattr(src_sk.scene, "uvs_v_flipped", False) is True
        assert not getattr(src_sk.scene.mesh, "_cdmw_obj_sidecar_present", False)
        assert not src_sk.scene.mesh.submeshes[0].source_vertex_map_authority
        attached_sk, notes_sk = attach_pac_import_skin(src_sk.scene.mesh, src_sk.model_path, snap, target_path)
        assert attached_sk is src_sk.scene.mesh and notes_sk == ()
        mapped, _reports = prepare_new_item_skin(attached_sk, snap, target_path)
        snapshot.mesh.interchange_skeleton = skel
        written = _write(snapshot, mapped).submeshes[0]
        assert dict(zip(written.bone_indices[0], written.bone_weights[0])) == pytest.approx({1: 0.25, 2: 0.75}, abs=1 / 255)
    finally:
        src_sk.cleanup()

    # Defense-in-depth: even if attach_pac_import_skin receives a sidecar-attached mesh directly, it never parses GLB as PAC.
    sidecar_scene = import_scene_mesh_with_report(glb_sk, include_external_audit=False, preserve_skinning=True)
    assert str(sidecar_scene.mesh.format).casefold() == "pac"
    assert sidecar_scene.mesh.submeshes[0].source_vertex_map_authority == "target_donor_record"
    cleaned_sk, notes_direct = attach_pac_import_skin(sidecar_scene.mesh, glb_sk, snap, target_path)
    assert cleaned_sk.has_bones
    assert notes_direct == ()
    assert cleaned_sk.submeshes[0].source_vertex_map_authority == ""
    assert cleaned_sk.submeshes[0].source_vertex_offsets == []
    assert not hasattr(cleaned_sk, "_cdmw_obj_sidecar_present")

    # 2. Sidecar GLB exported WITHOUT skeleton: load_model_import_source is unrigged, and direct defense-in-depth clears raw weights.
    mesh_nosk = service.working_mesh(sid, clone=True)
    for sub in mesh_nosk.submeshes:
        sub.bone_indices = [(1, 2)] * len(sub.vertices)
        sub.bone_weights = [(0.5, 0.5)] * len(sub.vertices)
    out_nosk = tmp_path / "no_skel"
    paths_nosk = export_glb(mesh_nosk, out_nosk, "armor_no_skel", skeleton=None)
    glb_nosk = Path(paths_nosk[0])
    assert Path(str(glb_nosk) + ".meta.json").is_file()

    src_nosk = load_model_import_source(glb_nosk)
    try:
        assert not has_authored_skin(src_nosk.scene.mesh)
    finally:
        src_nosk.cleanup()

    sidecar_nosk = import_scene_mesh_with_report(glb_nosk, include_external_audit=False, preserve_skinning=True)
    assert has_authored_skin(sidecar_nosk.mesh)
    cleaned_nosk, notes_nosk = attach_pac_import_skin(sidecar_nosk.mesh, glb_nosk, snap, target_path)
    assert not cleaned_nosk.has_bones
    assert not has_authored_skin(cleaned_nosk)
    assert any("without a glTF rig" in n for n in notes_nosk)


def test_rigged_glb_and_nonrigid_pac_on_static_and_socket_weapon_templates_clear_weights_and_fail_closed_on_wearables(
    studio, editor, tmp_path, monkeypatch
):
    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.modding.skeleton_writer import pab_bone_name_hash
    from cdmw.services.mesh_skinning_preflight import (
        attach_pac_import_skin,
        has_authored_skin,
        prepare_new_item_skin,
        template_skeleton,
    )
    from tests.test_mesh_rust_authoring import _pac_fixture, _with_resolvable_bone_palette
    from tests.test_new_item_variant_rig import (
        MODEL as _VARIANT_RIG_MODEL,
        PREFAB as _VARIANT_RIG_PREFAB,
        _pac as _variant_rig_pac,
        _snapshot as _variant_rig_snapshot,
    )
    from tests.test_mesh_weapon_collisions import weapon_fixture
    from tests.test_pac_short_bone_palette import HEAD as _HEAD_HASH, WEAPON as _WEAPON_HASH, _helmet

    app, tab = studio
    service, sid, order = editor
    snapshot = service.capture_export_snapshot(sid)
    bones = [(f"bone{i}", 0x12340000 + i) for i in range(8)]
    pab_bytes = _noncollinear_pab_bytes(bones)
    phm_pab_path = "character/model/1_pc/1_phm/phm_01.pab"

    # Build a rigged source GLB (export via test helper)
    glb_src = tmp_path / "rigged_weapon.glb"
    glb_mesh = service.working_mesh(sid, clone=True)
    from cdmw.modding.mesh_glb_interchange import export_glb

    exported_glb = export_glb(glb_mesh, tmp_path, "rigged_weapon", skeleton=parse_pab_for_test(pab_bytes, phm_pab_path), bone_palette=order)
    glb_src = Path(exported_glb[0])
    Path(str(glb_src) + ".meta.json").unlink(missing_ok=True)
    loaded = load_model_import_source(glb_src)
    try:
        rigged_mesh = loaded.scene.mesh
        assert has_authored_skin(rigged_mesh)

        # Form 1: unskinned PAC weapon
        unskinned_pac = _pac_fixture(skinned=False)
        w1_path = "character/model/1_pc/1_phm/weapon/unskinned_sword.pac"
        w1_snap = _pac_snapshot({w1_path: unskinned_pac, phm_pab_path: pab_bytes})
        out1, rep1 = prepare_new_item_skin(rigged_mesh, w1_snap, w1_path)
        assert not out1.has_bones and not has_authored_skin(out1) and rep1 == ()
        assert getattr(out1, "_cdmw_static_template_skin_cleared_notes", ())

        # Form 2: rigid single-slot PAC with no bone palette
        rigid_pac = _rigid_single_slot_no_palette_pac(service, sid)
        w2_path = "character/model/1_pc/1_phm/weapon/rigid_sword.pac"
        w2_snap = _pac_snapshot({w2_path: rigid_pac, phm_pab_path: pab_bytes})
        with pytest.raises(ValueError, match="This template has no skeleton"):
            template_skeleton(w2_snap, w2_path)
        out2, rep2 = prepare_new_item_skin(rigged_mesh, w2_snap, w2_path)
        assert not out2.has_bones and not has_authored_skin(out2) and rep2 == ()

        # Form 3: embedded B_Weapon_0001 weapon PAC even WITH phm_01.pab in snapshot!
        emb_weapon_pac = weapon_fixture()
        w3_path = "character/model/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_swd_0001.pac"
        w3_snap = _pac_snapshot({w3_path: emb_weapon_pac, phm_pab_path: pab_bytes})
        with pytest.raises(ValueError, match="This template has no skeleton"):
            template_skeleton(w3_snap, w3_path)
        out3, rep3 = prepare_new_item_skin(rigged_mesh, w3_snap, w3_path)
        assert not out3.has_bones and not has_authored_skin(out3) and rep3 == ()

        # Form 4: 1-entry (B_Weapon_0001,) short palette weapon PAC (real in-place decoded 1-bone palette)
        w4_pac = _rigid_single_slot_pac(_helmet((_WEAPON_HASH,)))
        w4_path = "character/model/1_pc/1_phm/weapon/cd_phm_01_sword_0288.pac"
        w4_snap = _pac_snapshot({w4_path: w4_pac})
        out4, _rep4 = prepare_new_item_skin(rigged_mesh, w4_snap, w4_path)
        assert not out4.has_bones and not has_authored_skin(out4)

        # Form 5: socket-attached weapon with non-rigid tassel submesh + _attachedSocketName prefab
        w5_snap = _variant_rig_snapshot()
        prefab_bytes = w5_snap.payload(_VARIANT_RIG_PREFAB)
        out5, _rep5 = prepare_new_item_skin(rigged_mesh, w5_snap, _VARIANT_RIG_MODEL, attachment_prefab_data=prefab_bytes)
        assert not out5.has_bones and not has_authored_skin(out5)

        # Non-rigid multi-slot .pac imported onto static weapon template clears weights too.
        foreign_pac = tmp_path / "foreign_multi.pac"
        foreign_pac.write_bytes(_with_resolvable_bone_palette(_pac_fixture(skinned=True), tuple(0x99990000 + i for i in range(8))))
        src_pac = load_model_import_source(foreign_pac)
        try:
            pac_out, pac_notes = attach_pac_import_skin(src_pac.scene.mesh, foreign_pac, w3_snap, w3_path)
            assert not pac_out.has_bones and not has_authored_skin(pac_out)
            assert any("static/rigid attachment" in n for n in pac_notes)
        finally:
            src_pac.cleanup()

        # Fail-closed guard 1: multi-bone wearable PAC whose .pab is missing STILL raises!
        missing_armor_path = "character/model/1_pc/1_phm/armor/cd_phm_00_ub_0001.pac"
        missing_armor_snap = _pac_snapshot({missing_armor_path: snapshot.original_data})
        with pytest.raises(ValueError, match="This template has no skeleton"):
            prepare_new_item_skin(rigged_mesh, missing_armor_snap, missing_armor_path)

        # Fail-closed guard 2: 1-bone helmet (Bip01 Head) whose .pab is missing STILL raises!
        helmet_pac = _rigid_single_slot_pac(_helmet((_HEAD_HASH,)))
        missing_helmet_path = "character/model/1_pc/2_phw/hel/cd_phw_00_hel_00_0151.pac"
        missing_helmet_snap = _pac_snapshot({missing_helmet_path: helmet_pac})
        with pytest.raises(ValueError, match="This template has no skeleton"):
            prepare_new_item_skin(rigged_mesh, missing_helmet_snap, missing_helmet_path)
    finally:
        loaded.cleanup()

    # Controller flow: rigged GLB imported onto socket-attached weapon clears skinning_target and runs fitted_placement.
    real_snap = tab.controller.snapshot

    class _WeaponSnapProxy:
        def __getattr__(self, name):
            return getattr(real_snap, name)

        def has_entry(self, path):
            return path in w5_snap.entries

        def payload(self, path):
            return w5_snap.payload(path)

        def entry(self, path):
            return w5_snap.entry(path)

        def archive_index_maps(self):
            return w5_snap.archive_index_maps()

    monkeypatch.setattr(tab.controller, "snapshot", _WeaponSnapProxy())
    monkeypatch.setattr(tab.controller, "_active_variant", (_VARIANT_RIG_PREFAB, _VARIANT_RIG_MODEL))
    monkeypatch.setattr(tab.controller, "template_primary_entry", lambda: w5_snap.entry(_VARIANT_RIG_MODEL))
    assert tab.controller.start_model_import(glb_src)
    _finish(app, tab.controller)
    imp = tab.controller.model_import
    assert imp is not None
    assert imp.skinning_target == ""
    assert imp.skinning_reports == ()
    assert not imp.raw_import_mesh.has_bones
    assert not tab.model_panel.skinning_button.isEnabled()
    assert any("static/rigid attachment" in n for n in imp.notes)


def test_unskinned_obj_import_for_wearable_warns_visibly_and_reports_template_transfer(
    studio, editor, tmp_path, monkeypatch
):
    from cdmw.domain.mesh.skin_policy import SkinningPartReport
    from cdmw.services.new_item_planning import ModelFiles

    app, tab = studio
    service, sid, _order = editor
    snapshot = service.capture_export_snapshot(sid)
    obj_path = tmp_path / "custom_outfit.obj"
    obj_path.write_text(
        "v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\nf 1/1 2/2 3/3\n",
        encoding="utf-8",
    )

    # Weapon / non-wearable template does not emit the wearable unskinned weights warning.
    assert tab.controller.start_model_import(obj_path, skin_policy="preserve")
    _finish(app, tab.controller)
    assert tab.controller.model_import is not None
    assert tab.controller.model_import.unskinned_weights_warning == ""
    assert tab.model_panel.import_problem.isHidden()

    target_path = "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_00_0170.pac"
    prefab_path = "character/bin__/prefab/1_pc/02_phw/armor/9_upperbody/cd_phw_00_ub_00_0170.prefab"
    armor_snap = _pac_snapshot({target_path: snapshot.original_data, prefab_path: b""})
    real_snap = tab.controller.snapshot

    class _WearableSnapProxy:
        def __getattr__(self, name):
            return getattr(real_snap, name)

        def has_entry(self, path):
            return str(path or "").replace("\\", "/").strip("/").casefold() in armor_snap.archive_index_maps()[0]

        def payload(self, path):
            return armor_snap.payload(path)

        def entry(self, path):
            return armor_snap.entry(path)

        def archive_index_maps(self):
            return armor_snap.archive_index_maps()

    monkeypatch.setattr(tab.controller, "snapshot", _WearableSnapProxy())
    monkeypatch.setattr(tab.controller, "_template_is_wearable", lambda: True)
    monkeypatch.setattr(tab.controller, "_active_variant", (prefab_path, target_path))
    monkeypatch.setattr(tab.controller, "template_primary_entry", lambda: armor_snap.entry(target_path))

    # Importing OBJ under Keep imported weights surfaces a visible warning and Import details note.
    assert tab.controller.start_model_import(obj_path, skin_policy="preserve")
    _finish(app, tab.controller)
    source = tab.controller.model_import
    assert source is not None
    assert source.unskinned_weights_warning == "obj"
    assert not tab.model_panel.import_problem.isHidden()
    assert tab.model_panel.retry_transfer_button.isHidden()
    assert "OBJ files do not store bone weights or an armature" in tab.model_panel.import_problem_note.plain_text()
    assert "OBJ files do not store bone weights or an armature" in tab.model_panel.model_status.plain_text()

    # Toggling Keep template model hides the warning banner; switching back to Import restores it.
    tab.model_panel.keep_model.setChecked(True)
    assert tab.model_panel.import_problem.isHidden()
    tab.model_panel.import_model.setChecked(True)
    assert not tab.model_panel.import_problem.isHidden()

    # Apply placement summarizes transferred weights when no authored skinning report exists.
    built = ModelFiles(b"built", notes=(
        "Skin weights target 0 (Upper): transferred 120 vertices; surface-distance p95 0.01 (limit 0.05).",
    ))
    tab.controller.set_imported_model(armor_snap.entry(target_path), built, source.scene)
    assert "Weights transferred from the template (120 vertices across 1 target(s))." in tab.model_panel.model_status.plain_text()

    # Choosing explicit skinning via Skin weights... clears the unskinned warning banner.
    monkeypatch.setattr(
        "cdmw.services.mesh_skinning_preflight.prepare_new_item_skin",
        lambda mesh, *_a, **_k: (mesh, (SkinningPartReport(0, "custom", "transfer", target_path),)),
    )
    assert tab.controller.start_model_skinning((SkinningChoice(0, "transfer"),))
    _finish(app, tab.controller)
    assert source.unskinned_weights_warning == ""
    assert tab.model_panel.import_problem.isHidden()

    # Importing OBJ under Transfer from template stays quiet on the banner and explains transfer in details.
    assert tab.controller.start_model_import(obj_path, skin_policy="transfer")
    _finish(app, tab.controller)
    assert tab.controller.model_import is not None
    assert tab.controller.model_import.unskinned_weights_warning == ""
    assert tab.model_panel.import_problem.isHidden()
    assert (
        "Weights: no bone weights in file; Apply placement will transfer weights from the template."
        in tab.model_panel.model_status.plain_text()
    )
