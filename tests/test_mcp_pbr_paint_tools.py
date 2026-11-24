"""3D PBR Paint inspected through the AI tools: mesh_pbr_paint_state, mesh_pbr_paint_layers
and mesh_uv_overlap read the shown document and never paint, bake or save."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.mcp.names import READ
from cdmw.services.mesh_pbr_paint_edit import CACHE_DIRNAME, EDIT_DIRNAME, LOCAL_DIRNAME, keep_session_edit
from tests.mcp_rail_helpers import RailClient
from tests.test_mesh_pbr_paint_edit import CACHE_NAME, FIXTURE, _draft

TOOLS = ("mesh.pbr_paint_state", "mesh.pbr_paint_layers", "mesh.uv_overlap")


class _Tab(QWidget):
    def __init__(self, session_root: Path, draft_root: Path | None) -> None:
        super().__init__()
        self.standalone_rust_authoring_session = SimpleNamespace(closed=False)
        self.standalone_rust_ready = True
        self.standalone_rust_session_root = session_root
        self._draft = draft_root
        self._pbr_paint_session_info = {
            "part_index": 1, "part_name": "Gauntlet", "material_name": "cd_gauntlet_01",
            "paint_mode": "Full PBR (Bake Layers)",
            "textures": [{"source_sha256": "a" * 64, "role": "base_color"}],
            "uv_overlap": {"claimed_texels": 121, "overlap_texels": 25, "mirrored_texels": 0,
                           "overlap_fraction": 25 / 121}}
        self._pbr_paint_edit_info = {"l0-p1-full-pbr": {"what": "layers", "layer_count": 2, "tile_count": 3}}
        self._baked_pbr_overrides = {}

    def _live_texture_draft_root(self):
        return self._draft


@pytest.fixture
def painted(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    session_root = tmp_path / "session"
    shutil.copytree(FIXTURE, session_root)
    (session_root / CACHE_DIRNAME).mkdir()
    (session_root / CACHE_DIRNAME / CACHE_NAME).write_bytes(b"CDMWBKM\x01 baked")
    draft = _draft(tmp_path / "drafts", now=time.time())
    tab = _Tab(session_root, draft)
    client = RailClient(tmp_path, window=SimpleNamespace(shell=SimpleNamespace(mesh_editor_tab=tab)))
    yield client, tab, session_root, draft
    tab.deleteLater()


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    return {path.relative_to(root).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns)
            for path in sorted(root.rglob("*")) if path.is_file()}


def test_the_tools_are_read_only_and_listed() -> None:
    from cdmw.mcp.catalogue import typed_tools

    tools = {tool.name: tool for tool in typed_tools()}
    for name in TOOLS:
        assert tools[name].effect == READ and tools[name].built


def test_state_says_whether_the_layers_are_kept_and_what_the_component_is(painted) -> None:
    client, tab, session_root, draft = painted
    before = _snapshot(session_root)
    state = client.ok("mesh.pbr_paint_state")
    assert state["paint_session"]["part_name"] == "Gauntlet"
    assert state["paint_session"]["uv_overlap"]["overlap_texels"] == 25
    assert state["layers"]["state"] == "keeping"  # in the session, not in the draft yet
    assert state["component"] is None
    keep_session_edit(session_root, draft)
    state = client.ok("mesh.pbr_paint_state")
    assert state["layers"]["state"] == "kept" and state["layers"]["parts_in_draft"] == 1
    assert state["component"]["type"] == "pbr_paint_edit"
    assert not any(LOCAL_DIRNAME in item for item in state["component"]["files"])
    assert state["local_cache"]["portable"] is False and state["local_cache"]["files"] == 2
    # Reading changed nothing in the editor's folder.
    assert _snapshot(session_root) == before

    tab._draft = None
    shutil.rmtree(draft / EDIT_DIRNAME)
    assert client.ok("mesh.pbr_paint_state")["layers"]["state"] == "not_kept"


def test_layers_lists_each_kept_part_with_its_layers_and_tiles(painted) -> None:
    client, _tab, session_root, _draft_root = painted
    page = client.ok("mesh.pbr_paint_layers")
    (part,) = page["parts"]
    assert (part["key"], part["from"], part["part"], part["resolution"]) == ("l0-p1-full-pbr", "session", 1, 128)
    assert [(layer["id"], layer["kind"], layer["mask"]) for layer in part["layers"]] == [
        ("paint_1", "paint", "paint_mask"), ("fill_2", "fill", "curvature_edge_wear")]
    assert part["tiles"] == 3 and part["needs_baked_maps"] is True
    assert page["session_tile_files"] == 3
    missing = client.call("mesh.pbr_paint_layers", part=7)
    assert missing["error"]["code"] == "not_found"


def test_uv_overlap_counts_each_part_on_the_working_mesh(painted, monkeypatch) -> None:
    import cdmw.mcp.mesh_tools as mesh_tools

    client, _tab, _session_root, _draft_root = painted
    quad_uv = [(0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75)]
    stacked = SimpleNamespace(name="Stacked", material="m0", uvs=quad_uv + quad_uv,
                              faces=[(0, 1, 2), (0, 2, 3), (4, 5, 6), (4, 6, 7)])
    single = SimpleNamespace(name="Single", material="m1", uvs=quad_uv, faces=[(0, 1, 2), (0, 2, 3)])
    empty = SimpleNamespace(name="Empty", material="m2", uvs=[], faces=[])
    mesh = SimpleNamespace(submeshes=[stacked, single, empty])
    session = SimpleNamespace(shadow_service=SimpleNamespace(working_mesh=lambda _sid: mesh), shadow_session_id="s")
    monkeypatch.setattr(mesh_tools, "_session_of", lambda _call: ({}, session))

    page = client.ok("mesh.uv_overlap", resolution=64)
    rows = {row["name"]: row for row in page["parts"]}
    assert rows["Stacked"]["has_overlap"] and rows["Stacked"]["overlap_texels"] == rows["Stacked"]["claimed_texels"]
    assert rows["Single"]["overlap_texels"] == 0 and rows["Single"]["claimed_texels"] > 0
    assert "no UVs" in rows["Empty"]["note"]
    (only,) = client.ok("mesh.uv_overlap", part=1, resolution=64)["parts"]
    assert only["name"] == "Single"
    assert client.call("mesh.uv_overlap", part=9)["error"]["code"] == "not_found"
    assert np.isclose(rows["Stacked"]["overlap_fraction"], 1.0)


def test_without_a_mesh_editor_the_tools_say_so(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    client = RailClient(tmp_path, window=SimpleNamespace(shell=SimpleNamespace(mesh_editor_tab=None)))
    for name in TOOLS:
        assert client.call(name)["error"]["code"] == "unavailable", name
