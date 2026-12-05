"""Tests for native Blender-free `.fbx` inspection & sampling via `cdmw-mesh-core` (`ufbx`)."""

from __future__ import annotations

from pathlib import Path

from cdmw.modding.mesh_native_fbx_motion import (
    inspect_native_fbx_motion,
    native_fbx_motion_available,
    sample_native_fbx_motion,
)
from tests.test_paa_motion_rig_slots_and_retarget import _target_bip01_skeleton
from tools.paa_motion.gltf_import import import_mocap_file, inspect_mocap_file
from tools.paa_motion.mocap_cleanup import MocapCleanupOptions
from tools.paa_motion.pose import world_matrices
from tools.paa_motion.retarget import retarget_fbx_to_clip


def _write_two_take_ascii_fbx(path: Path) -> None:
    """Write a minimal valid ASCII FBX 7.4 humanoid rig with PreRotation and 2 takes."""

    content = """; FBX 7.4.0 project file
FBXHeaderExtension:  {
    FBXHeaderVersion: 1003
    FBXVersion: 7400
}
GlobalSettings:  {
    Version: 1000
    Properties70:  {
        P: "UpAxis", "int", "Integer", "",1
        P: "UpAxisSign", "int", "Integer", "",1
        P: "FrontAxis", "int", "Integer", "",2
        P: "FrontAxisSign", "int", "Integer", "",1
        P: "CoordAxis", "int", "Integer", "",0
        P: "CoordAxisSign", "int", "Integer", "",1
        P: "UnitScaleFactor", "double", "Number", "",100
    }
}
Objects:  {
    NodeAttribute: 101, "NodeAttribute::Hips", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 102, "NodeAttribute::Spine", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 103, "NodeAttribute::LeftUpLeg", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 104, "NodeAttribute::LeftLeg", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 105, "NodeAttribute::LeftFoot", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 106, "NodeAttribute::RightUpLeg", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 107, "NodeAttribute::RightLeg", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 108, "NodeAttribute::RightFoot", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 109, "NodeAttribute::LeftArm", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 110, "NodeAttribute::LeftForeArm", "LimbNode" {
        TypeFlags: "Skeleton"
    }
    NodeAttribute: 111, "NodeAttribute::LeftHand", "LimbNode" {
        TypeFlags: "Skeleton"
    }

    Model: 201, "Model::Hips", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",0,96,0
        }
    }
    Model: 202, "Model::Spine", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",0,18,0
        }
    }
    Model: 203, "Model::LeftUpLeg", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",10,-5,0
        }
    }
    Model: 204, "Model::LeftLeg", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",0,-43,0
        }
    }
    Model: 205, "Model::LeftFoot", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",0,-42,0
        }
    }
    Model: 206, "Model::RightUpLeg", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",-10,-5,0
        }
    }
    Model: 207, "Model::RightLeg", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",0,-43,0
        }
    }
    Model: 208, "Model::RightFoot", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",0,-42,0
        }
    }
    Model: 209, "Model::LeftArm", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",18,26,0
            P: "RotationActive", "bool", "", "",1
            P: "PreRotation", "Vector3D", "Vector", "",0,0,-10
        }
    }
    Model: 210, "Model::LeftForeArm", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",28,0,0
        }
    }
    Model: 211, "Model::LeftHand", "LimbNode" {
        Version: 232
        Properties70:  {
            P: "Lcl Translation", "Lcl Translation", "", "A",24,0,0
        }
    }

    AnimationStack: 301, "AnimStack::IdleTake", "" {
        Properties70:  {
            P: "LocalStart", "KTime", "Time", "",0
            P: "LocalStop", "KTime", "Time", "",23093079000
            P: "ReferenceStart", "KTime", "Time", "",0
            P: "ReferenceStop", "KTime", "Time", "",23093079000
        }
    }
    AnimationLayer: 401, "AnimLayer::BaseIdle", "" {
    }
    AnimationCurveNode: 501, "AnimCurveNode::R", "" {
        Properties70:  {
            P: "d|X", "Number", "", "A",0
            P: "d|Y", "Number", "", "A",0
            P: "d|Z", "Number", "", "A",0
        }
    }
    AnimationCurve: 601, "AnimCurve::Z", "" {
        KeyVer: 4008
        KeyTime: *2 {
            a: 0,23093079000
        }
        KeyValueFloat: *2 {
            a: 0.0,5.0
        }
        KeyAttrFlags: *1 {
            a: 2
        }
        KeyAttrDataFloat: *4 {
            a: 0,0,0,0
        }
        KeyAttrRefCount: *1 {
            a: 2
        }
    }

    AnimationStack: 302, "AnimStack::WaveTake", "" {
        Properties70:  {
            P: "LocalStart", "KTime", "Time", "",0
            P: "LocalStop", "KTime", "Time", "",46186158000
            P: "ReferenceStart", "KTime", "Time", "",0
            P: "ReferenceStop", "KTime", "Time", "",46186158000
        }
    }
    AnimationLayer: 402, "AnimLayer::BaseWave", "" {
    }
    AnimationCurveNode: 502, "AnimCurveNode::R", "" {
        Properties70:  {
            P: "d|X", "Number", "", "A",0
            P: "d|Y", "Number", "", "A",0
            P: "d|Z", "Number", "", "A",0
        }
    }
    AnimationCurve: 602, "AnimCurve::Z", "" {
        KeyVer: 4008
        KeyTime: *2 {
            a: 0,46186158000
        }
        KeyValueFloat: *2 {
            a: 0.0,65.0
        }
        KeyAttrFlags: *1 {
            a: 2
        }
        KeyAttrDataFloat: *4 {
            a: 0,0,0,0
        }
        KeyAttrRefCount: *1 {
            a: 2
        }
    }
}
Connections:  {
    C: "OO",201,0
    C: "OO",101,201
    C: "OO",202,201
    C: "OO",102,202
    C: "OO",203,201
    C: "OO",103,203
    C: "OO",204,203
    C: "OO",104,204
    C: "OO",205,204
    C: "OO",105,205
    C: "OO",206,201
    C: "OO",106,206
    C: "OO",207,206
    C: "OO",107,207
    C: "OO",208,207
    C: "OO",108,208
    C: "OO",209,202
    C: "OO",109,209
    C: "OO",210,209
    C: "OO",110,210
    C: "OO",211,210
    C: "OO",111,211

    C: "OO",401,301
    C: "OO",501,401
    C: "OP",501,209, "Lcl Rotation"
    C: "OP",601,501, "d|Z"

    C: "OO",402,302
    C: "OO",502,402
    C: "OP",502,209, "Lcl Rotation"
    C: "OP",602,502, "d|Z"
}
"""
    path.write_text(content, encoding="utf-8")


def test_native_fbx_inspect_multi_take_unicode_and_retarget(tmp_path: Path, monkeypatch) -> None:
    assert native_fbx_motion_available(), "Built cdmw-mesh-core.exe should be present."
    fbx_path = tmp_path / "動作_テ_スト.fbx"
    _write_two_take_ascii_fbx(fbx_path)

    inspected = inspect_native_fbx_motion(fbx_path)
    assert len(inspected.takes) == 2
    assert inspected.takes[0].name == "IdleTake"
    assert inspected.takes[1].name == "WaveTake"
    assert abs(inspected.takes[0].duration - 0.5) < 0.02
    assert abs(inspected.takes[1].duration - 1.0) < 0.02

    # Test sampling take 0 vs take 1.
    s0 = sample_native_fbx_motion(fbx_path, take_index=0, fps=30.0)
    s1 = sample_native_fbx_motion(fbx_path, take_index=1, fps=30.0)
    assert s0.frame_count < s1.frame_count
    assert len(s1.rest_candidates) >= 2  # default + neutral PreRotation candidate

    tgt = _target_bip01_skeleton()
    info = inspect_mocap_file(fbx_path, tgt, animation=1)
    assert info.source_format == "fbx"
    assert info.native_backend.startswith("cdmw_mesh_core")
    assert info.takes == ("IdleTake", "WaveTake")
    assert len(info.mapping) >= 10

    # Import take 1 via `import_mocap_file` without any Blender executable configured.
    monkeypatch.setattr("cdmw.services.fbx_blender_conversion.convert_fbx_to_glb", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("Blender must not be called")))
    report, raw_clip = import_mocap_file(
        fbx_path,
        tgt,
        animation=1,
        cleanup=MocapCleanupOptions(smoothing=0.0, foot_ground_lock=False),
    )
    assert abs(report.clip.duration - 1.0) < 0.05
    hand_idx = next(b.index for b in tgt.bones if b.name == "Bip01 L Hand")
    y_start = world_matrices(tgt, raw_clip, 0.0)[hand_idx][13]
    y_end = world_matrices(tgt, raw_clip, raw_clip.last_frame)[hand_idx][13]
    assert y_end > y_start + 0.25  # +65 deg Z raise lifted the left hand significantly

    # Direct retarget_fbx_to_clip also honors take 0 cleanly.
    r0 = retarget_fbx_to_clip(fbx_path, tgt, animation=0)
    assert abs(r0.clip.duration - 0.5) < 0.05


def test_native_fbx_disabled_triggers_fallback_path(tmp_path: Path, monkeypatch) -> None:
    fbx_path = tmp_path / "disabled.fbx"
    _write_two_take_ascii_fbx(fbx_path)
    monkeypatch.setenv("CDMW_DISABLE_NATIVE_MESH_CORE", "1")
    assert native_fbx_motion_available() is False

    tgt = _target_bip01_skeleton()
    called = []
    monkeypatch.setattr(
        "cdmw.services.fbx_blender_conversion.convert_fbx_to_glb",
        lambda *_a, **_k: called.append(True) or (_ for _ in ()).throw(RuntimeError("fallback reached")),
    )
    try:
        import_mocap_file(fbx_path, tgt, blender_exe="C:/fake/blender.exe")
    except RuntimeError as exc:
        assert "fallback reached" in str(exc)
    assert called == [True]
