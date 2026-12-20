"""Exercise Mesh Editor draft texture/paint I/O and Rust preview caches with Windows long paths disabled."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from cdmw.core.filesystem import filesystem_path, logical_path, resolve_logical_path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PBR = ROOT / "tests" / "fixtures" / "pbr_paint_edit_session"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows filesystem contract")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (r"\\?\C:\cache\two.dds", r"C:\cache\two.dds"),
        (r"\\?\UNC\server\share\cache\two.dds", r"\\server\share\cache\two.dds"),
        (r"C:\cache\two.dds", r"C:\cache\two.dds"),
    ],
)
def test_logical_path_strips_windows_extended_prefix(source: str, expected: str) -> None:
    assert str(logical_path(source)) == expected


def test_resolve_logical_path_returns_plain_path_beyond_max_path(tmp_path: Path) -> None:
    deep_dir = tmp_path / ("a" * 80) / ("b" * 80) / ("c" * 80)
    deep_file = deep_dir / "target.txt"
    filesystem_path(deep_dir).mkdir(parents=True, exist_ok=True)
    filesystem_path(deep_file).write_text("ok", encoding="utf-8")

    resolved = resolve_logical_path(deep_dir / "sub" / ".." / "target.txt", strict=True)
    assert resolved == deep_file.resolve()
    assert not str(resolved).startswith("\\\\?\\")

    missing = resolve_logical_path(deep_dir / "missing" / ".." / "future.txt", strict=False)
    assert missing == deep_dir / "future.txt"
    assert not str(missing).startswith("\\\\?\\")


@pytest.fixture
def legacy_python(tmp_path: Path) -> Path:
    from PyInstaller.utils.win32 import winmanifest

    executable = tmp_path / "python-legacy.exe"
    shutil.copy2(sys._base_executable, executable)
    manifest = winmanifest.read_manifest_from_executable(str(executable))
    if isinstance(manifest, tuple):
        _, manifest = manifest
    manifest, count = re.subn(
        rb"(<(?:\w+:)?longPathAware\b[^>]*>)true(</(?:\w+:)?longPathAware>)",
        rb"\g<1>false\g<2>",
        manifest,
    )
    assert count == 1
    winmanifest.write_manifest_to_executable(str(executable), manifest)
    return executable


def test_mesh_draft_and_preview_cache_in_legacy_windows_process(tmp_path: Path, legacy_python: Path) -> None:
    env = os.environ.copy()
    env["PYTHONHOME"] = sys.base_prefix
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT), *[p for p in sys.path if "site-packages" in p]))
    env["PATH"] = sys.base_prefix + os.pathsep + env.get("PATH", "")
    env["QT_QPA_PLATFORM"] = "offscreen"
    run = subprocess.run(
        [str(legacy_python), "-X", "utf8", str(Path(__file__).resolve()), "--probe", str(tmp_path)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    result = json.loads(run.stdout)
    assert result["legacy_stat_failed"] is True
    assert result["atomic_write_ok"] is True
    assert result["live_draft_ok"] is True
    assert result["backup_restore_ok"] is True
    assert result["project_io_ok"] is True
    assert result["saved_work_copy_delete_ok"] is True
    assert result["pbr_paint_ok"] is True
    assert result["preview_cache_ok"] is True


def _probe(root: Path) -> None:
    from cdmw.core.atomic_file import atomic_write_bytes
    from cdmw.core.texture_editor_project_io import (
        load_texture_editor_project,
        save_texture_editor_project,
    )
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.models import ArchiveEntry, TextureEditorDocument, TextureEditorLayer
    from cdmw.rendering.native_preview_package_cache import clear_native_preview_package_cache_tiers
    from cdmw.services.mesh_draft_textures import _project_path, _restore_project_backup, load_draft_textures
    from cdmw.services.mesh_live_texture_drafts import (
        LiveDraftEdit,
        forget_live_edits,
        restore_live_edits,
        save_live_edits,
    )
    from cdmw.services.mesh_pbr_paint_edit import (
        CACHE_DIRNAME,
        clear_pbr_paint_edit,
        keep_session_edit,
        read_kept_parts,
        seed_session_edit,
    )
    from cdmw.services.mesh_rust_preview_cache import (
        build_or_lookup_rust_preview_package_with_builder,
        validate_resident_rust_preview_package,
        validate_rust_preview_cache_package,
    )
    from cdmw.services.mesh_rust_preview_package import build_rust_preview_package
    from cdmw.services.mesh_saved_work_service import (
        MeshDraftRequest,
        _copy_draft,
        _remove_owned_draft,
        ensure_session_draft_workspace,
        plan_session_draft,
    )

    # 1. Confirm MAX_PATH really is enforced in this subprocess.
    deep_file = root / ("p" * 80) / ("q" * 80) / ("r" * 80) / "probe.bin"
    atomic_write_bytes(deep_file, b"payload")
    assert not str(deep_file).startswith("\\\\?\\")
    legacy_stat_failed = False
    try:
        deep_file.stat()
    except OSError:
        legacy_stat_failed = True
    assert legacy_stat_failed

    # The source and the destination of a texture transfer can both exceed MAX_PATH.
    from cdmw.services.mesh_rust_authoring import _atomic_copy_texture_payload, _session_root_identity

    texture_root = deep_file.parent / "session"
    filesystem_path(texture_root).mkdir()
    texture = _atomic_copy_texture_payload(
        texture_root, deep_file, 1, expected_root_identity=_session_root_identity(texture_root)
    )
    assert Path(texture["path"]).name == texture["path"]
    assert filesystem_path(texture_root / texture["path"]).read_bytes() == b"payload"

    # 2. Live texture drafts on a realistic alpha.8 session path (staging PNG > 260 chars even from short roots).
    drafts_root = root / "CrimsonDesertModWorkbench-0.12.0-alpha.8" / "workspace" / "modify_original_sessions"
    mesh_bytes = b"PAR test mesh payload"
    entry = ArchiveEntry(
        "character/model/2_mon/cd_m0001_00_twofeet/cd_m0001_09_pgm/armor_desert/9_upperbody/cd_m0001_00_de_pgm_ub_21014.pac",
        root / "0.pamt",
        root / "0.paz",
        0,
        len(mesh_bytes),
        len(mesh_bytes),
        0,
        0,
    )
    plan = plan_session_draft(
        drafts_root,
        entry,
        source_sha256=hashlib.sha256(mesh_bytes).hexdigest(),
        request=MeshDraftRequest(display_name="Bounty Hunter Armor"),
    )
    manifest_path = ensure_session_draft_workspace(plan, mesh_bytes)
    draft_dir = manifest_path.parent
    filesystem_path(plan.project_path.parent).mkdir(parents=True, exist_ok=True)
    filesystem_path(plan.project_path).write_text('{"format":"mesh_layer_project_v1"}', encoding="utf-8")

    rng = np.random.default_rng(7)
    edited = rng.integers(0, 256, size=(8, 8, 4), dtype=np.uint8)
    key = "a" * 64
    game_tex = "character/texture/cd_phm_00_jacket_0273_00_01_01.dds"
    assert save_live_edits(draft_dir, [LiveDraftEdit(key, "base", game_tex, edited, original_format="BC7_UNORM_SRGB")]) == (key,)
    (restored,) = restore_live_edits(draft_dir)
    assert restored.problem == "" and restored.rgba is not None
    assert np.array_equal(restored.rgba, edited)
    assert len(load_draft_textures(draft_dir)) == 1

    # Direct project save/load + backup recovery on the same deep key folder.
    from cdmw.services.mesh_draft_textures import draft_texture_key

    tex_key = draft_texture_key(key, "base")
    project_file = _project_path(draft_dir, tex_key)
    saved_doc = save_texture_editor_project(
        TextureEditorDocument(
            title="jacket",
            width=8,
            height=8,
            active_layer_id="l1",
            layers=(TextureEditorLayer("l1", "Edited texture", "layers/edited.png"),),
        ),
        {"l1": edited},
        project_file,
    )
    assert saved_doc.project_path == project_file.resolve() or not str(saved_doc.project_path).startswith("\\\\?\\")
    loaded_doc, loaded_pixels, _floating = load_texture_editor_project(project_file)
    assert np.array_equal(loaded_pixels["l1"], edited)
    assert not str(loaded_doc.project_path).startswith("\\\\?\\")

    # Simulate an incomplete publish backup and recover via _restore_project_backup.
    assets_dir = project_file.parent / f"{project_file.stem}_assets"
    backup_proj = project_file.parent / f".{project_file.name}.tx1.backup"
    backup_assets = project_file.parent / f".{assets_dir.name}.tx1.backup"
    shutil.copy2(filesystem_path(project_file), filesystem_path(backup_proj))
    shutil.copytree(filesystem_path(assets_dir), filesystem_path(backup_assets))
    filesystem_path(project_file).write_text("{corrupt", encoding="utf-8")
    restored_backup = _restore_project_backup(project_file, load_texture_editor_project)
    assert restored_backup is not None and np.array_equal(restored_backup[1]["l1"], edited)

    # 3. Saved work copy + delete on deep draft containing saved live textures.
    copied_draft = drafts_root / "copied-draft"
    _copy_draft(draft_dir, copied_draft, None)
    assert restore_live_edits(copied_draft)[0].rgba is not None
    _remove_owned_draft(drafts_root, copied_draft)
    assert not filesystem_path(copied_draft).exists()

    forget_live_edits(draft_dir, [(key, "base")])
    assert restore_live_edits(draft_dir) == ()

    # 4. 3D PBR Paint keep + read + seed + clear on a deep draft.
    pbr_session = root / ("session_" + "s" * 70)
    shutil.copytree(filesystem_path(FIXTURE_PBR), filesystem_path(pbr_session))
    filesystem_path(pbr_session / CACHE_DIRNAME).mkdir(parents=True, exist_ok=True)
    filesystem_path(pbr_session / CACHE_DIRNAME / "l0-p1-full-pbr-0123456789abcdef.bkm").write_bytes(b"CDMWBKM")
    pbr_draft = drafts_root / ("deep_pbr_" + "d" * 60)
    filesystem_path(pbr_draft).mkdir(parents=True, exist_ok=True)
    filesystem_path(pbr_draft / "modify_original_workspace.json").write_text(
        json.dumps({"format": "cdmw_modify_original_workspace_v1", "updated_at": 1.0}),
        encoding="utf-8",
    )
    kept_pbr = keep_session_edit(pbr_session, pbr_draft)
    assert kept_pbr.parts == 1 and not kept_pbr.problems
    assert len(read_kept_parts(pbr_draft)) == 1
    pbr_reopen = root / ("reopen_" + "r" * 70)
    filesystem_path(pbr_reopen).mkdir(parents=True, exist_ok=True)
    seeded = seed_session_edit(pbr_draft, pbr_reopen)
    assert seeded.parts == 1 and not seeded.problems
    clear_pbr_paint_edit(pbr_draft)
    assert not filesystem_path(pbr_draft / "pbr_paint_edit").exists()

    # 5. Rust preview package build + validation + cache hit + clear past 260 chars.
    cache_root = root / ("CrimsonDesertModWorkbench_User_" + "c" * 30) / "workspace" / "cache" / "preview" / "models"
    submesh = SubMesh(
        name="armor",
        material="mat0",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        faces=[(0, 1, 2)],
        vertex_count=3,
        face_count=1,
    )
    mesh = ParsedMesh(
        path="character/model/test.pac",
        format="pac",
        bbox_min=(0.0, 0.0, 0.0),
        bbox_max=(1.0, 1.0, 0.0),
        submeshes=[submesh],
        total_vertices=3,
        total_faces=1,
        has_uvs=True,
    )
    pkg = build_or_lookup_rust_preview_package_with_builder(
        cache_root=cache_root,
        archive_identity="long-path-probe",
        builder=lambda out_dir: build_rust_preview_package(mesh, output_package_dir=out_dir),
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=32 * 1024 * 1024,
    )
    assert len(str(pkg.manifest_path)) > 260
    assert not str(pkg.package_dir).startswith("\\\\?\\")
    ok_res, missing_res = validate_resident_rust_preview_package(pkg.package_dir)
    assert ok_res, missing_res
    ok_full, missing_full = validate_rust_preview_cache_package(pkg.package_dir)
    assert ok_full, missing_full
    pkg2 = build_or_lookup_rust_preview_package_with_builder(
        cache_root=cache_root,
        archive_identity="long-path-probe",
        builder=lambda _out_dir: (_ for _ in ()).throw(AssertionError("cache miss")),
        cache_mode="balanced",
        max_bytes=64 * 1024 * 1024,
        target_bytes=32 * 1024 * 1024,
    )
    assert pkg2.package_dir == pkg.package_dir
    clear_native_preview_package_cache_tiers(cache_root)
    assert not filesystem_path(pkg.package_dir).exists()

    print(
        json.dumps(
            {
                "legacy_stat_failed": legacy_stat_failed,
                "atomic_write_ok": True,
                "live_draft_ok": True,
                "backup_restore_ok": True,
                "project_io_ok": True,
                "saved_work_copy_delete_ok": True,
                "pbr_paint_ok": True,
                "preview_cache_ok": True,
            }
        )
    )


if __name__ == "__main__":
    _probe(Path(sys.argv[2]))
