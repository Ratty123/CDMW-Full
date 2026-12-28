"""Tattoo designs drawn from nothing, and pictures and finished tattoos turned into ink."""

from __future__ import annotations

import io
import zipfile

import numpy as np
import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from cdmw.services import mesh_tattoo_picture as picture
from cdmw.services.mesh_tattoo_design import TattooDesignError, draw_design, smooth_line, straight_line


@pytest.fixture(scope="module", autouse=True)
def app():
    """Text in a drawing needs Qt's fonts, which come with an application."""

    return QApplication.instance() or QApplication([])


def _alpha(svg=None, strokes=None, size=200, **more):
    return draw_design(svg, strokes, width=size, height=size, **more).pixels[..., 3]


def _file(pixels, kind="PNG", **options) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(np.uint8(pixels)).save(buffer, kind, **options)
    return buffer.getvalue()


# ----- drawing ------------------------------------------------------------------------------------
def test_svg_elements_are_drawn_on_the_canvas_without_a_root_or_a_background():
    ink = _alpha('<circle cx="100" cy="100" r="50"/><path d="M0 0h40v40z" fill="none"/>')
    assert ink[100, 100] == 255 and ink[100, 60] == 255 and ink[100, 40] == 0 and ink[10, 30] == 0


def test_a_whole_svg_is_fitted_to_the_canvas_with_its_shape_kept():
    ink = _alpha('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 10"><rect width="20" height="10"/></svg>')
    rows = np.flatnonzero(ink.max(axis=1))
    assert (rows[0], rows[-1]) == (50, 149) and ink[100].min() == 255


def test_comments_before_the_root_keep_the_drawing_whole():
    svg = ('<!-- made by hand -->\n<!----><!-- <svg> -->'
           '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 10"><rect width="20" height="10"/></svg>')
    rows = np.flatnonzero(_alpha(svg).max(axis=1))
    assert (rows[0], rows[-1]) == (50, 149)


def test_many_comments_without_a_root_are_read_in_one_pass():
    # Trying every way to split these comments, as one pattern did, would never finish.
    ink = _alpha("<!---->" * 5000 + '<circle cx="100" cy="100" r="50"/>')
    assert ink[100, 100] == 255 and ink[10, 10] == 0


def test_a_clip_path_cuts_although_qt_does_not_draw_clip_paths():
    ink = _alpha('<defs><clipPath id="c"><circle cx="100" cy="100" r="40"/></clipPath></defs>'
                 '<rect width="200" height="200" clip-path="url(#c)"/>')
    assert ink[100, 100] > 250 and ink[100, 130] > 250 and ink[20, 20] == 0


@pytest.mark.parametrize(("svg", "reason"), [
    ("", "svg, strokes or both"),
    ("<circle", "not well formed"),
    ('<!DOCTYPE svg [<!ENTITY a "b">]><svg xmlns="http://www.w3.org/2000/svg"/>', "entities"),
    ('<image href="https://example.com/a.png" width="9" height="9"/>', "another file"),
    ('<image href="file:///c:/a.png" width="9" height="9"/>', "another file"),
    ("<rect width='9' height='9' fill='url(https://example.com/a.svg#b)'/>", "does not open"),
    ("<style>@import 'https://example.com/a.css';</style>", "does not open")])
def test_an_svg_that_cannot_be_drawn_or_reaches_outside_is_refused(svg, reason):
    with pytest.raises(TattooDesignError, match=reason):
        draw_design(svg, None)


def test_what_the_drawer_leaves_out_is_said():
    svg = ('<path id="p" d="M10 50h100"/><text font-family="No Such Font 123"><textPath href="#p">Hi</textPath></text>')
    notes = " ".join(draw_design(svg, None).notes)
    assert "<textPath> elements" in notes and "No Such Font 123" in notes


def test_a_stroke_can_be_as_thin_at_its_ends_as_a_brush_line():
    line = {"points": [[20, 100], [180, 100]], "width": 20}
    plain, tapered = _alpha(strokes=[line]), _alpha(strokes=[{**line, "taper": [0.5, 0]}])
    assert (plain[:, 40] > 128).sum() == 20
    thick = [(tapered[:, x] > 128).sum() for x in (25, 45, 100, 170)]
    assert thick[0] < thick[1] < thick[2] and thick[2] == thick[3] == 20
    swelling = _alpha(strokes=[{**line, "width": [4, 30]}])
    assert (swelling[:, 40] > 128).sum() < (swelling[:, 160] > 128).sum()


def test_a_smooth_line_goes_through_every_point():
    points = np.array([[0.0, 0.0], [50.0, 80.0], [60.0, 10.0], [150.0, 40.0]])
    for closed in (False, True):
        line, places = smooth_line(points, closed, 1.0)
        assert (np.diff(places) > 0).all()
        assert max(np.linalg.norm(line - point, axis=1).min() for point in points) < 1e-6
    assert np.allclose(line[0], line[-1])
    line, places = straight_line(points, 2.0)
    assert np.array_equal(line[places % 1 == 0], points) and np.linalg.norm(np.diff(line, axis=0), axis=1).max() <= 2.0


def test_strokes_go_over_the_svg_and_can_take_ink_away():
    ink = _alpha('<rect width="200" height="200"/>', [
        {"points": [[100, 0], [100, 200]], "width": 40, "erase": True},
        {"points": [[100, 100]], "width": 20, "strength": 0.5}])
    assert ink[100, 20] == 255 and ink[20, 100] == 0 and abs(int(ink[100, 100]) - 128) <= 2
    filled = _alpha(strokes=[{"points": [[20, 20], [180, 20], [180, 180], [20, 180]], "fill": True, "smooth": False}])
    assert filled[100, 100] == 255 and filled[10, 10] == 0


@pytest.mark.parametrize(("stroke", "reason"), [
    ({"points": [[1, 2, 3]]}, "points of"),
    ({"points": [[0, 0], [1, float("nan")]]}, "must be numbers"),
    ({"points": [[0, 0], [9, 9]], "width": [1, 2, 3]}, "one for each point"),
    ({"points": [[0, 0], [9, 9]], "taper": 2}, "taper"),
    ({"points": [[0, 0], [9, 9]], "colour": "inkish"}, "colour"),
    ({"points": [[0, 0], [90000, 9]]}, "outside the canvas")])
def test_a_stroke_that_makes_no_sense_is_refused(stroke, reason):
    with pytest.raises(TattooDesignError, match=reason):
        draw_design(None, [stroke])


# ----- pictures ---------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def drawn() -> np.ndarray:
    return _alpha('<path d="M60 60C160 20 250 160 330 90" fill="none" stroke="#000" stroke-width="22"/>'
                  '<circle cx="200" cy="260" r="60"/>', size=400) / 255.0


def _photo(ink, paper, line, shade=1.0) -> np.ndarray:
    ink = ink[..., None]
    return np.clip((np.array(paper) * (1 - ink) + np.array(line) * ink) * shade, 0, 255)


@pytest.mark.parametrize(("paper", "line", "found"), [
    ((250, 250, 250), (15, 15, 15), "light"), ((205, 160, 135), (55, 60, 75), "light"),
    ((20, 24, 22), (240, 240, 230), "dark"), ((245, 245, 245), (200, 30, 40), "light")])
def test_the_paper_the_skin_or_the_board_behind_a_drawing_is_taken_out(drawn, paper, line, found):
    y, x = np.mgrid[0:1:400j, 0:1:400j]
    shade = (0.95 - 0.35 * x * y)[..., None]
    read = picture.read_picture(_file(_photo(drawn, paper, line, shade), "JPEG", quality=92))
    ink = picture.ink_of(read.pixels, trim=False)
    alpha = ink.pixels[..., 3] / 255.0
    assert read.format == "JPEG" and ink.background == found
    assert alpha[drawn == 0].mean() < 0.02 and alpha[drawn == 1].mean() > 0.93
    assert np.abs(alpha - drawn).mean() < 0.02


def test_a_see_through_picture_keeps_its_ink_and_white_inside_line_art_goes(drawn):
    ink = np.zeros((400, 400, 4), np.uint8)
    ink[..., 3] = np.uint8(drawn * 255)
    kept = picture.ink_of(ink, trim=False)
    assert kept.background == "keep" and not kept.white_cleared
    assert np.array_equal(kept.pixels[..., 3], ink[..., 3])
    ink[200:330, 150:250][ink[200:330, 150:250, 3] == 255] = 255  # white inside the circle
    cleared = picture.ink_of(ink, trim=False)
    assert cleared.white_cleared and cleared.pixels[260, 200, 3] == 0 and cleared.pixels[260, 145, 3] == 255
    assert picture.ink_of(ink, trim=False, white_is_clear=False).pixels[260, 200, 3] == 255


def test_the_empty_rim_goes_so_a_width_is_the_inks_own():
    pixels = np.zeros((100, 200, 4), np.uint8)
    pixels[30:50, 80:140, 3] = 255
    assert picture.trim_empty(pixels, 0).shape == (20, 60, 4)
    assert picture.ink_of(pixels).pixels.shape == (24, 64, 4)
    with pytest.raises(TattooDesignError, match="no ink"):
        picture.ink_of(np.zeros((9, 9, 4), np.uint8))


@pytest.mark.parametrize("kind", ["PNG", "BMP", "TIFF", "GIF", "TGA", "WEBP"])
def test_common_picture_files_are_read(kind):
    pixels = np.zeros((40, 60, 3), np.uint8)
    pixels[:, :30] = 255
    options = {"lossless": True} if kind == "WEBP" else {}
    read = picture.read_picture(_file(pixels, kind, **options))
    assert read.format == kind and np.array_equal(read.pixels[..., :3], pixels)


def test_a_phone_photo_is_turned_upright_and_an_svg_is_drawn():
    exif = Image.Exif()
    exif[0x0112] = 6
    turned = picture.read_picture(_file(np.zeros((40, 60, 3)), "JPEG", exif=exif.tobytes()))
    assert turned.pixels.shape[:2] == (60, 40)
    drawing = picture.read_picture(b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 1">'
                                   b'<rect width="1" height="1"/></svg>')
    assert drawing.format == "SVG" and drawing.pixels.shape[:2] == (1024, 2048)
    assert drawing.pixels[500, 500, 3] == 255 and drawing.pixels[500, 1500, 3] == 0


def test_what_is_no_picture_is_refused():
    cut_off = _file(np.random.default_rng(1).integers(0, 255, (90, 90, 3)), "JPEG")[:2000]
    for data, reason in ((b"", "empty"), (b"hello there", "not a picture"), (cut_off, "could not be read")):
        with pytest.raises(TattooDesignError, match=reason):
            picture.read_picture(data)


def test_a_crop_takes_its_part_and_refuses_a_box_the_wrong_way_round():
    pixels = np.arange(100 * 200 * 4, dtype=np.uint32).reshape(100, 200, 4)
    assert np.array_equal(picture.crop_picture(pixels, (0.25, 0.1, 0.5, 0.6)), pixels[10:60, 50:100])
    for box in ((0.5, 0, 0.2, 1), (0, 0, 1, 1.2)):
        with pytest.raises(TattooDesignError, match="crop must be"):
            picture.crop_picture(pixels, box)


# ----- finished tattoos -------------------------------------------------------------------------------------
def test_a_mods_tattoo_textures_are_found_in_its_folder_and_its_zip(tmp_path):
    names = {"files/character/texture/cd_phm_00_nude_tattoo_0049.dds": b"body",
             "files/character/texture/cd_phm_00_head_tattoo_0003.dds": b"face",
             "files/character/texture/cd_phw_00_nude_0001.dds": b"skin", "readme tattoo.txt": b"text"}
    folder = tmp_path / "mod"
    for name, data in names.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    packed = tmp_path / "mod.zip"
    with zipfile.ZipFile(packed, "w") as archive:
        for name, data in names.items():
            archive.writestr(name, data)
    wanted = sorted(name for name in names if name.endswith(("0049.dds", "0003.dds")))
    for source in (folder, packed):
        assert sorted(picture.tattoo_textures_in(source)) == wanted
        assert picture.read_from_mod(source, wanted[1]) == b"body"
        with pytest.raises(TattooDesignError, match="no tattoo texture"):
            picture.read_from_mod(source, "../secret_tattoo.dds")
    (tmp_path / "bad.zip").write_bytes(b"no zip")
    with pytest.raises(TattooDesignError, match="could not be read"):
        picture.tattoo_textures_in(tmp_path / "bad.zip")
