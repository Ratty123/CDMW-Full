"""PBR Studio on textures the user opened: the demo, undo, painting and the written files."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from cdmw.core.texture_native import encode_dds_with_directxtex, find_directxtex_texture_binary
from cdmw.core.texture_pipeline.inspection import parse_dds
from cdmw.domain.textures.texture_set import composite_texture_set
from cdmw.ui.texture_workflow.pbr_studio.export import planned_export_files
from cdmw.ui.texture_workflow.pbr_studio.image_files import companion_maps, load_image_rgba8, match_size_rgba
from cdmw.ui.texture_workflow.pbr_studio.state import PbrStudioState, load_mesh_uvs


def _picture(width: int, height: int, color=(120, 90, 60, 255)) -> np.ndarray:
    pixels = np.full((height, width, 4), color, dtype=np.uint8)
    pixels[: height // 2, :, 0] = 200
    return pixels


def _open(state: PbrStudioState, **maps: np.ndarray) -> None:
    state.apply_loaded_maps({role: (Path(f"{role}.png"), pixels) for role, pixels in maps.items()})


def test_the_first_opened_map_replaces_the_demo() -> None:
    state = PbrStudioState()
    _open(state, albedo=_picture(64, 32))
    assert (state.document.width, state.document.height) == (64, 32)
    assert set(state.document.source_maps) == {"albedo"}
    assert [layer.kind for layer in state.document.layers] == ["paint"]
    assert not state.faces and not state.undo()
    # Roughness and metalness wait for the map they are stored in.
    assert not state.brush.paint_roughness and not state.brush.paint_metalness
    assert state.add_fill_layer().enabled_channels == {"base_color"}
    _open(state, material=_picture(32, 16))
    assert state.brush.paint_roughness and state.brush.paint_metalness
    assert state.document.source_paths == {"albedo": Path("albedo.png"), "material": Path("material.png")}
    assert state.undo() and set(state.source_paths) == {"albedo"}


def test_strokes_undo_and_redo_exactly_across_layer_changes() -> None:
    state = PbrStudioState()
    _open(state, albedo=_picture(300, 200), material=_picture(300, 200))
    pictures = [composite_texture_set(state.document)]

    def remember() -> None:
        pictures.append(composite_texture_set(state.document))

    state.paint_stroke_uv([(0.1, 0.1), (0.9, 0.8)])
    remember()
    state.push_undo()
    state.document.layers[0].opacity = 0.5
    remember()
    state.brush.color_rgb = (10, 250, 30)
    state.paint_stroke_uv([(0.9, 0.1), (0.1, 0.8)])
    remember()
    fill = state.add_fill_layer()
    remember()
    state.paint_dab_uv(0.5, 0.5)  # The chosen layer is a fill, so the stroke makes its own layer.
    remember()
    assert [layer.kind for layer in state.document.layers] == ["paint", "fill", "paint"]

    def same(expected) -> bool:
        actual = composite_texture_set(state.document)
        return all(np.array_equal(actual[name], expected[name]) for name in expected)

    for expected in reversed(pictures[:-1]):
        assert state.undo() and same(expected)
    assert not state.undo()
    for expected in pictures[1:]:
        assert state.redo() and same(expected)
    assert not state.redo()
    assert any(layer.layer_id == fill.layer_id for layer in state.document.layers)


def test_an_undo_step_keeps_only_what_the_stroke_touched() -> None:
    from cdmw.ui.texture_workflow.pbr_studio.history import history_bytes

    state = PbrStudioState()
    _open(state, albedo=_picture(1024, 1024), material=_picture(1024, 1024))
    state.paint_dab_uv(0.2, 0.2)
    before = history_bytes(state.undo_stack, state.document)
    state.paint_dab_uv(0.2, 0.2)
    state.push_undo()
    assert history_bytes(state.undo_stack, state.document) - before < 4 * 1024 * 1024


def test_painting_redraws_only_its_region_and_matches_a_full_redraw() -> None:
    state = PbrStudioState()
    _open(state, albedo=_picture(600, 400), normal=_picture(600, 400, (128, 128, 0, 255)))
    state.uvs, state.faces = [(0.1, 0.1), (0.9, 0.2), (0.4, 0.9)], [(0, 1, 2)]
    shown = state.render_channel_rgba8()
    state.begin_stroke()
    state.paint_stroke_uv([(0.4, 0.4), (0.6, 0.6)])
    x0, y0, x1, y1 = state.take_painted_region()
    assert (x1 - x0) * (y1 - y0) < 600 * 400 / 4 and state.take_painted_region() is None
    shown[y0:y1, x0:x1] = state.render_channel_rgba8(region=(x0, y0, x1, y1))
    assert np.array_equal(shown, state.render_channel_rgba8())
    state.end_stroke()


def test_companions_are_found_by_the_names_the_game_uses(tmp_path: Path) -> None:
    for name in ("vest_01.dds", "vest_01_n.dds", "vest_01_sp.dds", "vest_01_m.dds"):
        (tmp_path / name).write_bytes(b"")
    found = companion_maps(tmp_path / "vest_01.dds")
    assert {role: path.name for role, path in found.items()} == {"normal": "vest_01_n.dds", "material": "vest_01_sp.dds"}


def test_a_game_texture_opens_with_the_maps_the_archives_have(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    import cdmw.services.archive_preview_service as previews
    from cdmw.ui.texture_workflow.pbr_studio import image_files

    monkeypatch.setattr("cdmw.services.dmm_runtime_mount.entry_as_served", lambda _root, entry: entry)
    monkeypatch.setattr(previews, "ensure_archive_preview_source", lambda entry: (tmp_path / Path(entry.path).name, ""))
    in_game = {f"character/texture/vest_01{end}.dds" for end in ("", "_n", "_sp", "_m")}
    index = SimpleNamespace(active_entry=lambda path: SimpleNamespace(path=path) if path in in_game else None)
    archives = SimpleNamespace(package_root="C:/game", open=lambda _stop=None: index)
    look_up = image_files.game_companion_maps
    game_path = "character/texture/vest_01.dds"

    assert look_up(archives, game_path, {}) == {
        "normal": tmp_path / "vest_01_n.dds", "material": tmp_path / "vest_01_sp.dds"}
    # A map that lies beside the opened file is the user's own, so the game's is not taken for it.
    assert list(look_up(archives, game_path, {"normal": tmp_path / "mine_n.dds"})) == ["material"]
    assert look_up(archives, "character/texture/other.dds", {}) == {}
    assert look_up(None, game_path, {}) == look_up(archives, "", {}) == {}

    def changed(_stop=None):
        raise ValueError("Archive root changed")

    assert look_up(SimpleNamespace(package_root="C:/game", open=changed), game_path, {}) == {}


def test_a_data_map_is_resized_without_its_alpha_hiding_the_rest() -> None:
    pixels = np.full((8, 8, 4), (200, 100, 50, 0), dtype=np.uint8)
    assert tuple(match_size_rgba(pixels, 4, 4, straight_alpha=True)[1, 1]) == (200, 100, 50, 0)


def test_obj_uvs_count_from_the_bottom_of_the_texture(tmp_path: Path) -> None:
    path = tmp_path / "corner.obj"
    path.write_text("vt 0 1\nvt 0.5 1\nvt 0 0.75\nf 1/1 2/2 3/3\n", encoding="utf-8")
    uvs, _faces = load_mesh_uvs(path)
    assert uvs == [(0.0, 0.0), (0.5, 0.0), (0.0, 0.25)]


@pytest.mark.skipif(find_directxtex_texture_binary() is None, reason="native texture helper is not built")
def test_game_textures_are_written_under_their_name_format_and_size(tmp_path: Path) -> None:
    source, target = tmp_path / "opened", tmp_path / "written"
    source.mkdir()
    for name, dds_format, width, height, mips in (
        ("vest_01", "BC1_UNORM", 128, 64, 8), ("vest_01_sp", "BC1_UNORM", 64, 32, 7), ("vest_01_n", "BC5_UNORM", 128, 64, 1),
    ):
        png = tmp_path / f"{name}.png"
        Image.fromarray(_picture(width, height)).save(png)
        assert encode_dds_with_directxtex(png, source / f"{name}.dds", dds_format=dds_format, width=width, height=height,
                                          mip_count=mips, source_color_policy="ignore_srgb_metadata")
    state = PbrStudioState()
    base = source / "vest_01.dds"
    state.load_packed_maps(albedo_path=base)
    state.paint_dab_uv(0.5, 0.5)
    assert [path.name for path in planned_export_files(state.document, target, "x")] == ["vest_01.png", "vest_01.dds"]
    maps = companion_maps(base)
    state.load_packed_maps(material_path=maps["material"], normal_path=maps["normal"])
    state.paint_dab_uv(0.5, 0.5)

    written = state.export_packed_set(target)
    assert sorted(path.name for path in written.values() if path.suffix == ".dds") == [
        "vest_01.dds", "vest_01_n.dds", "vest_01_sp.dds"]
    for name in ("vest_01.dds", "vest_01_sp.dds", "vest_01_n.dds"):
        old, new = parse_dds(source / name), parse_dds(target / name)
        assert (new.dds_format, new.width, new.height, new.mip_count) == (old.dds_format, old.width, old.height, old.mip_count)
    # Nothing was painted on the normal map: its file is copied, not compressed again.
    assert (target / "vest_01_n.dds").read_bytes() == (source / "vest_01_n.dds").read_bytes()
    assert (target / "vest_01.dds").read_bytes() != (source / "vest_01.dds").read_bytes()
    painted = load_image_rgba8(target / "vest_01_sp.dds")
    assert abs(int(painted[16, 32, 1]) - round(state.brush.roughness * 255)) < 30
