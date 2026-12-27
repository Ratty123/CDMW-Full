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
    snapshot = SimpleNamespace(has_entry=lambda path: path.lower() in entries, pathc=None, dlc_pathcs=(),
                               entry=lambda path: SimpleNamespace(path=path))
    planner = SimpleNamespace(new_stem="cd_phm_02_sword_9003", snapshot=snapshot, texture_checksums=set(),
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


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _rows():
    from cdmw.services.new_item_texture_overrides import material_texture_rows

    return material_texture_rows(SIDECAR)


def test_the_strip_lists_parts_and_offers_replace_and_reset(app, store):
    from cdmw.ui.new_item.appearance_studio import AppearanceStudioCard

    card = AppearanceStudioCard()
    card.setChecked(True)  # closed until ticked, and a closed card's controls are off
    try:
        asked, reset = [], []
        card.replace_requested.connect(lambda row, path: asked.append((row.parameter, path)))
        card.reset_requested.connect(lambda row: reset.append(row.parameter))
        rows = _rows()
        digest = store(_uniform_dds(1, 2, 3))
        card.set_texture_rows(rows, ((rows[0].material, rows[0].parameter, digest),))
        assert card.maps.count() == len(rows)
        assert "replaced in the export" in card.maps.item(0).text() and card.reset_map.isEnabled()
        card.maps.setCurrentRow(1)
        assert card.maps.item(1).text().endswith("· source") and not card.reset_map.isEnabled()
        card.maps.setCurrentRow(0)
        card.reset_map.click()
        assert reset == [rows[0].parameter]
        png = _png()
        card.set_thumbnail(rows[0].path, png)
        assert not card.maps.item(0).icon().isNull(), "a decoded thumbnail shows on its row"
    finally:
        card.deleteLater()


def _png():
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGBA", (8, 8), (200, 30, 30, 255)).save(buffer, "PNG")
    return buffer.getvalue()


def test_thumbnails_load_off_thread_capped_and_cached(app, monkeypatch):
    import cdmw.ui.new_item.texture_thumbnails as thumbnails
    from PySide6.QtCore import QThreadPool

    reads = []
    monkeypatch.setattr(thumbnails, "thumbnail_png", lambda data, stop_event=None: _png() if data else b"")
    loader = thumbnails.TextureThumbnailLoader(lambda path: reads.append(path) or b"dds")
    got = []
    loader.thumbnail_ready.connect(lambda path, png: got.append((path, bool(png))))
    paths = [f"t/{index}.dds" for index in range(thumbnails.MAX_THUMBNAILS + 4)]
    loader.request(paths)
    QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()
    assert len(reads) == thumbnails.MAX_THUMBNAILS and all(ok for _path, ok in got)
    loader.request(paths[:2])
    app.processEvents()
    assert len(reads) == thumbnails.MAX_THUMBNAILS, "cached thumbnails are not decoded again"
    assert got[-1] == (paths[1], True)


def test_the_panel_replaces_and_resets_a_map_in_the_draft(app, store, tmp_path, monkeypatch):
    from types import MethodType

    from cdmw.ui.new_item.panels_model import ModelPanel

    rows = _rows()
    controller = SimpleNamespace(draft=SimpleNamespace(texture_overrides=()), invalidated=0, messages=[],
                                 material_texture_rows=lambda: rows, snapshot=None)
    controller.invalidate_plan = lambda: setattr(controller, "invalidated", controller.invalidated + 1)
    controller.status_message = SimpleNamespace(emit=lambda text, error: controller.messages.append((text, error)))
    controller._run = lambda lane, task, done, error: done(task(None, None))
    dds = tmp_path / "blade.dds"
    dds.write_bytes(_uniform_dds(5, 6, 7))
    panel = SimpleNamespace(_controller=controller, refreshed=0)
    panel.refresh_texture_maps = lambda: setattr(panel, "refreshed", panel.refreshed + 1)
    replace = MethodType(ModelPanel._replace_texture_map, panel)
    normal = next(row for row in rows if row.parameter == "_normalTexture")
    replace(normal, str(tmp_path / "normal.png"))
    assert controller.messages[-1][1] and controller.draft.texture_overrides == (), "a normal map needs a DDS"
    replace(normal, str(dds))
    assert controller.draft.texture_overrides[0][:2] == (normal.material, "_normalTexture")
    assert controller.invalidated == 1 and panel.refreshed == 1
    MethodType(ModelPanel._reset_texture_map, panel)(normal)
    assert controller.draft.texture_overrides == () and controller.invalidated == 2


def test_a_real_dds_decodes_to_a_thumbnail():
    from cdmw.core import texture_native as backend
    from cdmw.ui.new_item.texture_thumbnails import thumbnail_png

    if backend.find_directxtex_texture_binary() is None:
        pytest.skip("needs the DirectXTex texture helper (CDMW_DIRECTXTEX_TEXTURE_BIN)")
    png = thumbnail_png(_uniform_dds(200, 30, 30))
    assert png.startswith(b"\x89PNG")
