"""Tests for native .pac_xml material transplanting, ExistingGameMaterialRef draft v19, and Apply."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from cdmw.core.pac_xml_material_transplant import (
    list_pac_xml_materials,
    transplant_pac_xml_materials,
)
from cdmw.domain.mesh.replacement import (
    ExistingGameMaterialRef,
    MeshReplacementState,
    ReplacementFile,
    ReplacementPart,
)
from cdmw.modding.mesh_glb_interchange import export_glb
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services.mesh_existing_materials import inspect_import_material_provenance
from cdmw.services.mesh_replacement_draft import load_replacement_state, save_replacement_state
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session
from tests.test_mesh_rust_replacement import command


def _pac_xml_doc(wrappers: list[tuple[str, str, str, bool]]) -> str:
    blocks = []
    for name, shader, dds_path, dyeable in wrappers:
        dye_param = (
            '      <MaterialParameterBool StringItemID="_dyeingEnable" ItemID="99" _name="dyeingEnable" _value="true" Index="1" />\n'
            '      <MaterialParameterTexture StringItemID="_colorBlendingMaskTexture" ItemID="100" _name="colorBlendingMaskTexture" Index="2">\n'
            '        <ResourceReferencePath_ITexture Name="_value" _path="character/texture/mask_cb.dds" />\n'
            '      </MaterialParameterTexture>\n'
            if dyeable
            else ""
        )
        blocks.append(
            f'  <SkinnedMeshMaterialWrapper Name="wrapper" _subMeshName="{name}">\n'
            f'    <Material Name="_resourceMaterial" _materialName="{shader}">\n'
            f'      <MaterialParameterTexture StringItemID="_diffuseTexture" ItemID="1" _name="diffuseTexture" Index="0">\n'
            f'        <ResourceReferencePath_ITexture Name="_value" _path="{dds_path}" />\n'
            f'      </MaterialParameterTexture>\n'
            f'{dye_param}'
            f'    </Material>\n'
            f'  </SkinnedMeshMaterialWrapper>'
        )
    return "<PacXml>\n" + "\n".join(blocks) + "\n</PacXml>\n"


def test_list_and_transplant_pac_xml_materials_preserves_untouched_and_target_names():
    target_xml = _pac_xml_doc([
        ("VestSlot", "SkinnedMeshStandard", "character/texture/vest_orig_d.dds", False),
        ("BeltSlot", "SkinnedMeshStandard_Ver2", "character/texture/belt_orig_d.dds", True),
    ])
    donor_xml = _pac_xml_doc([
        ("DonorArmorPart", "SkinnedMeshStandard_Ver2", "character/texture/donor_armor_d.dds", True),
    ])

    infos = list_pac_xml_materials(donor_xml)
    assert len(infos) == 1
    assert infos[0].wrapper_name == "DonorArmorPart"
    assert infos[0].shader == "SkinnedMeshStandard_Ver2"
    assert infos[0].has_dye_wiring is True
    assert "character/texture/donor_armor_d.dds" in infos[0].texture_paths

    out_xml = transplant_pac_xml_materials(target_xml, {"VestSlot": (donor_xml, "DonorArmorPart")})
    out_infos = {m.wrapper_name: m for m in list_pac_xml_materials(out_xml)}
    assert set(out_infos) == {"VestSlot", "BeltSlot"}
    assert out_infos["VestSlot"].shader == "SkinnedMeshStandard_Ver2"
    assert out_infos["VestSlot"].has_dye_wiring is True
    assert "character/texture/donor_armor_d.dds" in out_infos["VestSlot"].texture_paths
    # Untouched wrapper stayed intact.
    assert "character/texture/belt_orig_d.dds" in out_infos["BeltSlot"].texture_paths

    with pytest.raises(ValueError, match="Donor material wrapper"):
        transplant_pac_xml_materials(target_xml, {"VestSlot": (donor_xml, "MissingWrapper")})


def test_replacement_draft_v19_roundtrip_and_v18_guards(tmp_path):
    ref = ExistingGameMaterialRef(
        source_mesh_path="character/model/1_pc/phm_00/arm/donor.pac",
        sidecar_path="character/modelproperty/1_pc/phm_00/arm/donor.pac_xml",
        wrapper_name="DonorArmorPart",
        shader="SkinnedMeshStandard_Ver2",
        auto_detected=True,
        display_label="donor · DonorArmorPart",
    )
    state = MeshReplacementState(
        target_path="character/model/1_pc/phm_00/arm/target.pac",
        target_sha256="a" * 64,
        parts=(
            ReplacementPart(
                part_id="p0",
                target_index=0,
                source_part_ids=("s:0",),
                included=True,
                material_choice="existing",
                source_label="kitbash.glb",
                import_positions=((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
                import_normals=((0.0, 0.0, 1.0),) * 3,
                existing_material=ref,
            ),
        ),
        revision=2,
        dependencies=(ReplacementFile("character/modelproperty/1_pc/phm_00/arm/target.pac_xml", b"<PacXml/>"),),
    )
    gen_dir = tmp_path / "gen"
    gen_dir.mkdir()
    payload = save_replacement_state(state, tmp_path, gen_dir)
    assert payload["version"] == 19
    loaded = load_replacement_state(payload, tmp_path)
    assert loaded.parts[0].material_choice == "existing"
    assert loaded.parts[0].existing_material == ref

    # Version 18 payload rejecting existing_material / existing choice
    bad_payload = dict(payload, version=18)
    with pytest.raises(ValueError, match="version 19"):
        load_replacement_state(bad_payload, tmp_path)


def test_target_material_suggestions_require_one_unambiguous_name_and_sidecar():
    from cdmw.services.mesh_existing_materials import match_target_game_materials

    mesh = ParsedMesh(path="arm.obj", format="obj", submeshes=[
        SubMesh(name=" vest ", material="unused"),
        SubMesh(name="piece", material="BELT"),
        SubMesh(name="Vest", material="Belt"),
        SubMesh(name="Sleeve"),
        SubMesh(name="Belt.001"),
        SubMesh(name="Strap"),
        SubMesh(name="Shared"),
        SubMesh(name="Vest"),
    ])
    target = ParsedMesh(path="arm.pac", format="pac", submeshes=[
        SubMesh(name="Strap", material="Belt"),
        SubMesh(name="Shared", material="Vest"),
        SubMesh(name="Shared", material="Belt"),
    ])
    mesh.submeshes[-1]._cdmw_game_material_provenance = {
        "source_mesh_path": "donor.pac", "wrapper_name": "Elsewhere",
    }
    xml = _pac_xml_doc([(name, "SkinnedMeshStandard", "t.dds", False)
                        for name in ("Vest", " Belt", "Sleeve", "sleeve")])
    file = ReplacementFile("character/modelproperty/arm.pac_xml", xml.encode())
    state = SimpleNamespace(target_path="character/model/arm.pac", dependencies=(file,))
    detected = match_target_game_materials(mesh, target, state)
    assert {i: ref.wrapper_name for i, ref in detected.items()} == {0: "Vest", 1: "Belt", 5: "Belt"}
    assert all(ref.sidecar_path == file.path for ref in detected.values())
    for dependencies in ((), (file, file), (ReplacementFile("other/arm.pac_xml", file.data),),
                         (ReplacementFile(file.path, b""),)):
        state.dependencies = dependencies
        assert match_target_game_materials(mesh, target, state) == {}


def test_retry_does_not_restore_choices_across_source_scope_or_cancel(tmp_path, monkeypatch):
    from tests.test_mesh_cloth_transfer import _session
    from tests.test_pac_cloth_guide_builder import guide_free_pac

    path = tmp_path / "piece.obj"
    original = "o unknown\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
    path.write_text(original)
    with _session(tmp_path, monkeypatch, guide_free_pac(parts=2)) as (session, archive):
        args = {"scope": "entire", "source_path": str(path), **archive}
        initial = command(session, "replacement_choose", args)["state"]["replacement"]["pending"]
        key = initial["targets"][0]["id"]
        for change in ("content", "path", "scope", "cancel"):
            old = session.pending_replacement
            command(session, "replacement_pick_existing_material", {
                "token": old.token, "_existing_material": ExistingGameMaterialRef("v.pac", "v.pac_xml", "Vest"),
                "_existing_xml_text": "<PacXml/>",
            })
            if change == "content":
                path.write_text(original.replace("v 1", "v 2"))
                with pytest.raises(ValueError, match="dependency changed"):
                    command(session, "replacement_apply", {"targets": [key]})
            elif change == "path":
                other = tmp_path / "other.obj"
                other.write_bytes(path.read_bytes())
                args["source_path"] = str(other)
            elif change == "scope":
                args.update(scope="selected", part_ids=[key])
            else:
                command(session, "replacement_cancel")
            command(session, "replacement_choose", args)
            assert session.pending_replacement.mapping_id != old.mapping_id
            assert not session.pending_replacement.selected_existing_materials
            assert not session.pending_replacement.selected_existing_xml


def test_one_renamed_chest_part_does_not_displace_an_exact_match(tmp_path, monkeypatch):
    from tests.test_mesh_cloth_transfer import _session
    from tests.test_pac_cloth_guide_builder import guide_free_pac

    names = [f"guide{i}" for i in range(18)]
    names[1] = "insert"
    path = tmp_path / "chest.obj"
    path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\n" + "".join(
        f"o {name}\nf 1 2 3\n" for name in names))
    with _session(tmp_path, monkeypatch, guide_free_pac(parts=18)) as (session, archive):
        args = {"scope": "entire", "source_path": str(path), **archive}
        pending = command(session, "replacement_choose", args)["state"]["replacement"]["pending"]
        targets = {part["id"]: part["name"] for part in pending["targets"]}
        assert {row["name"]: targets[row["target"]] for row in pending["sources"]} == {
            name: f"guide{i}" for i, name in enumerate(names)
        }


@pytest.mark.parametrize("case", ["shared-wrapper", "unmatched-source", "untouched-part"])
def test_existing_materials_check_every_source_before_merging_slots(tmp_path, monkeypatch, case):
    from tests.test_mesh_cloth_transfer import _session
    from tests.test_pac_cloth_guide_builder import guide_free_pac

    # Separate draw sections 0 and 1 write one XML material.
    source = guide_free_pac(parts=3).replace(b"guide1", b"guide0")
    xml = _pac_xml_doc([(name, "SkinnedMeshStandard", f"character/texture/{name}.dds", False)
                        for name in ("guide0", "guide2")])
    sidecar = ReplacementFile("owned-rust-exact.pac_xml", xml.encode())
    monkeypatch.setattr("cdmw.services.mesh_replacement_materials.capture_replacement_dependencies",
                        lambda *_: (sidecar,))
    path = tmp_path / "chest.obj"
    second = "unknown" if case == "unmatched-source" else "guide2"
    path.write_text(f"v 0 0 0\nv 1 0 0\nv 0 1 0\no guide0\nf 1 2 3\no {second}\nf 1 2 3\n")
    with _session(tmp_path, monkeypatch, source) as (session, archive):
        args = {"scope": "entire", "source_path": str(path), **archive}
        if case == "untouched-part":
            # Only the first and last draw sections are being replaced.
            parts = session.state_payload()["replacement"]["parts"]
            args.update(scope="selected", part_ids=[parts[0]["id"], parts[2]["id"]])
        pending = command(session, "replacement_choose", args)["state"]["replacement"]["pending"]
        keys = [part["id"] for part in pending["targets"]]
        slots = [pending["materials"]["target_slots"][key] for key in keys]
        if case == "untouched-part":
            assert slots == ["guide0", "guide2"]
            targets, reason = keys[::-1], "share a material with an untouched part"
        elif case == "unmatched-source":
            targets, reason = [keys[0]] * 2, "Select an existing game material"
        else:
            assert slots == ["guide0", "guide0", "guide2"]
            targets, reason = keys[:2], "different Existing Game Materials"
        choices = {"materials": "existing", "targets": targets}
        with pytest.raises(ValueError, match=reason):
            command(session, "replacement_apply", choices)
        assert session.pending_replacement.token == pending["token"]
        assert session.shadow_service.session_view(session.shadow_session_id).undo_count == 0

        if case == "untouched-part":
            # Matching a shared slot to itself leaves the untouched sibling alone.
            command(session, "replacement_apply", {**choices, "targets": keys})
            state = session.shadow_service._session(session.shadow_session_id).replacement_state
            assert state.parts[1].material_choice == "original" and state.parts[1].included
            assert next(file.data for file in state.companion_files if file.path == sidecar.path) == sidecar.data
            return

        # A deliberate shared donor works without reimporting.
        command(session, "replacement_pick_existing_material", {
            "token": pending["token"], "source_index": 1,
            "_existing_material": session.pending_replacement.detected_existing_materials[0],
        })
        command(session, "replacement_apply", choices)
        state = session.shadow_service._session(session.shadow_session_id).replacement_state
        assert all(part.existing_material.wrapper_name == "guide0" for part in state.parts if part.included)


def test_named_chest_parts_match_and_survive_retry_after_an_edit(tmp_path, monkeypatch):
    from tests.test_mesh_cloth_transfer import _session
    from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit
    from tests.test_pac_cloth_guide_builder import guide_free_pac

    names = [f"guide{i}" for i in range(18)]
    xml = _pac_xml_doc([(name, "SkinnedMeshStandard", f"character/texture/{name}.dds", False)
                        for name in names])
    sidecar = ReplacementFile("owned-rust-exact.pac_xml", xml.encode())
    monkeypatch.setattr("cdmw.services.mesh_replacement_materials.capture_replacement_dependencies",
                        lambda *_: (sidecar,))
    path = tmp_path / "chest.obj"
    # Identical surfaces in reverse order. Only part names identify the intended slots.
    path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\n" + "".join(
        f"o {name.upper()}\nf 1 2 3\n" for name in reversed(names)))
    with _session(tmp_path, monkeypatch, guide_free_pac(parts=18)) as (session, archive):
        args = {"scope": "entire", "source_path": str(path), **archive}
        pending = command(session, "replacement_choose", args)["state"]["replacement"]["pending"]
        keys = [part["id"] for part in pending["targets"]]
        assert not any(part["cloth"] for part in pending["targets"])
        assert [row["target"] for row in pending["sources"]] == keys[::-1]
        materials = pending["materials"]
        assert materials["default_mode"] == "original"
        assert not materials["has_foreign_provenance"]
        assert [row["wrapper_name"] for row in materials["existing_parts"]] == names[::-1]
        assert all(row["auto_detected"] for row in materials["existing_parts"])
        donor = ExistingGameMaterialRef("vest.pac", "vest.pac_xml", "Vest", "SkinnedMeshStandard")
        donor_xml = _pac_xml_doc([("Vest", donor.shader, "character/texture/vest.dds", False)])
        pick = {"token": pending["token"], "source_index": 0,
                "_existing_material": donor, "_existing_xml_text": donor_xml}
        with monkeypatch.context() as changes:
            def unexpected_rebuild(*_args, **_kwargs):
                pytest.fail("A donor pick should reuse the prepared mesh and material status")

            changes.setattr(type(session.shadow_service), "capture_export_snapshot", unexpected_rebuild)
            changes.setattr("cdmw.services.mesh_rust_replacement._build_imported_material_status", unexpected_rebuild)
            command(session, "replacement_pick_existing_material", pick)
            reset = command(session, "replacement_clear_existing_material",
                            {"token": pending["token"], "source_index": 0})
            assert reset["state"]["replacement"]["pending"]["materials"]["existing_parts"][0]["wrapper_name"] == names[-1]
            assert not session.pending_replacement.selected_existing_xml
            command(session, "replacement_pick_existing_material", pick)

        _apply_position_edit(session)
        with pytest.raises(ValueError, match="mesh changed"):
            command(session, "replacement_apply", {"materials": "existing", "targets": keys[::-1]})
        retry = command(session, "replacement_choose", args)["state"]["replacement"]["pending"]
        assert retry["token"] != pending["token"]
        assert retry["mapping_id"] == pending["mapping_id"]
        assert retry["materials"]["existing_parts"][0]["wrapper_name"] == donor.wrapper_name
        with pytest.raises(ValueError, match="older import"):
            command(session, "replacement_pick_existing_material", pick)
        command(session, "select", {"selection": {"source_indices": [0]}})
        command(session, "replacement_apply", {"materials": "existing", "targets": keys[::-1]})
        state = session.shadow_service._session(session.shadow_session_id).replacement_state
        assert state.parts[-1].existing_material == donor
        assert [row.existing_material.wrapper_name for row in state.parts[:-1]] == names[:-1]
        saved = next(file for file in state.companion_files if file.path == sidecar.path)
        assert list_pac_xml_materials(saved.data.decode())[-1].texture_paths == ("character/texture/vest.dds",)


def test_inspect_provenance_and_rust_existing_material_pick_and_apply(tmp_path):
    source, service, session = _open_exact_session(tmp_path / "session")
    try:
        sess_state = session.shadow_service._session(session.shadow_session_id)
        target_mesh = sess_state.working_mesh
        target_part_name = str(target_mesh.submeshes[0].name or target_mesh.submeshes[0].material or "part_0")
        target_path = str(target_mesh.path)
        target_xml_path = (
            target_path.replace("\\", "/").replace("/model/", "/modelproperty/", 1).rsplit(".", 1)[0] + ".pac_xml"
            if "/model/" in target_path.lower()
            else target_path.rsplit(".", 1)[0] + ".pac_xml"
        )
        # Seed target .pac_xml + donor .pac_xml
        target_xml = _pac_xml_doc([(target_part_name, "SkinnedMeshStandard", "character/texture/orig_d.dds", False)])
        donor_xml_path = "character/modelproperty/1_pc/phm_00/arm/donor_0071.pac_xml"
        donor_mesh_path = "character/model/1_pc/phm_00/arm/donor_0071.pac"
        donor_xml = _pac_xml_doc([("CD_Donor_Vest", "SkinnedMeshStandard_Ver2", "character/texture/donor_d.dds", True)])

        png_path = tmp_path / "baked.png"
        Image.new("RGBA", (4, 4), (120, 90, 60, 255)).save(png_path)
        sub = SubMesh(
            name="ImportedPart",
            material="ImportedMat",
            texture=str(png_path),
            vertices=[(12.0, 3.0, 7.0), (16.0, 3.0, 7.0), (12.0, 5.0, 8.0)],
            normals=[(0.0, 0.0, 1.0)] * 3,
            uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
            faces=[(0, 1, 2)],
        )
        sub._cdmw_game_material_provenance = {
            "version": 1,
            "source_mesh_path": donor_mesh_path,
            "sidecar_path": donor_xml_path,
            "wrapper_name": "CD_Donor_Vest",
            "shader": "SkinnedMeshStandard_Ver2",
            "baked_preview": True,
        }
        import_mesh = ParsedMesh(path="kitbash.glb", format="glb", submeshes=[sub], lod_levels=[[sub]])
        prov_summary = inspect_import_material_provenance(import_mesh, target_mesh_path=target_path)
        assert prov_summary["default_mode"] == "existing"
        assert prov_summary["has_foreign_provenance"] is True
        assert prov_summary["has_baked_preview"] is True

        export_glb(import_mesh, str(tmp_path), "kitbash")
        glb_path = tmp_path / "kitbash.glb"

        from cdmw.models import ArchiveEntry
        entry = ArchiveEntry(target_path, tmp_path / "0009/0.pamt", tmp_path / "0009/0.paz", 0, 0, 0, 0, 0)
        target_xml_entry = SimpleNamespace(path=target_xml_path, basename=target_xml_path.rsplit("/", 1)[-1])
        donor_xml_entry = SimpleNamespace(path=donor_xml_path, basename="donor_0071.pac_xml")
        payloads = {
            target_xml_path.lower(): target_xml.encode("utf-8"),
            donor_xml_path.lower(): donor_xml.encode("utf-8"),
        }

        class _FakeArchiveSource:
            def open(self):
                return SimpleNamespace(entries=(target_xml_entry, donor_xml_entry))

            def read(self, item):
                return payloads[item.path.lower()]

        # Inject target dependency cleanly
        from cdmw.services.mesh_replacement_materials import ReplacementFile as _RF
        import cdmw.services.mesh_replacement_materials as _mrm
        orig_cap = _mrm.capture_replacement_dependencies
        try:
            _mrm.capture_replacement_dependencies = lambda *_a, **_kw: (_RF(target_xml_path, payloads[target_xml_path.lower()]),)
            res = command(session, "replacement_choose", {
                "scope": "entire",
                "source_path": str(glb_path),
                "_archive_entry": entry,
                "_archive_dependencies": SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={}),
            })
        finally:
            _mrm.capture_replacement_dependencies = orig_cap

        mat_status = res["state"]["replacement"]["pending"]["materials"]
        assert mat_status["default_mode"] == "existing"
        assert mat_status["has_baked_preview"] is True
        assert mat_status["can_apply_existing"] is True
        assert mat_status["existing_parts"][0]["wrapper_name"] == "CD_Donor_Vest"

        # Pick explicit override with cached XML and apply in existing mode
        picked_ref = ExistingGameMaterialRef(
            source_mesh_path=donor_mesh_path,
            sidecar_path=donor_xml_path,
            wrapper_name="CD_Donor_Vest",
            shader="SkinnedMeshStandard_Ver2",
            auto_detected=False,
            display_label="donor_0071 · CD_Donor_Vest",
        )
        pick_res = command(session, "replacement_pick_existing_material", {
            "token": session.pending_replacement.token,
            "source_index": 0,
            "_existing_material": picked_ref,
            "_existing_xml_text": donor_xml,
        })
        assert pick_res["state"]["replacement"]["pending"]["materials"]["existing_parts"][0]["custom_selected"] is True
        assert pick_res["state"]["replacement"]["pending"]["materials"]["existing_parts"][0]["dye_status"] == "dyeable"

        clear_res = command(session, "replacement_clear_existing_material", {
            "token": session.pending_replacement.token,
            "source_index": 0,
        })
        assert clear_res["state"]["replacement"]["pending"]["materials"]["existing_parts"][0]["custom_selected"] is False
        assert clear_res["state"]["replacement"]["pending"]["materials"]["existing_parts"][0]["auto_detected"] is True

        # Re-pick with explicit custom ref and apply.
        command(session, "replacement_pick_existing_material", {
            "token": session.pending_replacement.token,
            "source_index": 0,
            "_existing_material": picked_ref,
            "_existing_xml_text": donor_xml,
        })

        key = res["state"]["replacement"]["pending"]["targets"][0]["id"]
        apply_res = command(session, "replacement_apply", {
            "targets": [key],
            "materials": "existing",
        })
        updated_state = session.shadow_service._session(session.shadow_session_id).replacement_state
        assert updated_state.parts[0].material_choice == "existing"
        assert updated_state.parts[0].existing_material == picked_ref
        # Transplanted .pac_xml is in companion_files without duplicating donor DDS
        sidecar_comp = next(f for f in updated_state.companion_files if f.path.lower() == target_xml_path.lower())
        transplanted_infos = list_pac_xml_materials(sidecar_comp.data.decode("utf-8"))
        assert transplanted_infos[0].shader == "SkinnedMeshStandard_Ver2"
        assert "character/texture/donor_d.dds" in transplanted_infos[0].texture_paths
        assert not any(f.path.lower().endswith(".dds") for f in updated_state.companion_files)
    finally:
        session.close()


def test_prepare_existing_and_mixed_materials_transplants_only_existing_and_preserves_original(tmp_path):
    from cdmw.services.mesh_existing_materials import prepare_existing_and_mixed_materials
    from cdmw.services.mesh_replacement_import import compose_import, initial_replacement_state

    orig_xml_path = "character/modelproperty/1_pc/phm_00/arm/target.pac_xml"
    orig_mesh_path = "character/model/1_pc/phm_00/arm/target.pac"
    donor_xml_path = "character/modelproperty/1_pc/phm_00/arm/donor.pac_xml"
    target_xml = _pac_xml_doc([
        ("SlotA", "SkinnedMeshStandard", "character/texture/orig_a.dds", False),
        ("SlotB", "SkinnedMeshStandard", "character/texture/orig_b.dds", False),
    ])
    donor_xml = _pac_xml_doc([
        ("DonorA", "SkinnedMeshStandard_Ver2", "character/texture/donor_a.dds", True),
    ])

    source, _svc, session = _open_exact_session(tmp_path / "sess_mix")
    try:
        # Build a clean 2-part pending mock directly via compose_import / prepare helper
        orig_mesh_obj = ParsedMesh(
            path=orig_mesh_path,
            format="pac",
            submeshes=[
                SubMesh(name="SlotA", material="SlotA", texture="", vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)]),
                SubMesh(name="SlotB", material="SlotB", texture="", vertices=[(0, 0, 1), (1, 0, 1), (0, 1, 1)], normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)]),
            ],
        )
        from cdmw.modding.mesh_pac_builder import build_pac
        orig_bytes = b""  # Test direct XML transplant through prepare_existing_and_mixed_materials
    finally:
        session.close()

    # Use standalone ParsedMesh stub to verify prepare_existing_and_mixed_materials splits choices cleanly.
    import hashlib
    sha = hashlib.sha256(b"dummy").hexdigest()
    state = MeshReplacementState(
        target_path=orig_mesh_path,
        target_sha256=sha,
        parts=(
            ReplacementPart(part_id="p0", target_index=0),
            ReplacementPart(part_id="p1", target_index=1),
        ),
        dependencies=(ReplacementFile(orig_xml_path, target_xml.encode("utf-8")),),
    )
    import cdmw.services.mesh_existing_materials as _mem
    donor_ref = ExistingGameMaterialRef(
        source_mesh_path="character/model/1_pc/phm_00/arm/donor.pac",
        sidecar_path=donor_xml_path,
        wrapper_name="DonorA",
        shader="SkinnedMeshStandard_Ver2",
    )
    pending = SimpleNamespace(
        snapshot=SimpleNamespace(original_data=b"dummy", mesh_revision=1),
        state=state,
        source=SimpleNamespace(mesh=orig_mesh_obj),
        target_part_ids=("p0", "p1"),
        detected_existing_materials={0: donor_ref},
    )
    import cdmw.modding.mesh_parser as _mp
    orig_parse = _mp.parse_mesh
    _mp.parse_mesh = lambda _d, _p: orig_mesh_obj
    try:
        out_files = prepare_existing_and_mixed_materials(
            pending,
            ("p0", "p1"),
            tmp_path,
            part_choices={"p0": "existing", "p1": "original"},
            existing_materials={"p0": donor_ref},
            xml_cache={donor_xml_path: donor_xml},
        )
    finally:
        _mp.parse_mesh = orig_parse

    by_path = {f.path.lower(): f for f in out_files}
    assert orig_xml_path.lower() in by_path
    mats = {m.wrapper_name: m for m in list_pac_xml_materials(by_path[orig_xml_path.lower()].data.decode("utf-8"))}
    assert mats["SlotA"].shader == "SkinnedMeshStandard_Ver2"
    assert "character/texture/donor_a.dds" in mats["SlotA"].texture_paths
    # SlotB kept original!
    assert mats["SlotB"].shader == "SkinnedMeshStandard"
    assert "character/texture/orig_b.dds" in mats["SlotB"].texture_paths


def test_find_existing_material_slot_conflicts_and_apply_block(tmp_path):
    from cdmw.models import ArchiveEntry
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.services.mesh_existing_materials import find_existing_material_slot_conflicts
    from cdmw.services.mesh_replacement_import import prepare_import

    source, _svc, session = _open_exact_session(tmp_path / "sess_conflict")
    try:
        sess_state = session.shadow_service._session(session.shadow_session_id)
        target_mesh = sess_state.working_mesh
        target_part_name = str(target_mesh.submeshes[0].name or target_mesh.submeshes[0].material or "part_0")
        target_mesh_path = str(target_mesh.path)
        target_xml_path = (
            target_mesh_path.replace("\\", "/").replace("/model/", "/modelproperty/", 1).rsplit(".", 1)[0] + ".pac_xml"
            if "/model/" in target_mesh_path.lower()
            else target_mesh_path.rsplit(".", 1)[0] + ".pac_xml"
        )
        target_xml = _pac_xml_doc([(target_part_name, "SkinnedMeshStandard", "character/texture/orig.dds", False)])

        def _make_sub(name, material_name, dx=0.0):
            return SubMesh(
                name=name,
                material=material_name,
                texture="",
                vertices=[(0.0 + dx, 0.0, 0.0), (0.2 + dx, 0.0, 0.0), (0.0 + dx, 0.2, 0.0)],
                normals=[(0.0, 0.0, 1.0)] * 3,
                uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
                faces=[(0, 1, 2)],
            )

        sub_a = _make_sub("DonorA_Part", "DonorA_Mat", 0.0)
        sub_a._cdmw_game_material_provenance = {
            "schema": 1,
            "source_mesh_path": "character/model/1_pc/phm_00/arm/donor_a.pac",
            "sidecar_path": "character/modelproperty/1_pc/phm_00/arm/donor_a.pac_xml",
            "wrapper_name": "DonorAWrapper",
            "shader": "SkinnedMeshStandard_Ver2",
            "texture_slots": ["Diffuse=character/texture/a_d.dds"],
        }
        sub_b = _make_sub("DonorB_Part", "DonorB_Mat", 0.5)
        sub_b._cdmw_game_material_provenance = {
            "schema": 1,
            "source_mesh_path": "character/model/1_pc/phm_00/arm/donor_b.pac",
            "sidecar_path": "character/modelproperty/1_pc/phm_00/arm/donor_b.pac_xml",
            "wrapper_name": "DonorBWrapper",
            "shader": "SkinnedMeshStandard_Fur",
            "texture_slots": ["Diffuse=character/texture/b_d.dds"],
        }
        sub_c = _make_sub("DonorA_Twin", "DonorA_TwinMat", 1.0)
        sub_c._cdmw_game_material_provenance = {
            "schema": 1,
            "source_mesh_path": "character/model/1_pc/phm_00/arm/donor_a.pac",
            "sidecar_path": "character/modelproperty/1_pc/phm_00/arm/donor_a.pac_xml",
            "wrapper_name": "DonorAWrapper",
            "shader": "SkinnedMeshStandard_Ver2",
            "texture_slots": ["Diffuse=character/texture/a_d.dds"],
        }
        merged = ParsedMesh(path="kitbash.glb", format="glb", submeshes=[sub_a, sub_b, sub_c])
        export_glb(merged, tmp_path, name="kitbash_conflict")
        glb_path = tmp_path / "kitbash_conflict.glb"

        # Direct helper check: DonorA + DonorA_Twin onto same target is allowed, DonorA + DonorB conflicts
        entry = ArchiveEntry(target_mesh_path, tmp_path / "0/0.pamt", tmp_path / "0/0.paz", 0, 0, 0, 0, 0)
        snap = session.shadow_service.capture_export_snapshot(session.shadow_session_id)
        pending = prepare_import(
            snap,
            glb_path,
            entry=entry,
            dependencies=(ReplacementFile(target_xml_path, target_xml.encode("utf-8")),),
        )
        tid0 = pending.target_part_ids[0]
        skip_id = ""
        assert find_existing_material_slot_conflicts(
            pending,
            [tid0, skip_id, tid0],
            part_choices={tid0: "existing"},
        ) == []
        conflicts = find_existing_material_slot_conflicts(
            pending,
            [tid0, tid0, tid0],
            part_choices={tid0: "existing"},
        )
        assert len(conflicts) == 1
        assert conflicts[0]["target_id"] == tid0
        assert len(conflicts[0]["donors"]) == 2
        # Switching that target away from existing clears the conflict
        assert find_existing_material_slot_conflicts(
            pending,
            [tid0, tid0, tid0],
            part_choices={tid0: "original"},
        ) == []

        # Full authoring command enforcement: replacement_choose + replacement_apply refuses conflicting donors
        from cdmw.domain.mesh.replacement import ReplacementFile as _RF
        import cdmw.services.mesh_replacement_materials as _mrm
        orig_cap = _mrm.capture_replacement_dependencies
        try:
            _mrm.capture_replacement_dependencies = lambda *_a, **_kw: (_RF(target_xml_path, target_xml.encode("utf-8")),)
            res = command(session, "replacement_choose", {
                "scope": "entire",
                "source_path": str(glb_path),
                "_archive_entry": entry,
                "_archive_dependencies": SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={}),
            })
        finally:
            _mrm.capture_replacement_dependencies = orig_cap
        assert res["state"]["replacement"]["pending"] is not None
        pending_targets = res["state"]["replacement"]["pending"]["targets"]
        first_id = pending_targets[0]["id"]
        with pytest.raises(ValueError, match="different Existing Game Materials"):
            command(session, "replacement_apply", {
                "targets": [first_id] * 3,
                "materials": "existing",
            })
    finally:
        session.close()


def test_first_colour_version_of_the_chosen_item_is_used_for_every_version_of_the_target() -> None:
    """What the picker says about an item with several colour versions."""

    def versions(name: str, textures: list[str]) -> str:
        shader = "SkinnedMeshStandard"
        return "\n".join(
            f'<ModelProperty Index="{index}">\n{_pac_xml_doc([(name, shader, path, True)])}\n</ModelProperty>'
            for index, path in enumerate(textures)
        )

    target = versions("Belt", ["own_0.dds", "own_1.dds", "own_2.dds"])
    donor = versions("Donor", ["red.dds", "blue.dds"])
    out = transplant_pac_xml_materials(target, {"Belt": (donor, "Donor")})
    assert out.count("red.dds") == donor.count("red.dds") * 3
    assert "blue.dds" not in out and "own_" not in out


def test_existing_material_picker_dialog_filters_selects_and_reports_errors(monkeypatch) -> None:
    import os
    import time

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from cdmw.ui.mesh_editor.existing_material_picker_dialog import ExistingMaterialPickerDialog

    app = QApplication.instance() or QApplication([])
    donor_a = _pac_xml_doc([
        ("DonorA_Vest", "SkinnedMeshStandard_Ver2", "character/texture/a_d.dds", True),
        ("DonorA_Trim", "SkinnedMeshStandard", "character/texture/trim_d.dds", False),
    ])
    donor_b = _pac_xml_doc([("DonorB_Pauldron", "SkinnedMeshStandard_Ver2", "character/texture/b_d.dds", True)])

    class _FakeArchive:
        def __init__(self, *, fail_search: bool = False, fail_read: bool = False) -> None:
            self.fail_search = fail_search
            self.fail_read = fail_read
            self.entries = [
                SimpleNamespace(path="character/modelproperty/1_pc/phm_00/arm/donor_a.pac_xml"),
                SimpleNamespace(path="character/modelproperty/1_pc/phm_00/arm/donor_b.pac_xml"),
            ]

        def index(self):
            if self.fail_search:
                raise RuntimeError("index offline")
            return SimpleNamespace(entries=self.entries)

        def entry(self, norm: str):
            norm = norm.lower()
            return next((e for e in self.entries if e.path.lower() == norm), None)

        def read(self, entry) -> bytes:
            if self.fail_read:
                raise RuntimeError("corrupt payload")
            if entry.path.endswith("donor_a.pac_xml"):
                return donor_a.encode("utf-8")
            return donor_b.encode("utf-8")

    monkeypatch.setattr("cdmw.services.blender_bridge.item_names.resolver_for_workspace", lambda *_a, **_kw: None)

    def opened(archive, **options):
        """The window once its list has arrived from the worker thread."""
        window = ExistingMaterialPickerDialog(archive, **options)
        assert window.source_list.count() == 0 and not window.ok_button.isEnabled()
        deadline = time.monotonic() + 20
        while window._runner.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        return window

    dialog = opened(
        _FakeArchive(),
        target_mesh_path="character/model/1_pc/phm_00/arm/target.pac",
    )
    try:
        assert dialog.source_list.count() == 2
        assert dialog.wrapper_list.count() == 2
        assert dialog.ok_button.isEnabled()
        assert dialog.windowTitle() == "Choose Material"
        assert dialog.source_label.text() == "Item (2)" and dialog.wrapper_label.text() == "Material (2)"
        # Names only in the lists; the full path is in the tooltip.
        assert dialog.source_list.item(0).text() == "donor_a"
        assert dialog.source_list.item(0).toolTip().endswith("arm/donor_a.pac_xml")
        # The rest of a material's name, and whether it can be dyed; the shader and textures are in the tooltip.
        assert dialog.wrapper_list.item(0).text() == "Vest · Dyeable"
        assert dialog.wrapper_list.item(1).text() == "Trim · Dye limited"
        assert "DonorA_Vest [SkinnedMeshStandard_Ver2]" in dialog.wrapper_list.item(0).toolTip()
        assert "character/texture/a_d.dds" in dialog.wrapper_list.item(0).toolTip()
        assert dialog.compatibility_label.text() == ""

        dialog.search_edit.setText("donor_b")
        dialog._populate_sources()
        app.processEvents()
        assert dialog.source_list.count() == 1
        assert dialog.wrapper_list.count() == 1

        dialog._accept_current()
        picked = dialog.selected_result()
        assert picked is not None
        ref, xml_text = picked
        assert ref.wrapper_name == "DonorB_Pauldron"
        assert ref.sidecar_path.endswith("donor_b.pac_xml")
        assert "DonorB_Pauldron" in xml_text
    finally:
        dialog.close()
        dialog.deleteLater()

    # An item with several colour versions says that only its first one is used.
    versions = opened(_FakeArchive())
    try:
        assert "colour versions" not in versions.compatibility_label.text()
        monkeypatch.setattr(
            "cdmw.ui.mesh_editor.existing_material_picker_dialog.material_variant_fragments", lambda _xml: ("a", "b", "c"))
        versions.source_list.setCurrentRow(1)
        assert versions.compatibility_label.text() == "Uses the first of 3 colour versions"
        assert "for every version of your item" in versions.compatibility_label.toolTip()
    finally:
        versions.close()
        versions.deleteLater()

    # A named item shows its slot; a longer list than the window shows says so in its count.
    rows = [{"sidecar_path": "a/cd_phm_00_lb_belt_0001.pac_xml", "mesh_path": "a/belt.pac",
             "stem": "cd_phm_00_m0001_00_lb_belt_0001", "display_name": "Iron Belt"},
            {"sidecar_path": "a/cd_x_0002.pac_xml", "mesh_path": "a/x.pac", "stem": "cd_x_0002", "display_name": "cd_x_0002"}]
    monkeypatch.setattr("cdmw.ui.mesh_editor.existing_material_picker_dialog.list_archive_material_sources",
                        lambda *_a, **_kw: rows)
    monkeypatch.setattr("cdmw.ui.mesh_editor.existing_material_picker_dialog._SOURCE_LIMIT", 2)
    named = opened(_FakeArchive())
    try:
        assert named.source_list.item(0).text() == "Iron Belt · Lower Body Belt"
        assert named.source_list.item(1).text() == "x_0002"
        assert named.source_label.text() == "Item (2+)" and "first 2 items" in named.source_label.toolTip()
    finally:
        named.close()
        named.deleteLater()
    monkeypatch.undo()
    monkeypatch.setattr("cdmw.services.blender_bridge.item_names.resolver_for_workspace", lambda *_a, **_kw: None)

    # Closing the window while its list still loads drops the late list.
    closed = ExistingMaterialPickerDialog(_FakeArchive())
    closed.reject()
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        app.processEvents()
    assert closed.source_list.count() == 0
    closed.deleteLater()

    err_search = opened(_FakeArchive(fail_search=True))
    try:
        assert "index offline" in err_search.compatibility_label.text()
        assert not err_search.ok_button.isEnabled()
    finally:
        err_search.close()
        err_search.deleteLater()

    err_read = opened(_FakeArchive(fail_read=True))
    try:
        assert "corrupt payload" in err_read.compatibility_label.text()
        assert not err_read.ok_button.isEnabled()
    finally:
        err_read.close()
        err_read.deleteLater()


def test_search_resident_matching_restore_from_existing_and_mixed_skin_policy(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.mesh_existing_materials import (
        ExistingGameMaterialRef,
        prepare_existing_and_mixed_materials,
        search_archive_material_sources,
    )
    from cdmw.services.mesh_replacement_materials import ReplacementFile

    donor_xml_path = "character/modelproperty/1_pc/phm_00/arm/donor_x.pac_xml"
    donor_xml = _pac_xml_doc([("DonorWrap", "SkinnedMeshStandard_Ver2", "character/texture/donor_x.dds", True)])
    target_xml_path = "character/modelproperty/1_pc/phm_00/arm/target.pac_xml"
    target_xml = _pac_xml_doc([("Slot0", "SkinnedMeshStandard", "character/texture/orig0.dds", False), ("Slot1", "SkinnedMeshStandard", "character/texture/orig1.dds", False)])

    donor_entry = SimpleNamespace(path=donor_xml_path)
    resident_index = SimpleNamespace(
        matching=lambda exts: [donor_entry] if ".pac_xml" in exts else [],
        by_path={donor_xml_path.lower(): donor_entry},
    )
    fake_source = SimpleNamespace(open=lambda: resident_index)
    hits = search_archive_material_sources(fake_source, "donor_x")
    assert len(hits) == 1 and hits[0]["sidecar_path"] == donor_xml_path

    # Switching from "existing" back to "original" restores baseline wrapper, and mixed "existing"+"imported" slices raw_mesh.
    sub0 = SubMesh(name="Slot0", material="Slot0", texture="", vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)])
    sub1 = SubMesh(name="Slot1", material="Slot1", texture="", vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)])
    tgt_mesh = ParsedMesh(path="character/model/1_pc/phm_00/arm/target.pac", format="pac", submeshes=[sub0, sub1])
    src_mesh = ParsedMesh(path="import.glb", format="glb", submeshes=[sub0, sub1])
    raw_mesh = ParsedMesh(path="import.glb", format="glb", submeshes=[sub0, sub1])

    monkeypatch.setattr("cdmw.modding.mesh_parser.parse_mesh", lambda *_a, **_kw: tgt_mesh)
    captured: dict[str, object] = {}

    def _fake_prepare_imported(filtered_pending, targets, *_a, **_kw):
        captured["raw_len"] = len(filtered_pending.raw_mesh.submeshes)
        captured["src_len"] = len(filtered_pending.source.mesh.submeshes)
        captured["targets"] = targets
        return filtered_pending.state.companion_files

    monkeypatch.setattr("cdmw.services.mesh_replacement_materials.prepare_imported_materials", _fake_prepare_imported)

    from dataclasses import dataclass
    import hashlib
    sha = hashlib.sha256(b"pac").hexdigest()
    state = MeshReplacementState(
        target_path="character/model/1_pc/phm_00/arm/target.pac",
        target_sha256=sha,
        parts=(
            ReplacementPart(part_id="p0", target_index=0, material_choice="existing"),
            ReplacementPart(part_id="p1", target_index=1, material_choice="original"),
        ),
        dependencies=(ReplacementFile(target_xml_path, target_xml.encode("utf-8")),),
        companion_files=(ReplacementFile(target_xml_path, target_xml.replace("orig0.dds", "donor_x.dds").encode("utf-8")),),
    )

    @dataclass
    class _FakePending:
        target_part_ids: tuple[str, ...]
        state: MeshReplacementState
        snapshot: object
        source: object
        raw_mesh: object

    pending = _FakePending(
        target_part_ids=("p0", "p1"),
        state=state,
        snapshot=SimpleNamespace(original_data=b"pac"),
        source=SimpleNamespace(mesh=src_mesh),
        raw_mesh=raw_mesh,
    )
    # 1) Switch p0 from "existing" back to "original", p1 to "imported":
    out_files = prepare_existing_and_mixed_materials(
        pending, ("p0", "p1"), tmp_path, None,
        part_choices={"p0": "original", "p1": "imported"},
        existing_materials={},
    )
    assert captured == {"raw_len": 1, "src_len": 1, "targets": ("p1",)}
    # Target baseline restored cleanly (orig0.dds back instead of donor_x.dds).
    assert any("orig0.dds" in f.data.decode("utf-8", errors="ignore") for f in out_files) or not out_files

    # 2) _stage_existing_archive_materials mirrors texture_slots onto preview_texture_path.
    import cdmw.services.mesh_export_materials as _mem
    import cdmw.services.mesh_rust_authoring as _mra
    from cdmw.services.mesh_rust_replacement_materials import _stage_existing_archive_materials

    fake_dds = tmp_path / "donor_x.dds"
    fake_dds.write_bytes(b"DDS ")

    def _fake_fallback(_entry, subset, _tex_dir, **_kw):
        subset.submeshes[0].texture_slots = [("base", str(fake_dds))]

    captured_payloads: dict[str, object] = {}
    monkeypatch.setattr(_mem, "attach_pac_xml_fallback_textures", _fake_fallback)
    def capture_slots(_root, subset, **_kw):
        captured_payloads["base"] = getattr(subset.submeshes[0], "preview_texture_path", "")
        return []

    monkeypatch.setattr(_mra, "_mesh_texture_payloads", capture_slots)
    _stage_existing_archive_materials(
        SimpleNamespace(root=tmp_path, root_identity=(0, 0)), tgt_mesh, state, {}, [0],
    )
    assert captured_payloads.get("base") == str(fake_dds)


def _two_root_pac_xml_doc(
    variants: list[tuple[str, list[tuple[str, str, str, bool]]]],
    *,
    newline: str = "\r\n",
    bom: bool = False,
    xml_decl: bool = False,
) -> str:
    prop_blocks = []
    for prop_idx, wrappers in variants:
        wrapper_blocks = []
        for idx, (name, shader, dds_path, dyeable) in enumerate(wrappers, start=10):
            dye_param = (
                '\t\t\t\t\t\t\t<MaterialParameterBool StringItemID="_dyeingEnable" ItemID="99" _name="_dyeingEnable" _value="true" Index="1"/>\n'
                '\t\t\t\t\t\t\t<MaterialParameterTexture StringItemID="_colorBlendingMaskTexture" ItemID="100" _name="_colorBlendingMaskTexture" Index="2">\n'
                '\t\t\t\t\t\t\t\t<ResourceReferencePath_ITexture Name="_value" _path="character/texture/mask_cb.dds"/>\n'
                '\t\t\t\t\t\t\t</MaterialParameterTexture>\n'
                if dyeable
                else ""
            )
            wrapper_blocks.append(
                f'\t\t\t\t<SkinnedMeshMaterialWrapper ItemID="{idx}" _subMeshName="{name}">\n'
                f'\t\t\t\t\t<Material Name="_resourceMaterial" _materialName="{shader}">\n'
                f'\t\t\t\t\t\t<Vector Name="_permutations"/>\n'
                f'\t\t\t\t\t\t<Vector Name="_parameters">\n'
                f'\t\t\t\t\t\t\t<MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="1" _name="_baseColorTexture" Index="0">\n'
                f'\t\t\t\t\t\t\t\t<ResourceReferencePath_ITexture Name="_value" _path="{dds_path}"/>\n'
                f'\t\t\t\t\t\t\t</MaterialParameterTexture>\n'
                f'{dye_param}'
                f'\t\t\t\t\t\t</Vector>\n'
                f'\t\t\t\t\t</Material>\n'
                f'\t\t\t\t</SkinnedMeshMaterialWrapper>'
            )
        joined_wrappers = "\n".join(wrapper_blocks)
        prop_blocks.append(
            f'\t<ModelProperty Index="{prop_idx}" Version="Reflection">\n'
            f'\t\t<SkinnedMeshProperty ReflectObjectXMLDataVersion="9">\n'
            f'\t\t\t<Vector Name="_subMeshResources" IdBase="99" isOverrided="true">\n'
            f'{joined_wrappers}\n'
            f'\t\t\t</Vector>\n'
            f'\t\t</SkinnedMeshProperty>\n'
            f'\t</ModelProperty>'
        )
    prefix = ""
    if bom:
        prefix += "\ufeff"
    if xml_decl:
        prefix += '<?xml version="1.0" encoding="utf-8"?>\n'
    body = (
        f'{prefix}<SkinnedMeshPropertyCommon ReflectObjectXMLDataVersion="9"/>\n'
        f'<ModelPropertyList>\n'
        + "\n".join(prop_blocks)
        + "\n</ModelPropertyList>\n"
    )
    return body.replace("\n", newline)


def test_transplant_pac_xml_two_root_shipped_format_and_golden_fixture():
    from cdmw.core.pac_xml_references import parse_pac_xml_references
    from cdmw.domain.pac_xml_editor import (
        decode_pac_xml_payload,
        encode_pac_xml_text,
        parse_pac_xml_payload,
    )

    golden = Path(
        "tests/fixtures/new_item_golden/character/modelproperty/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_sword_0109.pac_xml"
    )
    raw_bytes = golden.read_bytes()
    text, fmt = decode_pac_xml_payload(raw_bytes)
    assert fmt.bom == b"\xef\xbb\xbf"

    before = {m.wrapper_name: m for m in list_pac_xml_materials(text)}
    guard_info = before["cd_phm_01_sword_guard_0109"]
    blade_info = before["cd_phm_01_blade_0109"]
    acc_info = before["cd_phm_01_sword_acc_0109"]

    out = transplant_pac_xml_materials(
        text,
        {"cd_phm_01_sword_handle_0109": (text, "cd_phm_01_sword_guard_0109")},
    )
    assert out.startswith('<SkinnedMeshPropertyCommon ReflectObjectXMLDataVersion="9"/>\r\n<ModelPropertyList>')
    assert "\r\n" in out

    after = {m.wrapper_name: m for m in list_pac_xml_materials(out)}
    assert after["cd_phm_01_sword_handle_0109"].shader == guard_info.shader
    assert after["cd_phm_01_sword_handle_0109"].texture_paths == guard_info.texture_paths
    assert after["cd_phm_01_blade_0109"].texture_paths == blade_info.texture_paths
    assert after["cd_phm_01_sword_acc_0109"].texture_paths == acc_info.texture_paths

    encoded = encode_pac_xml_text(out, fmt)
    assert encoded.startswith(b"\xef\xbb\xbf<SkinnedMeshPropertyCommon")
    parse_pac_xml_payload(encoded)
    parse_pac_xml_references(encoded)

    # Raw BOM-prefixed and XML-declaration-prefixed two-root strings validate and retain their prefix.
    bom_target = _two_root_pac_xml_doc(
        [("0", [("SlotA", "SkinnedMeshStandard", "character/texture/a_orig.dds", False)])],
        bom=True,
    )
    decl_donor = _two_root_pac_xml_doc(
        [("0", [("DonorWrap", "SkinnedMeshStandard_Ver2", "character/texture/donor_v2.dds", True)])],
        newline="\n",
        xml_decl=True,
    )
    bom_out = transplant_pac_xml_materials(bom_target, {"SlotA": (decl_donor, "DonorWrap")})
    assert bom_out.startswith('\ufeff<SkinnedMeshPropertyCommon ReflectObjectXMLDataVersion="9"/>\r\n')
    assert "character/texture/donor_v2.dds" in bom_out

    decl_out = transplant_pac_xml_materials(decl_donor, {"DonorWrap": (bom_target, "SlotA")})
    assert decl_out.startswith('<?xml version="1.0" encoding="utf-8"?>\n<SkinnedMeshPropertyCommon')
    assert "character/texture/a_orig.dds" in decl_out

    # Multi-variant two-root .pac_xml updates the named wrapper across both ModelProperty blocks.
    multi_target = _two_root_pac_xml_doc([
        ("0", [("SlotA", "SkinnedMeshStandard", "character/texture/v0_a.dds", False),
               ("SlotB", "SkinnedMeshStandard", "character/texture/v0_b.dds", False)]),
        ("1", [("SlotA", "SkinnedMeshStandard", "character/texture/v1_a.dds", False),
               ("SlotB", "SkinnedMeshStandard", "character/texture/v1_b.dds", False)]),
    ])
    multi_out = transplant_pac_xml_materials(multi_target, {"SlotA": (decl_donor, "DonorWrap")})
    assert multi_out.count("character/texture/donor_v2.dds") == 2
    assert "character/texture/v0_b.dds" in multi_out
    assert "character/texture/v1_b.dds" in multi_out

    # allow_append=True escapes XML/regex characters in target wrapper name and preserves relative indentation.
    special_target = r'Part\1&"Quote"'
    appended = transplant_pac_xml_materials(
        bom_target,
        {special_target: (decl_donor, "DonorWrap")},
        allow_append=True,
    )
    assert '_subMeshName="Part\\1&amp;&quot;Quote&quot;"' in appended
    assert (
        '\t\t\t\t<SkinnedMeshMaterialWrapper ItemID="10" _subMeshName="Part\\1&amp;&quot;Quote&quot;">\r\n'
        '\t\t\t\t\t<Material Name="_resourceMaterial"'
    ) in appended

    # Negative check: genuinely malformed XML still fails validation.
    broken_target = bom_target.replace("</ModelPropertyList>", "<BrokenTag></ModelPropertyList>")
    with pytest.raises(ValueError, match="Transplanted .pac_xml failed XML validation"):
        transplant_pac_xml_materials(broken_target, {"SlotA": (decl_donor, "DonorWrap")})

    broken_donor = decl_donor.replace("</Vector>\n\t\t\t\t\t</Material>", "</Material>")
    with pytest.raises(ValueError, match="Transplanted .pac_xml failed XML validation"):
        transplant_pac_xml_materials(bom_target, {"SlotA": (broken_donor, "DonorWrap")})


def test_prepare_existing_and_mixed_materials_preserves_bom_crlf_on_two_root_pac_xml(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    from cdmw.domain.pac_xml_editor import parse_pac_xml_payload
    from cdmw.services.mesh_existing_materials import prepare_existing_and_mixed_materials

    orig_xml_path = "character/modelproperty/1_pc/2_phw/armor/11_hand/cd_phw_01_hand_00_0380.pac_xml"
    orig_mesh_path = "character/model/1_pc/2_phw/armor/11_hand/cd_phw_01_hand_00_0380.pac"
    donor_xml_path = "character/modelproperty/1_pc/2_phw/armor/11_hand/cd_phw_00_sho_00_0170.pac_xml"

    target_bytes = _two_root_pac_xml_doc(
        [("0", [("CD_PHM_00_Hand_00_0376", "SkinnedMeshStandard", "character/texture/orig_hand.dds", False)])],
        newline="\r\n",
        bom=True,
    ).encode("utf-8")
    donor_text = _two_root_pac_xml_doc(
        [("0", [("cd_phw_00_sho_00_0170", "SkinnedMeshStandard_Ver2", "character/texture/donor_sho.dds", True)])],
        newline="\r\n",
        bom=False,
    )

    orig_mesh_obj = ParsedMesh(
        path=orig_mesh_path,
        format="pac",
        submeshes=[
            SubMesh(
                name="CD_PHM_00_Hand_00_0376",
                material="CD_PHM_00_Hand_00_0376",
                texture="",
                vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
                normals=[(0, 0, 1)] * 3,
                uvs=[(0, 0), (1, 0), (0, 1)],
                faces=[(0, 1, 2)],
            )
        ],
    )
    state = MeshReplacementState(
        target_path=orig_mesh_path,
        target_sha256=hashlib.sha256(b"dummy").hexdigest(),
        parts=(ReplacementPart(part_id="p0", target_index=0),),
        dependencies=(ReplacementFile(orig_xml_path, target_bytes),),
    )
    donor_ref = ExistingGameMaterialRef(
        source_mesh_path="character/model/1_pc/2_phw/armor/11_hand/cd_phw_00_sho_00_0170.pac",
        sidecar_path=donor_xml_path,
        wrapper_name="cd_phw_00_sho_00_0170",
        shader="SkinnedMeshStandard_Ver2",
    )
    pending = SimpleNamespace(
        snapshot=SimpleNamespace(original_data=b"dummy", mesh_revision=1),
        state=state,
        source=SimpleNamespace(mesh=orig_mesh_obj),
        target_part_ids=("p0",),
        detected_existing_materials={0: donor_ref},
    )
    monkeypatch.setattr("cdmw.modding.mesh_parser.parse_mesh", lambda _d, _p: orig_mesh_obj)

    out_files = prepare_existing_and_mixed_materials(
        pending,
        ("p0",),
        tmp_path,
        part_choices={"p0": "existing"},
        existing_materials={"p0": donor_ref},
        xml_cache={donor_xml_path: donor_text},
    )
    sidecar = next(f for f in out_files if f.path.lower() == orig_xml_path.lower())
    assert sidecar.data.startswith(b"\xef\xbb\xbf<SkinnedMeshPropertyCommon")
    assert b"\r\n" in sidecar.data
    parse_pac_xml_payload(sidecar.data)
    mats = {m.wrapper_name: m for m in list_pac_xml_materials(sidecar.data.decode("utf-8-sig"))}
    assert mats["CD_PHM_00_Hand_00_0376"].shader == "SkinnedMeshStandard_Ver2"
    assert mats["CD_PHM_00_Hand_00_0376"].has_dye_wiring is True
    assert "character/texture/donor_sho.dds" in mats["CD_PHM_00_Hand_00_0376"].texture_paths



def test_material_search_puts_named_items_first(monkeypatch) -> None:
    from cdmw.services.mesh_existing_materials import search_archive_material_sources

    folder = "character/modelproperty/1_pc/1_phm/armor/10_lowerbody"
    entries = [SimpleNamespace(path=f"{folder}/{name}.pac_xml") for name in ("cd_a", "cd_b", "CD_Belt", "cd_c")]
    archive = SimpleNamespace(
        index=lambda: SimpleNamespace(entries=entries), entry=lambda _path: None, read=lambda _entry: b"")
    names = {"cd_belt": "Iron Belt"}
    monkeypatch.setattr(
        "cdmw.services.blender_bridge.item_names.resolver_for_workspace",
        lambda *_a, **_kw: SimpleNamespace(search_maps=lambda: (names, {})))
    rows = search_archive_material_sources(archive, limit=2)
    assert [row["display_name"] for row in rows] == ["Iron Belt", "cd_a"]
    assert rows[0]["mesh_path"] == "character/model/1_pc/1_phm/armor/10_lowerbody/CD_Belt.pac"
    assert [row["stem"] for row in search_archive_material_sources(archive, "iron")] == ["CD_Belt"]
