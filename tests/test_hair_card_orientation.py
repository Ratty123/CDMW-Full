"""Starter direction and donor-strip selection for newly created hair."""
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from cdmw.domain.mesh.hair import hair_state_from_payload
from cdmw.services.mesh_rust_hair import _generated_card_defaults, template_card_uv_rect
from tests.test_mesh_hair_authoring import payload


def _cards(count=80, *, reversed_count=0):
    # The tips point *up*. The higher V ends still lie on the scalp cap.
    cap = SimpleNamespace(vertices=[(0., 0., 0.), (1., 0., 0.), (0., 0., 1.)])
    part = SimpleNamespace(name="Strands", vertices=[], uvs=[], faces=[])
    for i in range(count):
        a = i * 4
        low, high = (0., .5) if i < reversed_count else (.5, 0.)
        x = i / 1000.
        part.vertices += [(x, 0., 0.), (x + .01, 0., 0.), (x, 1., 0.), (x + .01, 1., 0.)]
        u = (i % 4) * .25
        part.uvs += [(u, low), (u + .125, low), (u, high), (u + .125, high)]
        part.faces += [(a, a + 1, a + 2), (a + 1, a + 3, a + 2)]
    return part, cap


def _files():
    base = Image.new("RGBA", (256, 256))
    # Two distinct strand strips, one blank strip and one cropped by its side.
    for x in (8, 72, 192):
        base.paste((50, 20, 10, 255), (x, 0, x + 12, 128))
    encoded = io.BytesIO()
    base.save(encoded, format="DDS", pixel_format="DXT5")
    return {"sidecar": b"""<SkinnedMeshMaterialWrapper _subMeshName="strands">
        <Material Name="_resourceMaterial" _materialName="SkinnedMeshHair">
        <MaterialParameterTexture StringItemID="_baseColorTexture" ItemID="8" _name="_baseColorTexture" Index="0">
        <ResourceReferencePath_ITexture Name="_value" _path="tex.dds"/>
        </MaterialParameterTexture></Material></SkinnedMeshMaterialWrapper>""",
        "tex.dds": encoded.getvalue()}


def test_upswept_donor_follows_cap_and_filters_blank_or_cropped_strips():
    part, cap = _cards()
    original = template_card_uv_rect(part)
    defaults = _generated_card_defaults(part, cap, _files(), "sidecar")
    assert defaults == {"tip_at_v_min": True, "cards_per_guide": 3,
                        "starter_strips": [[0., 0., .125, .5], [.25, 0., .375, .5]]}
    assert template_card_uv_rect(part) == original
    state = payload()
    state["groups"][0].update(defaults)
    saved = hair_state_from_payload(state)
    assert hair_state_from_payload(saved.payload) == saved
    assert saved.payload["groups"][0] == state["groups"][0]


@pytest.mark.parametrize("count,reverse", [(8, 0), (80, 40), (80, 80)])
def test_small_mixed_or_low_v_root_card_sets_keep_the_original_defaults(count, reverse):
    part, cap = _cards(count, reversed_count=reverse)
    assert _generated_card_defaults(part, cap, _files(), "sidecar") == {}


def test_sparse_and_unresolved_hair_do_not_reduce_density_or_guess_textures():
    part, cap = _cards(20)
    files = _files()
    assert "cards_per_guide" not in _generated_card_defaults(part, cap, files, "sidecar")
    for changed in ({}, {**files, "tex.dds": b"invalid"}, {**files, "sidecar": b""}):
        assert _generated_card_defaults(part, cap, changed, "sidecar") == {"tip_at_v_min": True}


@pytest.mark.parametrize("fields", [
    {"tip_at_v_min": 1}, {"starter_strips": None}, {"starter_strips": [[.2, 0., .2, .5]]},
    {"starter_strips": [[.1, 0., 1.1, .5]]}, {"starter_strips": [[0., 0., .125, .5]] * 13},
])
def test_optional_settings_are_validated_without_rewriting_old_groups(fields):
    state = payload()
    assert hair_state_from_payload(state).payload["groups"] == state["groups"]
    state["groups"][0].update(fields)
    with pytest.raises(ValueError, match="atlas region"):
        hair_state_from_payload(state)


@pytest.mark.real_game
def test_new_installed_0022_group_recognizes_donor_and_leaves_existing_cap_untouched(tmp_path):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.domain.mesh.hair import hair_material_path
    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.services.mesh_hair_output import material_texture_paths
    from cdmw.services.mesh_rust_hair import prepare_hair_setup
    from cdmw.services.mesh_service import MeshService
    from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext
    from scripts.mesh_verification.appearance import _entries
    from scripts.mesh_verification.existing import PAC
    from tools.placement_studio.corpus import game_root

    root = game_root()
    if not (root / "meta/0.papgt").is_file():
        pytest.skip("needs the installed game")
    head = "character/model/1_pc/1_phm/head/head/phm_00_head_00_0001_macduff.pac"
    body = "character/model/1_pc/1_phm/nude/phm_00_nude_00_0001.pac"
    material = hair_material_path(PAC)
    entries = _entries(root, {PAC, material, head, body})

    def reference(path):
        data = read_archive_entry_data(entries[path])[0]
        return SimpleNamespace(mesh=parse_mesh(data, path), original_data=data)

    textures = material_texture_paths(read_archive_entry_data(entries[material])[0])[1]
    entries.update(_entries(root, set(textures)))
    dependencies = ArchiveWorkflowDependencyContext(
        entries[PAC], list(entries.values()), {path: [item] for path, item in entries.items()},
        {item.basename.casefold(): [item] for item in entries.values()}, True)
    donor = reference(PAC)
    source = donor.mesh
    source._cdmw_original_data = donor.original_data
    service = MeshService(settings=SimpleNamespace(fileName=lambda: str(tmp_path / "settings.ini")))
    sid = service.open_edit_session(source, mode="edit", load_layer_project=False).session_id
    try:
        # Inspect the empty manual workspace before any guides are planted.
        prepare_hair_setup(service, sid, dict(
            character="Kliff", mode="generated", keep_scalp_cap=True,
            _archive_entry=entries[head], _archive_snapshot=reference(head),
            _body_archive_entry=entries[body], _body_snapshot=reference(body),
            _target_entry=entries[PAC], _target_dependencies=dependencies), None)
        state = service.capture_export_snapshot(sid).hair_state.payload
        assert state["guides"] == [] and "startup_preset" not in state
        assert all(lock["kind"] == "rigid" for lock in state["locks"])
        cap, group = state["groups"]
        assert cap["mode"] == "existing" and cap["cards_per_guide"] == 6
        assert "tip_at_v_min" not in cap and "starter_strips" not in cap
        assert group["mode"] == "generated" and group["tip_at_v_min"] is True
        assert group["cards_per_guide"] == 3
        assert group["uv_rect"] == template_card_uv_rect(source.submeshes[1])
        assert len(group["starter_strips"]) >= 2
        assert all(.09 < u1 - u0 < .15 and v1 - v0 > .45 for u0, v0, u1, v1 in group["starter_strips"])
    finally:
        service.close_edit_session(sid, force_without_saving=True)
