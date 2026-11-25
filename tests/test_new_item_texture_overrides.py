"""Appearance > Texture maps: per-part texture overrides from the draft to the DMM plan."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cdmw.core.pac_xml_standard_material import find_material_wrappers  # noqa: E402
from cdmw.core.pac_xml_surface_layer import _uniform_dds  # noqa: E402
from tests.test_pac_xml_standard_material import SIDECAR, TEX  # noqa: E402


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CDMW_SHADER_TEXTURE_STORE", str(tmp_path / "store"))
    from cdmw.core.shader_texture_store import store_texture

    return store_texture


def _planner(existing=()):
    added = []
    entries = {path.lower() for path in existing}
    snapshot = SimpleNamespace(has_entry=lambda path: path.lower() in entries,
                               entry=lambda path: SimpleNamespace(path=path))
    planner = SimpleNamespace(new_stem="cd_phm_02_sword_9003", snapshot=snapshot,
                              add=lambda entry, path, data, what: added.append((entry.path, path, bytes(data))))
    return planner, added


def test_rows_list_each_material_texture_once():
    from cdmw.services.new_item_texture_overrides import material_texture_rows

    rows = material_texture_rows(SIDECAR)
    keys = {(row.material, row.parameter) for row in rows}
    assert ("cd_phm_02_sword_0003", "_baseColorTexture") in keys
    assert ("cd_phm_02_sword_guard_0003", "_normalTexture") in keys
    assert len(keys) == len(rows)


def test_an_override_binds_one_part_only_and_keeps_the_kind_suffix(store):
    from cdmw.services.new_item_texture_overrides import apply_texture_overrides, with_override

    digest = store(_uniform_dds(200, 30, 30))
    normal = store(_uniform_dds(128, 128, 255))
    overrides = with_override((), "cd_phm_02_sword_0003", "_baseColorTexture", digest)
    overrides = with_override(overrides, "cd_phm_02_sword_guard_0003", "_normalTexture", normal)
    source_base = f"{TEX}/cd_phm_02_sword_0003_lambert1_basecolor.dds"
    source_normal = f"{TEX}/cd_phm_02_guard_0003_n.dds"
    planner, added = _planner((source_base, source_normal))

    payload, applied = apply_texture_overrides(planner, SIDECAR.encode("utf-8"), overrides)

    assert applied == {("cd_phm_02_sword_0003", "_baseColorTexture"), ("cd_phm_02_sword_guard_0003", "_normalTexture")}
    wrappers = {w.submesh_name: w for w in find_material_wrappers(payload.decode("utf-8"))}
    new_base = wrappers["cd_phm_02_sword_0003"].textures["_baseColorTexture"]
    assert new_base != source_base and new_base.startswith(TEX + "/cd_phm_02_sword_9003_t")
    # The overlay shares the source file on the same part and is not the overridden parameter.
    assert wrappers["cd_phm_02_sword_0003"].textures["_overlayColorTexture"] == source_base
    assert wrappers["cd_phm_02_sword_guard_0003"].textures["_normalTexture"].endswith("_n.dds"), "kind suffix kept"
    assert wrappers["cd_phm_02_sword_handle_0003"].textures["_baseColorTexture"].endswith("474747fcf8c5.dds")
    assert {path for _entry, path, _data in added} == {new_base, wrappers["cd_phm_02_sword_guard_0003"].textures["_normalTexture"]}
    assert added[0][2] == _uniform_dds(200, 30, 30)


def test_overrides_are_refused_rather_than_dropped(store, tmp_path):
    from cdmw.services.new_item_planning import NewItemPlanError
    from cdmw.services.new_item_texture_overrides import apply_texture_overrides, normalize_overrides

    missing = "0" * 64
    planner, _added = _planner((f"{TEX}/cd_phm_02_sword_0003_lambert1_basecolor.dds",))
    with pytest.raises(NewItemPlanError, match="not in this computer's texture store"):
        apply_texture_overrides(planner, SIDECAR.encode("utf-8"),
                                (("cd_phm_02_sword_0003", "_baseColorTexture", missing),))
    with pytest.raises(ValueError):
        normalize_overrides((("part", "baseColor", missing),))
    # A material this pac_xml lacks is not applied here; the planner refuses it after every file.
    payload, applied = apply_texture_overrides(planner, SIDECAR.encode("utf-8"),
                                               (("gone", "_baseColorTexture", store(_uniform_dds(1, 2, 3))),))
    assert applied == set() and payload == SIDECAR.encode("utf-8")


def test_overrides_round_trip_in_drafts_and_never_reach_item_packages(store):
    from cdmw.services.independent_item_codec import encode
    from cdmw.ui.new_item.draft_file import decode_draft, encode_draft
    from cdmw.ui.new_item.state import NewItemDraft, draft_from_spec, spec_from_draft

    entry = ("cd_phm_02_sword_0003", "_baseColorTexture", store(_uniform_dds(9, 9, 9)))
    draft = NewItemDraft(template_key=1001295, internal_name="Textured", texture_overrides=(entry,))
    assert decode_draft(encode_draft(draft)).texture_overrides == (entry,)
    spec = spec_from_draft(draft, None)
    assert spec.texture_overrides == (entry,) and draft_from_spec(spec).texture_overrides == (entry,)
    with pytest.raises(Exception):
        encode(spec)


def test_the_planner_refuses_an_override_for_a_part_the_model_lacks(store, tmp_path):
    from cdmw.domain.new_item.spec import NewItemSpec
    from cdmw.services.new_item_planning import NewItemPlanError
    from tests.test_independent_items import setup_game

    service, snapshot, _ = setup_game(tmp_path)
    entry = ("no_such_part", "_baseColorTexture", store(_uniform_dds(9, 9, 9)))
    spec = service.allocate(NewItemSpec(template_key=1001295, internal_name="Textured_Clone",
                                        display_names={"eng": "Textured"}, texture_overrides=(entry,)), snapshot)
    with pytest.raises(NewItemPlanError, match="no longer has the part a texture override names: no_such_part"):
        service.plan(spec, snapshot)
