"""Replacement drafts keep saving when their files pass Windows' 260-character limit.

Reported against 0.12.0-alpha.16: with CDMW in a 48-character folder, the saved
replacement files (64-character names) reached 261 characters, so every draft
save failed. The limit is enforced here on every system: a plain path that long
is refused, and only one from ``filesystem_path`` is let through.
"""

from __future__ import annotations

import hashlib
import io
import os
import sys
from pathlib import Path

import pytest

from cdmw.core import filesystem
from cdmw.domain.mesh.replacement import MeshReplacementState, ReplacementFile, ReplacementPart
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services import mesh_history_journal as journal
from cdmw.services import mesh_layer_project_service as projects
from cdmw.services.mesh_replacement_draft import load_replacement_state, save_replacement_state

MAX_PATH = 260
# Install folder, workspace, draft folder and mesh_layers of the report.
REPORTED_PROJECT_LENGTH = 144


@pytest.fixture
def max_path(monkeypatch):
    """Refuse plain paths of 260 characters or more, as Windows does by default."""

    original = filesystem.filesystem_path
    prefix = "\\\\?\\" if os.name == "nt" else "//"

    def extended(path):
        if os.name == "nt":
            return original(path)
        return Path("/" + os.path.abspath(os.fspath(path).replace("//", "/", 1)))

    for module in tuple(sys.modules.values()):
        if module is not None and getattr(module, "filesystem_path", None) is original:
            monkeypatch.setattr(module, "filesystem_path", extended)

    def refused(path) -> bool:
        text = os.fspath(path) if isinstance(path, (str, os.PathLike)) else ""
        return isinstance(text, str) and len(text) >= MAX_PATH and not text.startswith(prefix)

    def guarded(function):
        def call(path, *args, **kwargs):
            if refused(path):
                raise FileNotFoundError(2, "No such file or directory", os.fspath(path))
            return function(path, *args, **kwargs)
        return call

    def guarded_check(function):
        return lambda path: not refused(path) and function(path)

    for owner, name in ((io, "open"), (os, "open"), (os, "stat"), (os, "mkdir"), (os, "scandir"), (os, "unlink")):
        monkeypatch.setattr(owner, name, guarded(getattr(owner, name)))
    # On Windows these ask the system themselves instead of going through os.stat.
    for name in ("isfile", "isdir", "exists"):
        monkeypatch.setattr(os.path, name, guarded_check(getattr(os.path, name)))


def _project_root(tmp_path: Path, length: int) -> Path:
    root = tmp_path
    while len(str(root)) < length:
        missing = length - len(str(root)) - 1
        root = root / ("d" * (missing if missing <= 100 else 60))
    filesystem.filesystem_path(root).mkdir(parents=True)
    assert len(str(root)) == length
    return root


def _state(target_sha: str) -> MeshReplacementState:
    part = ReplacementPart("part-0", 0, ("source-0",), True, "original", "belt.glb",
                           ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)))
    return MeshReplacementState("character/model/belt.pac", target_sha, (part,),
                                dependencies=(ReplacementFile("character/texture/belt.dds", b"DDS payload"),))


def test_replacement_files_save_and_load_at_the_reported_path_length(tmp_path, max_path):
    root = _project_root(tmp_path, REPORTED_PROJECT_LENGTH)
    generation = root / "generation-1797970562000000000-abcdef12"
    generation.mkdir()
    blob = generation / "replacement" / hashlib.sha256(b"DDS payload").hexdigest()
    assert len(str(blob)) == 261
    state = _state("a" * 64)

    payload = save_replacement_state(state, root, generation)
    with pytest.raises(FileNotFoundError):
        blob.read_bytes()  # the limit is really enforced

    assert load_replacement_state(payload, root) == state


@pytest.mark.parametrize("length", (REPORTED_PROJECT_LENGTH, 300))
def test_replacement_draft_generation_survives_a_deep_folder(tmp_path, max_path, length):
    from cdmw.modding.mesh_native_core import (
        close_native_mesh_editor_session, find_native_mesh_core_binary, open_native_mesh_editor_session,
    )

    if find_native_mesh_core_binary() is None:
        pytest.skip("cdmw-mesh-core is not built")
    root = _project_root(tmp_path, length)
    state = _state("b" * 64)
    part = SubMesh(name="belt", material="belt", vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
                   uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)], normals=[(0.0, 0.0, 1.0)] * 3, faces=[(0, 1, 2)],
                   vertex_count=3, face_count=1)
    from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE
    setattr(part, PART_ID_ATTRIBUTE, "part-0")
    mesh = ParsedMesh(path="character/model/belt.pac", format="pac", submeshes=[part], total_vertices=3, total_faces=1)
    assert open_native_mesh_editor_session(mesh, "max-path-draft") is not None
    try:
        descriptor = projects.save_mesh_layer_project(
            session_id="max-path-draft", mesh=mesh, project_path=root / "mesh_layer_project.json",
            source_asset_sha256="b" * 64, layers=[], active_layer_id="base", copy_counter=0,
            mesh_revision=1, layer_revision=0, replacement_state=state,
        )
    finally:
        close_native_mesh_editor_session("max-path-draft", timeout_seconds=2.0)
    generation = descriptor["current_generation"]
    assert journal.generation_size(root, generation) > 0
    journal.write_editor_recovery(root, generation, base_generation="")
    assert journal.read_editor_recovery(root)["digest"] == descriptor["current_generation_manifest_sha256"]

    restored = ParsedMesh(path=mesh.path, format="pac", submeshes=[SubMesh(name="belt", material="belt")])
    loaded = projects.load_mesh_layer_project(
        restored, root / "mesh_layer_project.json", expected_source_asset_sha256="b" * 64)
    assert loaded["replacement_state"] == state
    assert restored.submeshes[0].vertices == part.vertices
