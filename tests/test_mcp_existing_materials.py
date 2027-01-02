"""AI connections: Existing Game Materials MCP tools and per-part replacement apply."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest

from cdmw.modding.mesh_glb_interchange import export_glb
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from tests.test_automation_authoring_commands import editor  # noqa: F401
from tests.test_mcp_area_tools import app, connect, profile, settings  # noqa: F401
from tests.test_mcp_mesh_tool_repairs import answered  # noqa: F401
from tests.test_mesh_existing_materials import _pac_xml_doc

pytestmark = pytest.mark.skipif(os.name != "nt", reason="AI connections are Windows-only")


class _FakeDonorArchive:
    def __init__(self) -> None:
        self.donor_xml_path = "character/modelproperty/1_pc/phm_00/arm/donor_pauldron.pac_xml"
        self.donor_mesh_path = "character/model/1_pc/phm_00/arm/donor_pauldron.pac"
        self.donor_xml = _pac_xml_doc([
            ("DonorPauldronWrapper", "SkinnedMeshStandard_Ver2", "character/texture/donor_p_d.dds", True),
            ("DonorTrimWrapper", "SkinnedMeshStandard", "character/texture/donor_trim_d.dds", False),
        ])
        self.entries = [SimpleNamespace(path=self.donor_xml_path)]

    def index(self):
        return SimpleNamespace(entries=self.entries)

    def entry(self, norm: str):
        norm = norm.lower()
        return next((e for e in self.entries if e.path.lower() == norm), None)

    def read(self, entry) -> bytes:
        if entry.path.lower() == self.donor_xml_path.lower():
            return self.donor_xml.encode("utf-8")
        raise FileNotFoundError(entry.path)


def test_existing_materials_search_wrappers_pick_clear_and_mixed_apply(answered, tmp_path, monkeypatch) -> None:  # noqa: F811
    from cdmw.domain.mesh.replacement import ReplacementFile
    from cdmw.ui.mesh_editor import host_archive_choice, replacement_flow

    editor, mcp = answered, answered.mcp
    fake_archive = _FakeDonorArchive()

    # Without loaded archives, search refuses cleanly.
    monkeypatch.setattr(replacement_flow, "_resident_archive_source", lambda *_a, **_kw: None)
    no_arch = mcp.error("mesh_existing_materials_search", {"query": "donor"})
    assert no_arch["code"] == "unavailable"

    monkeypatch.setattr(replacement_flow, "_resident_archive_source", lambda *_a, **_kw: fake_archive)

    found = mcp.ok("mesh_existing_materials_search", {"query": "pauldron"})
    assert len(found["sources"]) == 1
    assert found["sources"][0]["sidecar_path"] == fake_archive.donor_xml_path

    inspected = mcp.ok("mesh_existing_material_wrappers", {"path": fake_archive.donor_xml_path})
    assert [w["wrapper_name"] for w in inspected["wrappers"]] == ["DonorPauldronWrapper", "DonorTrimWrapper"]
    assert inspected["wrappers"][0]["has_dye_wiring"] is True
    assert inspected["wrappers"][1]["has_dye_wiring"] is False

    # Refuses cleanly before any replacement is pending, and leaves no staged choice behind.
    refused = mcp.error("mesh_replacement_pick_existing_material", {"path": fake_archive.donor_xml_path})
    assert refused["code"] == "invalid_arguments"
    assert host_archive_choice.take_existing_material_choice(editor.ui) is None

    # Export a 2-submesh GLB and import it onto the open session.
    def _sub(name: str, dx: float) -> SubMesh:
        return SubMesh(
            name=name,
            material=name + "_Mat",
            texture="",
            vertices=[(dx, 0.0, 0.0), (dx + 0.2, 0.0, 0.0), (dx, 0.2, 0.0)],
            normals=[(0.0, 0.0, 1.0)] * 3,
            uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
            faces=[(0, 1, 2)],
        )

    export_glb(ParsedMesh(path="kitbash.glb", format="glb", submeshes=[_sub("A", 0.0), _sub("B", 0.5)]),
               str(tmp_path), "kitbash")
    glb_path = tmp_path / "kitbash.glb"

    from cdmw.models import ArchiveEntry

    target_xml_path = "character/modelproperty/1_pc/phm_00/arm/owned-rust-exact.pac_xml"  # the open session's file
    target_mesh_path = "character/model/1_pc/phm_00/arm/target.pac"
    target_xml = _pac_xml_doc([("target", "SkinnedMeshStandard", "character/texture/orig.dds", False)])
    target_entry = ArchiveEntry(target_mesh_path, tmp_path / "0/0.pamt", tmp_path / "0/0.paz", 0, 0, 0, 0, 0)
    editor.ui._current_target_entry = lambda: target_entry
    editor.ui.archive_session_dependencies = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
    import cdmw.services.mesh_replacement_materials as _mrm

    monkeypatch.setattr(
        _mrm,
        "capture_replacement_dependencies",
        lambda *_a, **_kw: (ReplacementFile(target_xml_path, target_xml.encode("utf-8")),),
    )

    imported = mcp.ok("mesh_replacement_import", {"path": str(glb_path), "scope": "entire"})
    assert imported["done"]

    state = mcp.ok("mesh_replacement_state")
    pending = state["pending"]
    assert pending is not None, imported.get("status")
    assert pending["can_apply_existing"] is True
    assert len(pending["existing_parts"]) == 2

    picked = mcp.ok("mesh_replacement_pick_existing_material", {
        "path": fake_archive.donor_xml_path,
        "wrapper_name": "DonorPauldronWrapper",
        "source_index": 0,
    })
    assert picked["selected"]["wrapper_name"] == "DonorPauldronWrapper"
    assert host_archive_choice.take_existing_material_choice(editor.ui) is None

    after_pick = mcp.ok("mesh_replacement_state")["pending"]
    assert after_pick["existing_parts"][0]["wrapper_name"] == "DonorPauldronWrapper"
    assert after_pick["existing_parts"][0]["custom_selected"] is True
    assert after_pick["existing_parts"][1]["wrapper_name"] == ""

    mcp.ok("mesh_replacement_clear_existing_material", {"source_index": 0})
    after_clear = mcp.ok("mesh_replacement_state")["pending"]
    assert after_clear["existing_parts"][0]["wrapper_name"] == ""

    mcp.ok("mesh_replacement_pick_existing_material", {
        "path": fake_archive.donor_xml_path,
        "wrapper_name": "DonorPauldronWrapper",
        "source_index": 0,
    })
    # Both imported parts go onto the one game part, so each needs a game material.
    target_id = after_pick["targets"][0]
    wanted = {"targets": [target_id, target_id], "materials": "original", "part_materials": {target_id: "existing"}}
    refused = mcp.ok("mesh_replacement_apply", wanted)
    assert refused["done"] is False and "Select an existing game material" in refused["message"]
    mcp.ok("mesh_replacement_pick_existing_material", {
        "path": fake_archive.donor_xml_path,
        "wrapper_name": "DonorPauldronWrapper",
        "source_index": 1,
    })
    applied = mcp.ok("mesh_replacement_apply", wanted)
    assert applied["done"], applied.get("message")
