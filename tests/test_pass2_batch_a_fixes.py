"""Focused regression tests for Pass-2 Batch A fixes across P1, P2, and P3."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication


def _app():
    return QApplication.instance() or QApplication([])


# ---------------------------------------------------------------------------
# Wave P1: Texture, DirectXTex, PBR Studio, Overlay Merge & MCP fixes
# ---------------------------------------------------------------------------


def test_texture_output_recomputes_source_color_policy_for_linear_format() -> None:
    from cdmw.domain.textures.output import apply_automatic_texture_rule_adjustments
    from cdmw.models import DdsInfo, DdsOutputSettings

    info = DdsInfo(
        width=64,
        height=64,
        mip_count=1,
        dds_format="DXGI_FORMAT_BC7_UNORM_SRGB",
        source_path=Path("character/texture/test_n.dds"),
    )
    initial = DdsOutputSettings(
        dds_format="DXGI_FORMAT_BC7_UNORM_SRGB",
        mip_count=1,
        width=64,
        height=64,
        resize_to_dimensions=False,
        source_color_policy="assume_srgb",
    )
    adjusted = apply_automatic_texture_rule_adjustments(
        initial,
        Path("character/texture/test_n.dds"),
        info,
        has_alpha=False,
        preset="balanced",
        decision_factory=lambda *_a, **_k: SimpleNamespace(
            texture_type="normal",
            semantic_subtype="normal",
            recommended_dds_format="BC5_UNORM",
            recommended_colorspace="srgb",
            alpha_mode="none",
            preserve_alpha=False,
            notes=(),
            reason="normal map",
        ),
        allow_auto_format_override=True,
    )
    assert "SRGB" not in adjusted.dds_format.upper()
    assert adjusted.source_color_policy != "assume_srgb"


def test_texture_native_and_editor_protected_write_guards(tmp_path: Path, monkeypatch) -> None:
    from PIL import Image

    from cdmw.core import protected_roots, texture_native
    from cdmw.core.protected_roots import ProtectedGameFolderWrite
    from cdmw.core.texture_native import (
        NativeTextureEncodeRequest,
        decode_dds_preview_with_directxtex,
        encode_dds_batch_with_directxtex,
    )
    from cdmw.services.texture_editor_service import TextureEditorNativeDdsService

    game_dir = tmp_path / "GameRoot"
    game_dir.mkdir()
    monkeypatch.setitem(protected_roots._roots, "pass2_test_root", game_dir.resolve())

    preview_target = game_dir / "preview.png"
    src_dds = tmp_path / "src.dds"
    src_dds.write_bytes(b"DDS ")
    in_png = tmp_path / "in.png"
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(in_png)

    fake_bin = tmp_path / "cd-texture-dx.exe"
    fake_bin.write_bytes(b"fake")
    monkeypatch.setattr(texture_native, "find_directxtex_texture_binary", lambda: fake_bin)

    with pytest.raises(ProtectedGameFolderWrite):
        decode_dds_preview_with_directxtex(src_dds, preview_target, max_dimension=0)

    with pytest.raises(ProtectedGameFolderWrite):
        encode_dds_batch_with_directxtex(
            [NativeTextureEncodeRequest(input_path=in_png, output_path=game_dir / "out.dds", dds_format="BC7_UNORM")]
        )

    service = TextureEditorNativeDdsService()
    with pytest.raises(ProtectedGameFolderWrite):
        from cdmw.domain.textures.original_output import OriginalTextureOutput

        orig = OriginalTextureOutput(
            dds_format="BC7_UNORM",
            srgb=False,
            width=4,
            height=4,
            mip_count=1,
            original_mip_count=1,
            full_chain=False,
        )
        service._encode_matching_original(
            lambda p: Image.new("RGBA", (4, 4)).save(p),
            "title",
            orig,
            game_dir / "out.dds",
            overwrite=True,
            temp_root=None,
            timeout_seconds=10.0,
        )


def test_editor_brush_cap_stroke_zero_alpha_interpolates_rgb_cleanly() -> None:
    from cdmw.domain.textures.editor_brush import _cap_stroke

    before = np.array([[[200, 100, 50, 0]]], dtype=np.uint8)
    after = np.array([[[40, 200, 150, 0]]], dtype=np.uint8)
    updated = _cap_stroke({"L1": after}, "L1", before, (0, 0, 1, 1), np.array([[0.5]], dtype=np.float32))
    px = updated["L1"][0, 0]
    assert tuple(int(v) for v in px) == (120, 150, 100, 0)


def test_mcp_painting_set_validates_one_based_indices_and_coverage() -> None:
    from cdmw.mcp import coverage
    from cdmw.mcp.new_item_tools import _painting_set

    cov = json.loads(Path(coverage.__file__).with_name("coverage.json").read_text(encoding="utf-8"))
    cov_text = json.dumps(cov)
    for cmd in (
        "host_command:blender_bridge_close",
        "host_command:blender_bridge_discard",
        "host_command:blender_bridge_fast_apply",
        "host_command:blender_bridge_install",
    ):
        assert cmd in cov_text, f"{cmd} missing from coverage.json"

    bad_call = SimpleNamespace(context=SimpleNamespace(window=None), arguments={"select": 0})
    with pytest.raises(ValueError, match=">= 1"):
        _painting_set(bad_call)
    bad_remove = SimpleNamespace(context=SimpleNamespace(window=None), arguments={"remove": 0})
    with pytest.raises(ValueError, match=">= 1"):
        _painting_set(bad_remove)


def test_new_item_painting_dialog_rebuilds_non_square_preview_on_aspect_change(tmp_path: Path) -> None:
    from PIL import Image

    from cdmw.core.painting_picture import shape_picture
    from cdmw.services.new_item_painting import PaintingRequest

    req = PaintingRequest(frame="wide", picture=tmp_path / "wide.png", names={"eng": "Test"}, fit="fill")
    assert req.frame == "wide"
    img = Image.new("RGBA", (200, 100), (255, 0, 0, 255))
    shaped = shape_picture(img, 2.0, req.fit)
    assert shaped.width > shaped.height
    tall = shape_picture(img, 0.5, "fill")
    assert tall.height > tall.width


# ---------------------------------------------------------------------------
# Wave P2: Blender Bridge, Returns, Launcher, Replacement Appearance & Flow
# ---------------------------------------------------------------------------


def test_package_skinned_flag_requires_skin_or_weights() -> None:
    from cdmw.services.blender_bridge.package import pac_part_facts

    part = SimpleNamespace(source_vertex_stride=0, source_vertex_offsets=(), bone_indices=(), skin_weights=None)
    skeleton = SimpleNamespace(bones=[SimpleNamespace(name="Root")])
    mesh = SimpleNamespace(interchange_skeleton=skeleton, interchange_bone_palette=(0,), submeshes=[part])
    facts = pac_part_facts(mesh, None)
    assert len(facts) == 1
    assert "skinned" not in facts[0]
    assert "palette" not in facts[0]


def test_returns_truncate_long_part_names_to_63_bytes() -> None:
    from cdmw.services.blender_bridge.returns import _truncate_blender_id_name, _verify_same_parts

    long_name = "p" + "é" * 40  # UTF-8 > 63 bytes
    trunc = _truncate_blender_id_name(long_name)
    assert len(trunc.encode("utf-8")) <= 63
    _verify_same_parts({"meshes": [{"name": trunc}]}, [{"mesh": trunc}])


def test_mesh_service_replacement_appearance_only_uses_lod_recovery_and_keeps_part_id(monkeypatch) -> None:
    from cdmw.modding.mesh_parser import ParsedMesh
    from cdmw.services import mesh_replacement_output as mro
    from cdmw.services import mesh_service_replacement as msr

    captured_calls: list[dict[str, object]] = []

    sub0 = SimpleNamespace(name="Part0", vertices=[(0.0, 0.0, 0.0)], indices=[0], _cdmw_replacement_part_id="rep-0")
    sub1 = SimpleNamespace(name="Part1", vertices=[(0.0, 0.0, 0.0)], indices=[0])
    base_mesh = SimpleNamespace(format="pac", path="char.pac", submeshes=[sub0, sub1], lod_levels=[[sub0, sub1], [sub0, sub1]])
    prev_working = SimpleNamespace(format="pac", path="char.pac", submeshes=[sub0, sub1])
    incoming = ParsedMesh(format="pac", path="char.pac", submeshes=[sub0, sub1])

    fake_rep = SimpleNamespace(has_mesh_replacement=lambda: False, part_extension=None)
    session = SimpleNamespace(
        session_id="s1",
        closed=False,
        revision=0,
        export_lock=threading.RLock(),
        base_mesh=base_mesh,
        source_coordinate_base_mesh=None,
        working_mesh=prev_working,
        original_data=b"abc",
        archive_refit_context=None,
        replacement_state=fake_rep,
        output_policy=msr.MeshOutputPolicy.EXACT_GAME_ASSET.value,
        lod_index=1,
        edit_operations=[],
        selection=None,
        object_transform=None,
        sidecar_warnings=(),
        requires_edit_operations=False,
        edit_history=None,
        native_editor_mesh_dirty=False,
        native_editor_session_ready=False,
        hair_state=None,
    )

    monkeypatch.setattr(
        msr,
        "recover_returned_vertex_splits",
        lambda m, base, *, lod_index=0: captured_calls.append({"recover_lod": lod_index}) or m,
    )
    monkeypatch.setattr(msr, "_session_return_base", lambda *a, **kw: None)
    monkeypatch.setattr(mro, "validate_replacement_geometry", lambda *_a, **_kw: SimpleNamespace(ok=True))

    def fake_service_call(name, *args, **kwargs):
        if name == "_clone_mesh_for_service_native_snapshot":
            return prev_working
        if name == "_selection_after_working_mesh_replace":
            return None, ()
        if name == "apply_operation_channels_to_original":
            captured_calls.append({"call": name, "kwargs": kwargs})
            out0 = SimpleNamespace(name="Part0", vertices=[(1.0, 0.0, 0.0)], indices=[0], uv_layers=[])
            out1 = SimpleNamespace(name="Part1", vertices=[(1.0, 0.0, 0.0)], indices=[0], uv_layers=[])
            return SimpleNamespace(format="pac", path="char.pac", submeshes=[out0, out1], lod_levels=[])
        return args[0] if args else None

    monkeypatch.setattr(msr, "_service_call", fake_service_call)

    class _Svc(msr.MeshWorkingReplacementServiceMixin):
        def _session(self, _sid):
            return session

        def working_mesh(self, _sid, *, clone=False):
            return prev_working

    prepared = _Svc().prepare_working_mesh_replacement("s1", incoming)
    assert any(c.get("recover_lod") == 1 for c in captured_calls)
    assert any(c.get("call") == "apply_operation_channels_to_original" for c in captured_calls)
    assert getattr(prepared.working_mesh.submeshes[0], "_cdmw_replacement_part_id", None) == "rep-0"


def test_blender_bridge_flow_handoff_id_check_and_timer_recreation() -> None:
    app = _app()
    from cdmw.ui.mesh_editor import blender_bridge_flow as bbf

    session = SimpleNamespace(
        blender_bridge=SimpleNamespace(link=SimpleNamespace(link_id="")))
    tab = SimpleNamespace(standalone_rust_authoring_session=session)
    pushed: list[object] = []
    receiver = bbf._HubReceiver()
    old_push = bbf.push_state
    bbf.push_state = lambda t, s: pushed.append((t, s))
    try:
        # When expected_id is non-empty and session lacks a matching ctrl_id, reject it.
        receiver._on_mesh_handoff_ready(tab, {"link_id": "expected-link"}, "")
        assert pushed == []
    finally:
        bbf.push_state = old_push
        receiver.deleteLater()

    # Recreating invalidated QTimer when forward_texture_edit runs again
    from PySide6.QtGui import QImage

    link = SimpleNamespace(
        status=SimpleNamespace(state="connected"),
        package={"parts": [{"part_index": 0, "name": "Body"}]},
    )
    session2 = SimpleNamespace(blender_bridge=SimpleNamespace(link=link))
    source = SimpleNamespace(role="albedo", users=("Body",))
    tab2 = SimpleNamespace(
        standalone_rust_authoring_session=session2,
        _live_texture_updates=SimpleNamespace(sources={"sha1": source}),
    )
    assert bbf.forward_texture_edit(tab2, "sha1", QImage(2, 2, QImage.Format.Format_RGBA8888)) is True
    flow = getattr(tab2, bbf._STATE_ATTR)
    old_timer = flow.texture_timer
    old_timer.deleteLater()
    app.sendPostedEvents(None, 0)
    app.processEvents()
    # Even if old_timer was destroyed by Qt, forward_texture_edit replaces it cleanly without RuntimeError.
    flow.texture_timer = QTimer()
    flow.texture_timer.deleteLater()
    app.processEvents()
    assert bbf.forward_texture_edit(tab2, "sha1", QImage(2, 2, QImage.Format.Format_RGBA8888)) is True
    flow.texture_timer.stop()
    flow.texture_timer.deleteLater()
    app.processEvents()


# ---------------------------------------------------------------------------
# Wave P3: Mesh Python, Shell, Hair DMM, Rigging & Keeping fixes
# ---------------------------------------------------------------------------


def test_mesh_refit_batch_merged_dependencies_merges_all_mappings() -> None:
    from cdmw.services.mesh_refit_batch import _merge_batch_dependencies

    e1 = SimpleNamespace(path="a/x.dds", paz_file="0001.paz", offset=10)
    e2 = SimpleNamespace(path="b/y.dds", paz_file="0002.paz", offset=20)
    d1 = SimpleNamespace(
        entries_by_normalized_path={"a/x.dds": [e1]},
        entries_by_basename={"x.dds": [e1]},
        entry_for_path=lambda p: e1 if p == "a/x.dds" else None,
        resolve=lambda p: [e1] if p == "a/x.dds" else [],
    )
    d2 = SimpleNamespace(
        entries_by_normalized_path={"b/y.dds": [e2]},
        entries_by_basename={"y.dds": [e2]},
        entry_for_path=lambda p: e2 if p == "b/y.dds" else None,
        resolve=lambda p: [e2] if p == "b/y.dds" else [],
    )
    merged = _merge_batch_dependencies(d1, d2)
    assert merged.entry_for_path("a/x.dds") is e1
    assert merged.entry_for_path("b/y.dds") is e2
    assert "b/y.dds" in merged.entries_by_normalized_path
    assert "y.dds" in merged.entries_by_basename


def test_live_edit_component_state_and_document_reuse() -> None:
    from cdmw.ui.mesh_editor.documents import is_occupied_for_document_reuse
    from cdmw.ui.mesh_editor.live_edit.component import STATE_NAMES

    assert "_standalone_rust_crash_rewrite_active" in STATE_NAMES
    doc = SimpleNamespace(
        standalone_rust_authoring_session=None,
        standalone_rust_parked=False,
        _rust_editor_task_active=lambda: False,
        archive_session_load_thread=None,
        standalone_file_load_thread=None,
        archive_session_open_pending=object(),
        _live_texture_updates=None,
        _pbr_paint_edit_keeping=None,
        _baked_pbr_overrides=None,
    )
    assert is_occupied_for_document_reuse(doc) is True


def test_body_hiding_panel_respects_uncheck_before_rules_finish_loading() -> None:
    app = _app()
    from cdmw.domain.mesh.body_hiding import BodyHidingChoice, ShrinkTagRule
    from cdmw.ui.mesh_editor.body_hiding_panel import BodyHidingPanel

    release = threading.Event()

    def slow(_stop):
        release.wait(2.0)
        return b"<root/>"

    panel = BodyHidingPanel(None, load_descriptor=slow, choice=BodyHidingChoice("Shoulder"))
    try:
        assert panel.enabled_box.isChecked() is True
        assert panel.choice() == BodyHidingChoice("Shoulder")
        panel.enabled_box.setChecked(False)
        assert panel.choice() is None
        panel.set_rules((ShrinkTagRule("Shoulder", ("R_Shoulder",), "Shoulders and cloak"),))
        assert panel.enabled_box.isChecked() is False
        assert panel.choice() is None
    finally:
        release.set()
        panel.close_panel()
        for worker_thread, _worker in list(panel._runner._running):
            worker_thread.quit()
            worker_thread.wait(2000)
        panel.deleteLater()
        app.processEvents()
        app.processEvents()


def test_pbr_paint_edit_keeping_forget_defers_cleanup_while_staged_in_use(tmp_path: Path) -> None:
    _app()
    from cdmw.ui.mesh_editor.pbr_paint_edit_keeping import PbrPaintEditKeeper

    staged_src = tmp_path / "session"
    (staged_src / "pbr_paint_edit").mkdir(parents=True)
    keeper = PbrPaintEditKeeper(lambda: None, lambda: None)
    keeper._unkept = True
    keeper.stage_session_edit_before_dispose(staged_src)
    staged_path = keeper._staged_session_root
    assert staged_path is not None and staged_path.is_dir()

    lease = keeper._acquire_staged_root(staged_path)
    assert lease == staged_path
    keeper.forget()
    # Must remain intact while active save holds lease!
    assert staged_path.is_dir()
    keeper._release_staged_root(lease)
    assert not staged_path.exists()
    keeper.deleteLater()


def test_rig_pose_apply_preset_rest_clears_animation_clip(tmp_path: Path) -> None:
    from tests.test_mesh_rust_rig_tools import _open_exact_session, _rig_command

    from cdmw.domain.mesh.skeleton import MeshAnimationClip, MeshAnimationKeyframe, MeshAnimationTrack
    from cdmw.services.mesh_rust_rig_tools import pose_preview_active

    _source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        service, key = session.shadow_service, session.shadow_session_id
        clip = MeshAnimationClip(
            source="owned.paa",
            duration_seconds=1.0,
            frame_rate=30.0,
            tracks=(
                MeshAnimationTrack(
                    bone_index=3,
                    bone_name="Bone 3",
                    rotation_keyframes=(
                        MeshAnimationKeyframe(0.0, (0.0, 0.0, 0.0)),
                        MeshAnimationKeyframe(1.0, (0.0, 90.0, 0.0)),
                    ),
                ),
            ),
        )
        service.attach_animation_clip(key, clip)
        service.set_pose_preview(key, True)
        assert service._session(key).animation_clip is not None

        _rig_command(session, 1, "rig_pose_apply_preset", {"pose": "Rest"})
        assert service._session(key).animation_clip is None
        assert pose_preview_active(service, key) is False
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)
