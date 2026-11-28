from __future__ import annotations

import json
import struct
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image


def test_texture_editor_service_forwards_mip_alpha_and_directx_normal_space(tmp_path: Path, monkeypatch) -> None:
    from cdmw.core import texture_native
    from cdmw.domain.textures.editor_layers import add_texture_editor_layer
    from cdmw.models import TextureEditorDocument
    from cdmw.services.texture_editor_service import TextureEditorNativeDdsOptions, TextureEditorNativeDdsService

    doc, layers, _layer = add_texture_editor_layer(
        TextureEditorDocument(title="normal_map", width=8, height=8),
        {},
        name="Base",
        initial_pixels=np.full((8, 8, 4), 128, dtype=np.uint8),
    )
    seen_encode: list[dict[str, object]] = []
    seen_decode: list[dict[str, object]] = []

    def fake_encode(png_path, dds_path, **kwargs):
        seen_encode.append(dict(kwargs))
        Path(dds_path).write_bytes(b"DDS " + b"\x00" * 124)
        return {"dxgi_format": "BC5_UNORM", "width": 8, "height": 8, "mip_count": 4, "srgb": False}

    def fake_decode(dds_path, preview_path, **kwargs):
        seen_decode.append(dict(kwargs))
        Image.new("RGBA", (8, 8), (128, 128, 255, 255)).save(preview_path)
        return {"status": "decoded"}

    monkeypatch.setattr(texture_native, "encode_dds_with_directxtex", fake_encode)
    monkeypatch.setattr(texture_native, "decode_dds_preview_with_directxtex", fake_decode)

    out_dds = tmp_path / "out.dds"
    opts = TextureEditorNativeDdsOptions(output_path=out_dds, preset_key="normal", temp_root=tmp_path)
    result = TextureEditorNativeDdsService().preview_compressed(doc, layers, opts)
    assert "mip_alpha_policy" in seen_encode[0]
    assert seen_decode[0]["normal_space"] == "directx"
    assert result.preview_path and result.preview_path.is_file()


def test_texture_native_batch_encode_rejects_protected_root(tmp_path: Path, monkeypatch) -> None:
    from cdmw.core import protected_roots, texture_native

    binary = tmp_path / "cd-texture-dx.exe"
    binary.write_bytes(b"stub")
    src_png = tmp_path / "in.png"
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(src_png)
    protected_dir = tmp_path / "protected_game"
    protected_dir.mkdir()
    out_dds = protected_dir / "out.dds"

    monkeypatch.setattr(texture_native, "find_directxtex_texture_binary", lambda: binary)
    monkeypatch.setattr(protected_roots, "check_writable", lambda p: (_ for _ in ()).throw(ValueError(f"protected: {p}")))
    texture_native.directxtex_texture_failure_reports(clear=True)

    req = texture_native.NativeTextureEncodeRequest(input_path=src_png, output_path=out_dds, dds_format="BC1_UNORM")
    results = texture_native.encode_dds_batch_with_directxtex((req,))
    assert results == {}
    reports = texture_native.directxtex_texture_failure_reports(clear=True)
    assert reports and reports[-1]["reason"] == "protected_path"


def test_archive_entry_package_group_and_root_for_local_entry(tmp_path: Path) -> None:
    from cdmw.domain.archives.filters import archive_entry_game_root, archive_entry_package_group
    from cdmw.models import ArchiveEntry
    from cdmw.services.local_mesh_source import LOCAL_MESH_NOTE_PREFIX

    local = ArchiveEntry(
        path="local/custom.pac",
        pamt_path=Path(),
        paz_file=tmp_path / "custom.pac",
        offset=0,
        comp_size=0,
        orig_size=0,
        flags=0,
        paz_index=0,
        prepared_note=f"{LOCAL_MESH_NOTE_PREFIX} (custom.pac)",
    )
    assert archive_entry_package_group(local) == "local"
    with pytest.raises(ValueError):
        archive_entry_game_root(local)


def test_catalog_rejects_windows_backslash_zip_slip(tmp_path: Path) -> None:
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bad_cdmw = tmp_path / "evil.cdmw"
    with zipfile.ZipFile(bad_cdmw, "w") as zf:
        zf.writestr("..\\..\\outside.pac", b"bad")
    cat = ArchiveMeshCatalog(SimpleNamespace(source=None))
    res = cat.resolve_local_file_for_bridge(str(bad_cdmw), work_dir=tmp_path / "work")
    assert isinstance(res, str) and ("Unsafe" in res or "escape" in res or "escapes" in res)


def test_exporter_write_game_file_and_dmm_mod_check_writable(tmp_path: Path, monkeypatch) -> None:
    from cdmw.core import protected_roots
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter

    with pytest.raises(ValueError, match="Unsupported game output file extension"):
        BlenderDirectExporter.write_game_file(tmp_path / "bad.txt", b"data")

    monkeypatch.setattr(protected_roots, "check_writable", lambda p: (_ for _ in ()).throw(PermissionError("readonly")))
    with pytest.raises(PermissionError, match="readonly"):
        BlenderDirectExporter.write_game_file(tmp_path / "ok.pac", b"data")
    with pytest.raises(PermissionError, match="readonly"):
        BlenderDirectExporter.build_dmm_mod(entries_payloads=[(None, "x.pac", b"1")], output_root=tmp_path, mod_title="M")


def test_controllers_fault_instead_of_wedging_and_daemon_refuses_hub_events(tmp_path: Path, monkeypatch) -> None:
    from cdmw.services.blender_bridge import daemon as bridge_daemon
    from cdmw.services.blender_bridge.animation_controller import (
        AnimationBlenderBridgeController,
        BlenderBridgeAnimationError,
    )
    from cdmw.services.blender_bridge.controller import _HubReturnLinkAdapter
    from tools.paa_motion import gltf as paa_gltf

    # _HubReturnLinkAdapter carries hub mailbox.
    fake_hub_link = SimpleNamespace(
        root=tmp_path,
        private_root=tmp_path,
        bridge_root=tmp_path,
        link_id="hub-01",
        mailbox="hub-mailbox",
    )
    adapter = _HubReturnLinkAdapter(fake_hub_link, {}, SimpleNamespace(seq=1, route="edit", generation=1), lambda *_a, **_k: None)
    assert adapter.mailbox == "hub-mailbox"

    # Animation controller launch failure faults link cleanly instead of staying in launching.
    def failing_launch(_cmd):
        raise RuntimeError("boom launch")

    anim = AnimationBlenderBridgeController(tmp_path / "anim_ws", launch=failing_launch)
    skel = SimpleNamespace(bones=[SimpleNamespace(name="Hips", parent_index=-1, local_matrix=(1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1))])
    clip = SimpleNamespace(last_frame=10, frame_rate=30.0, tracks={}, events=())

    monkeypatch.setattr(paa_gltf, "write_glb", lambda p, *_a, **_kw: Path(p).write_bytes(b"glTF\x02\x00\x00\x00\x0c\x00\x00\x00"))
    with pytest.raises(BlenderBridgeAnimationError, match="boom launch"):
        anim.edit_clip_in_blender(clip, skel, blender="blender.exe", clip_name="test")
    assert anim.link is not None and anim.link.status.state == "faulted"

    # Daemon loop uses ev["kind"] and complete_*_return methods on hub.
    calls = []

    class FakeHub:
        class _Link:
            link_id = "hub-daemon"
            status = SimpleNamespace(state="connected")

        link = _Link()
        dmm_mods_root = ""
        game_root = ""

        def poll(self):
            return [
                {"kind": "hub_mesh_return_ready", "seq": 11},
                {"kind": "new_item_ready", "seq": 12},
                {"kind": "hub_animation_return_ready", "seq": 13},
            ]

        def complete_mesh_return(self, seq, *, outcome, reasons):
            calls.append(("mesh", seq, outcome, reasons))

        def complete_new_item(self, *, accepted, reason):
            calls.append(("new_item", accepted, reason))

        def complete_animation_return(self, seq, *, outcome, reasons):
            calls.append(("anim", seq, outcome, reasons))

        def close(self):
            calls.append(("close",))

        def notify_archives_changed(self):
            pass

    monkeypatch.setattr(bridge_daemon, "BlenderBridgeHub", lambda *_a, **_kw: FakeHub())
    monkeypatch.setattr(bridge_daemon.registry, "live_links", lambda *_a, **_kw: [])
    bridge_daemon.run_bridge_daemon(
        workspace=tmp_path / "daemon_ws",
        max_polls=1,
        sleeper=lambda _t: None,
        alive=lambda _pid: False,
    )
    msg = "Headless bridge daemon cannot apply Blender edits; open CDMW Desktop to accept returned changes."
    assert ("mesh", 11, "refused", [msg]) in calls
    assert ("new_item", False, msg) in calls
    assert ("anim", 13, "refused", [msg]) in calls


def test_blender_bridge_flow_shutdown_and_fbx_rejects_launcher(tmp_path: Path) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from cdmw.services.fbx_blender_conversion import is_blender_executable
    from cdmw.ui.mesh_editor import blender_bridge_flow as flow_mod

    launcher = tmp_path / "blender-launcher.exe"
    launcher.write_bytes(b"stub")
    real = tmp_path / "blender.exe"
    real.write_bytes(b"stub")
    assert is_blender_executable(launcher) is False
    assert is_blender_executable(real) is True

    timer = QTimer()
    timer.start(5000)
    tab = SimpleNamespace(
        _blender_bridge_flow_state=SimpleNamespace(
            controller=None,
            texture_timer=timer,
            texture_pending={"k": ("albedo", [0], None)},
            generation=1,
            worker=None,
            thread=None,
            receiver=None,
            last_state=None,
        )
    )
    prev_tab = flow_mod._HUB.tab
    flow_mod._HUB.tab = tab
    try:
        flow_mod.shutdown(tab)
        assert flow_mod._HUB.tab is None
        assert not timer.isActive()
        assert tab._blender_bridge_flow_state.texture_pending == {}
    finally:
        flow_mod._HUB.tab = prev_tab
        timer.stop()


def test_new_item_painting_fixes(tmp_path: Path, monkeypatch) -> None:
    from cdmw.domain.archives.overlay_merge import _housing_group
    from cdmw.models import ArchiveEntry
    from cdmw.services import new_item_painting as p_mod
    from tests.test_new_item_painting import (
        BIN,
        GROUP,
        HOUSING,
        MESH,
        PAMI,
        PaintingRequest,
        discover_painting_frames,
        encode,
        game_files,
        icon,
        plan_paintings,
        record,
        table,
        text,
    )

    # 1. H1: non-empty top-level-only dir refused.
    top_only = tmp_path / "top_only"
    top_only.mkdir()
    (top_only / "notes.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(p_mod.PaintingPlanError, match="holds files"):
        p_mod.read_painting_mod(top_only)

    # 2. C1 + H7 + H8 + H9: partial DDS flags normalized to 0x201, dynamic dlc_02, provenance & prefab edit check.
    files = game_files()
    files[BIN + "iteminfo.dlc_02.staticinfobody"], files[BIN + "iteminfo.dlc_02.staticinfoheader"] = table(
        [(1990055, files[BIN + "iteminfo.staticinfobody"])], 4
    )
    files[PAMI.lower()] = files[PAMI]

    class FakeProv:
        def capture(self):
            return SimpleNamespace(manifest=lambda: [{"path": "dummy", "sha256": "abc"}])

    def partial_entry(path):
        flags = 0x1701 if str(path).lower().endswith(".dds") else 0x200
        return ArchiveEntry(
            path=path,
            pamt_path=tmp_path / "game" / "0008" / "0.pamt",
            paz_file=tmp_path / "game" / "0008" / "0.paz",
            offset=0,
            comp_size=0,
            orig_size=0,
            flags=flags,
            paz_index=0,
        )

    src = p_mod.PaintingSource(
        entry_of=lambda path: partial_entry(path) if path.lower() in files else None,
        read_game=lambda path: files[path.lower()],
        tables={
            stem: (BIN + stem + ".staticinfobody", BIN + stem + ".staticinfoheader")
            for stem in (
                "iteminfo",
                "iteminfo.dlc_01",
                "iteminfo.dlc_02",
                "gimmickinfo",
                "gimmickinfo.dlc_01",
                "housingobjectinfo",
                "housingobjectgroupinfo",
                "stringinfo",
            )
        },
        item_paloc={lang: f"gamedata/stringtable/binary__/{lang}/item.paloc" for lang in ("eng", "kor")},
        provenance=FakeProv(),
    )
    assert 1990055 in p_mod._keys_of(src, "iteminfo")
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    def fake_parse_pam(_data, filename=""):
        w, h = 0.775, 0.639
        canvas = SubMesh(
            name="c",
            material="cd_in_picture_09",
            vertices=[(-w / 2, h, 0), (w / 2, h, 0), (-w / 2, 0, 0), (w / 2, 0, 0)],
            uvs=[(0.134, 0.003), (0.909, 0.003), (0.134, 0.993), (0.909, 0.993)],
            faces=[(0, 1, 2)],
        )
        wood = SubMesh(
            name="w",
            material="cd_bg_wood_01",
            vertices=[(-0.43, 0.75, 0), (0.43, 0.75, 0), (-0.43, 0, 0)],
            uvs=[(1, 0), (0, 0), (1, 1)],
            faces=[(0, 1, 2)],
        )
        return ParsedMesh(
            path=filename,
            format="pam",
            bbox_min=(-0.428, 0.003, -0.1),
            bbox_max=(0.428, 0.756, 0.0),
            submeshes=[canvas, wood],
        )

    monkeypatch.setattr("cdmw.modding.mesh_parser.parse_pam", fake_parse_pam)
    png_path = tmp_path / "pic.png"
    Image.new("RGBA", (32, 32), (20, 40, 200, 255)).save(png_path)
    plan = plan_paintings(src, discover_painting_frames(src), [PaintingRequest(frame=MESH, picture=png_path, names={"eng": "Blue"})],
                          encode_texture=encode, build_icon=icon)
    dds_additions = [a for a in plan.additions if a.path.lower().endswith(".dds")]
    assert dds_additions and all(a.flags == 0x201 for a in dds_additions)
    assert plan.manifest["sources"] == [{"path": "dummy", "sha256": "abc"}]
    assert plan.source_revision is not None

    # H9: zero-edit prefab raises PaintingPlanError.
    monkeypatch.setattr(
        "cdmw.core.prefab_binary_edit.rewrite_prefab_paths_any_length",
        lambda data, _mapping: SimpleNamespace(data=data, edits=()),
    )
    with pytest.raises(p_mod.PaintingPlanError, match="prefab"):
        plan_paintings(src, discover_painting_frames(src), [PaintingRequest(frame=MESH, picture=png_path, names={"eng": "Blue2"})],
                       encode_texture=encode, build_icon=icon)

    # H7 overlay_merge housingobjectgroupinfo 3-way merge.
    b_row = record("housingobjectgroupinfo", {"_stringKey": text("HousingGroup_Collection_Picture"),
                                              "_key": struct.pack("<H", GROUP),
                                              "_housingObjectInfoList": struct.pack("<IH", 1, HOUSING)})
    a_row = record("housingobjectgroupinfo", {"_stringKey": text("HousingGroup_Collection_Picture"),
                                              "_key": struct.pack("<H", GROUP),
                                              "_housingObjectInfoList": struct.pack("<IHH", 2, HOUSING, 60001)})
    c_row = record("housingobjectgroupinfo", {"_stringKey": text("HousingGroup_Collection_Picture"),
                                              "_key": struct.pack("<H", GROUP),
                                              "_housingObjectInfoList": struct.pack("<IHH", 2, HOUSING, 60002)})
    merged_row = _housing_group(b_row, a_row, c_row, "group")
    from cdmw.core.painting_records import housing_group_members

    assert set(housing_group_members(merged_row)) == {HOUSING, 60001, 60002}

    # M4: distinguish missing binary vs DirectXTex error.
    from cdmw.core import texture_native

    monkeypatch.setattr(texture_native, "encode_dds_with_directxtex", lambda *_a, **_kw: None)
    monkeypatch.setattr(texture_native, "find_directxtex_texture_binary", lambda: Path("cd-texture-dx.exe"))
    monkeypatch.setattr(texture_native, "directxtex_texture_failure_reports", lambda: ({"message": "bad dims"},))
    with pytest.raises(p_mod.PaintingPlanError, match="bad dims"):
        p_mod.encode_picture_with_helper(Image.new("RGBA", (8, 8)), SimpleNamespace(dds_format="BC1_UNORM", width=8, height=8, mip_count=1))


def test_xmldoc_rig_behaviour_posemodifier_and_mocap_worker() -> None:
    from PySide6.QtCore import QObject, QThread
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from cdmw.core.posemodifier_xml import PoseModifierError, parse_posemodifier_xml, set_setting
    from cdmw.workers.mocap_worker import MocapWorkerOwner
    from tools.placement_studio.rig_behaviour import apply_edit, describe_changes, load_rig_behaviour
    from tools.placement_studio.xmldoc import XmlDocument

    # 1. XMLDoc self-closing expansion & whitespace-bounded attribute replace.
    doc = XmlDocument('<Root><SocketList Count="0"/></Root>')
    doc.add_element("Name", '\n  <Socket Name="S1"/>', container="SocketList")
    out = doc.to_bytes().decode("utf-8")
    assert '<SocketList Count="1">' in out and '</SocketList>' in out and '<Socket Name="S1"/>' in out

    attr_doc = XmlDocument('<Socket BoneName="foo" Name="foo"/>')
    attr_doc.set_attribute("Name", "foo", "Name", "bar")
    assert attr_doc.to_bytes().decode("utf-8") == '<Socket BoneName="foo" Name="bar"/>'

    # 2. Structural describe_changes + refuse empty leaf setting.
    xml_bytes = (
        '<PoseModifier>\n'
        '  <PoseModifierDataList Type="LookAt">\n'
        '    <PoseModifierData>\n'
        '      <KeyList><Key>phm_01.pab</Key></KeyList>\n'
        '      <MaxAngle>10</MaxAngle>\n'
        '      <MinAngle>5</MinAngle>\n'
        '    </PoseModifierData>\n'
        '  </PoseModifierDataList>\n'
        '</PoseModifier>'
    ).encode("utf-8")
    parsed = parse_posemodifier_xml(xml_bytes)
    with pytest.raises(PoseModifierError, match="empty"):
        set_setting(parsed, parsed.settings[0], "   ")

    rig = load_rig_behaviour(xml_bytes, "phm_01.pab")
    rig2 = apply_edit(rig, rig.document.settings[0], "123.456")
    rig3 = apply_edit(rig2, rig2.document.settings[1], "99")
    changes = describe_changes(rig, rig3)
    assert len(changes) == 2

    # 3. MocapWorkerOwner uses unparented QThread.
    from PySide6.QtCore import Signal

    class DummyWorker(QObject):
        finished = Signal()

        def run(self) -> None:
            self.finished.emit()

    parent_widget = QObject()
    owner = MocapWorkerOwner(parent_widget)
    t = QThread()
    w = DummyWorker()
    owner._launch(t, w)
    assert t.parent() is None
    t.start()
    import time

    deadline = time.monotonic() + 3.0
    while not t.isFinished() and time.monotonic() < deadline:
        _app.processEvents()
    owner.stop_active()
    for _ in range(10):
        _app.processEvents()
