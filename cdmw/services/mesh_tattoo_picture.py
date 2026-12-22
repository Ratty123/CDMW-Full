"""Turn almost any picture into a tattoo design, and find finished tattoo textures.

A design is ink on nothing: how dark a line is becomes how strong its ink is, and the
paper, skin or wall behind it goes. That works for a scan, a phone photo of a drawing with
a shadow over it, a photo of a tattoo, and light lines on a dark ground.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import numpy as np

from cdmw.core.filesystem import filesystem_path
from cdmw.services.mesh_tattoo_design import TattooDesignError, draw_design

MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_PIXELS = 120_000_000
#: A design is drawn onto a 2048 sheet that holds a whole body, so more would not show.
MAX_SIDE = 2048
#: The formats read, as Pillow names them, with the endings people know.
FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "BMP": ".bmp", "TIFF": ".tif", "GIF": ".gif",
           "TGA": ".tga", "PSD": ".psd", "DDS": ".dds"}
PICTURE_ENDINGS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".tga", ".psd", ".dds", ".svg")
KEEP, LIGHT, DARK = "keep", "light", "dark"
_FAINT = 0.08
_MAX_LISTED = 200


@dataclass(frozen=True, slots=True)
class Picture:
    """RGBA pixels with straight alpha as they lie in the file."""

    pixels: np.ndarray
    format: str
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Ink:
    """A design: RGBA pixels with the ink's strength in alpha."""

    pixels: np.ndarray
    background: str
    #: The share of the picture that carries ink.
    coverage: float
    #: White areas of a see-through picture were taken out.
    white_cleared: bool = False


def read_file(path: Path) -> bytes:
    source = filesystem_path(Path(path))
    try:
        if source.stat().st_size > MAX_FILE_BYTES:
            raise TattooDesignError("The file is too large for a picture.")
        return source.read_bytes()
    except OSError as error:
        raise TattooDesignError(f"The picture could not be read: {error.strerror or error}.") from None


def _is_svg(data: bytes) -> bool:
    start = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    return start.startswith((b"<svg", b"<?xml", b"<!--", b"<!DOCTYPE svg")) and b"<svg" in data[:65536]


def read_picture(data: bytes) -> Picture:
    """The pixels of a picture file: every format in ``FORMATS``, and SVG."""

    from PIL import Image, ImageOps, UnidentifiedImageError

    if not data:
        raise TattooDesignError("The picture is empty.")
    if _is_svg(data):
        from cdmw.services.mesh_tattoo_design import read_svg

        text = data.decode("utf-8", errors="replace")
        _data, (width, height), _notes = read_svg(text, 1024, 1024)
        fit = MAX_SIDE / max(width, height)
        size = [max(16, round(side * fit)) for side in (width, height)]
        drawing = draw_design(text, None, width=size[0], height=size[1])
        return Picture(drawing.pixels, "SVG", drawing.notes)
    try:
        with Image.open(io.BytesIO(data), formats=list(FORMATS)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise TattooDesignError("The picture has too many pixels.")
            notes = ("Only the first frame was taken.",) if getattr(image, "n_frames", 1) > 1 and image.format in (
                "GIF", "WEBP", "TIFF") else ()
            kind = str(image.format)
            image.draft("RGB", (MAX_SIDE * 2, MAX_SIDE * 2))
            if image.mode in ("I", "F", "I;16", "I;16B", "I;16L"):
                values = np.asarray(image, dtype=np.float64)
                top = 65535.0 if image.mode.startswith("I") and values.max() > 255 else max(values.max(), 1.0)
                image = Image.fromarray(np.uint8(np.clip(values / top, 0, 1) * 255))
            turned = ImageOps.exif_transpose(image).convert("RGBA")
            if max(turned.size) > MAX_SIDE * 2:
                turned.thumbnail((MAX_SIDE * 2, MAX_SIDE * 2), Image.Resampling.LANCZOS)
            return Picture(np.array(turned), kind, notes)
    except TattooDesignError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, NotImplementedError, MemoryError,
            Image.DecompressionBombError) as error:
        if isinstance(error, UnidentifiedImageError):
            raise TattooDesignError("This is not a picture CDMW reads. Save it as PNG, JPEG, WebP or SVG first."
                                    ) from None
        raise TattooDesignError(f"The picture could not be read: {error}.") from None


# ----- the ink in a picture -------------------------------------------------------------------------
def crop_picture(pixels: np.ndarray, box: Sequence[float]) -> np.ndarray:
    """The part of a picture from left, top to right, bottom, each from 0 to 1."""

    height, width = pixels.shape[:2]
    left, top, right, bottom = (float(value) for value in box)
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise TattooDesignError("crop must be [left, top, right, bottom] from 0 to 1, with left before right and top "
                                "before bottom.")
    x0, x1 = int(left * width), max(int(left * width) + 1, round(right * width))
    y0, y1 = int(top * height), max(int(top * height) + 1, round(bottom * height))
    return pixels[y0:y1, x0:x1]


def _lightness(pixels: np.ndarray) -> np.ndarray:
    return (pixels[..., :3].astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)) / 255.0


def find_background(pixels: np.ndarray) -> str:
    """What lies behind the drawing: nothing (``keep``), something light, or something dark."""

    if (pixels[..., 3] < 250).mean() > 0.005:
        return KEEP
    light = _lightness(pixels)
    rim = max(1, min(light.shape) // 40)
    border = np.concatenate([side.ravel() for side in (light[:rim], light[-rim:], light[:, :rim], light[:, -rim:])])
    # The ground is the more common of the two sides, and the border is mostly ground.
    middle = (np.percentile(light, 2) + np.percentile(light, 98)) / 2
    votes = float((border > middle).mean()) + float((light > middle).mean())
    return LIGHT if votes >= 1.0 else DARK


def _ground(light: np.ndarray) -> np.ndarray:
    """The brightness the empty paper would have everywhere: a smooth sheet fitted to the
    light pixels, so a shadow over the paper is not taken for ink."""

    import cv2

    height, width = light.shape
    scale = min(1.0, 256 / max(height, width))
    small = cv2.resize(light, (max(8, round(width * scale)), max(8, round(height * scale))),
                       interpolation=cv2.INTER_AREA)
    y, x = np.mgrid[-1:1:complex(small.shape[0]), -1:1:complex(small.shape[1])]
    terms = np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], axis=-1).reshape(-1, 6)
    values = small.ravel().astype(np.float64)
    low, high = np.percentile(values, (2, 98))
    kept = values >= (low + high) / 2
    sheet = np.full(values.shape, high)
    for _ in range(8):
        if kept.sum() < 32:
            break
        fitted, *_rest = np.linalg.lstsq(terms[kept], values[kept], rcond=None)
        sheet = terms @ fitted
        above = values - sheet
        spread = max(0.02, float(np.median(np.abs(above[kept]))) * 3)
        kept = np.abs(above) < spread
    sheet = np.clip(sheet, max(0.05, high * 0.25), 1.0).reshape(small.shape).astype(np.float32)
    return cv2.resize(sheet, (width, height), interpolation=cv2.INTER_CUBIC)


def _white_and_dark(pixels: np.ndarray) -> bool:
    """Whether a see-through picture has both dark lines and white areas, as line art with
    its paper colour still inside does. The game has one ink, so both would come out dark."""

    inked = pixels[..., 3] > 128
    if not inked.any():
        return False
    light = _lightness(pixels)[inked]
    return bool((light < 0.35).mean() > 0.03 and (light > 0.85).mean() > 0.03)


def ink_of(pixels: np.ndarray, *, background: str = "auto", levels: Sequence[float] | None = None,
           trim: bool = True, white_is_clear: bool | None = None) -> Ink:
    """The picture as ink. ``levels`` are the darkness that counts as no ink and as full
    ink, 0 to 1; without them both are found from the picture. ``white_is_clear`` is for a
    picture that is see-through already; without it, that is found too."""

    from PIL import Image

    if background not in ("auto", KEEP, LIGHT, DARK):
        raise TattooDesignError("background must be auto, keep, light or dark.")
    if levels is not None and not (len(levels) == 2 and 0 <= levels[0] < levels[1] <= 1):
        raise TattooDesignError("levels must be two numbers from 0 to 1, the smaller one first.")
    if max(pixels.shape[:2]) > MAX_SIDE:
        image = Image.fromarray(pixels)
        image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        pixels = np.array(image)
    found = find_background(pixels) if background == "auto" else background
    whitened = found == KEEP and (_white_and_dark(pixels) if white_is_clear is None else white_is_clear)
    if whitened:
        pixels = white_to_clear(pixels)
    alpha = pixels[..., 3].astype(np.float32) / 255.0
    colour = pixels[..., :3].astype(np.float32) / 255.0
    if found == KEEP:
        dark = alpha
        faint, full = levels or (0.0, 1.0)
        ink = np.clip((dark - faint) / max(full - faint, 1e-3), 0, 1)
    else:
        if found == DARK:
            colour = 1.0 - colour
        # What shows through clear parts is the ground itself.
        colour = colour * alpha[..., None] + (1.0 - alpha[..., None])
        light = _lightness(np.uint8(np.round(colour * 255)))
        ground = _ground(light)
        over = np.clip(colour / ground[..., None], 0, 1)
        # The darkest channel, so a red or blue line is as strong as a black one. Skin and
        # yellowed paper are not grey: their own tint is taken out first.
        paper = np.array([np.median(over[..., channel][light > ground * 0.93]) if (light > ground * 0.93).any() else 1.0
                          for channel in range(3)], np.float32)
        over = np.clip(over / np.maximum(paper, 0.2), 0, 1)
        dark = 1.0 - over.min(axis=2)
        if levels is None:
            inked = dark[dark > 0.25]
            full = float(np.clip(np.percentile(inked, 80), 0.35, 1.0)) if inked.size else 1.0
            faint = min(_FAINT + 0.5 * float(np.percentile(dark, 40)), full * 0.5)
        else:
            faint, full = levels
        ink = np.clip((dark - faint) / max(full - faint, 1e-3), 0, 1)
        solid = np.maximum(dark, 1e-3)[..., None]
        colour = np.clip((over - (1.0 - solid)) / solid, 0, 1)
        if found == DARK:
            colour = 1.0 - colour
    out = np.dstack([colour, ink])
    out = np.uint8(np.round(out * 255))
    out[out[..., 3] == 0] = 0
    if trim:
        out = trim_empty(out)
    coverage = float((out[..., 3] > 24).mean())
    if coverage == 0:
        raise TattooDesignError("There is no ink in this picture. Try another background, levels or crop.")
    return Ink(out, found, coverage, whitened)


def trim_empty(pixels: np.ndarray, margin: int = 2) -> np.ndarray:
    """Cut the empty rim off, so a design's width is the width of its ink."""

    inked = pixels[..., 3] > 10
    if not inked.any():
        return pixels
    rows, columns = np.flatnonzero(inked.any(axis=1)), np.flatnonzero(inked.any(axis=0))
    height, width = inked.shape
    return pixels[max(0, rows[0] - margin):min(height, rows[-1] + 1 + margin),
                  max(0, columns[0] - margin):min(width, columns[-1] + 1 + margin)]


def white_to_clear(pixels: np.ndarray) -> np.ndarray:
    """White shows the skin: a white shape over a black one is a gap in the ink."""

    colour = pixels[..., :3].astype(np.float32) / 255.0
    dark = 1.0 - colour.min(axis=2)
    alpha = pixels[..., 3].astype(np.float32) / 255.0 * dark
    solid = np.maximum(dark, 1e-3)[..., None]
    colour = np.clip((colour - (1.0 - solid)) / solid, 0, 1)
    out = np.uint8(np.round(np.dstack([colour, alpha]) * 255))
    out[out[..., 3] == 0] = 0
    return out


def png_bytes(pixels: np.ndarray) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(pixels)).save(buffer, "PNG", compress_level=3)
    return buffer.getvalue()


def on_skin(pixels: np.ndarray, *, own_colours: bool = False, max_side: int = 768) -> bytes:
    """A PNG of the ink as it looks on skin, to judge a design or a whole sheet by."""

    from PIL import Image

    image = Image.fromarray(np.ascontiguousarray(pixels))
    if not own_colours:
        ink = Image.new("RGBA", image.size, (34, 32, 38, 255))
        ink.putalpha(image.getchannel("A"))
        image = ink
    skin = Image.new("RGBA", image.size, (214, 178, 156, 255))
    skin.alpha_composite(image)
    skin = skin.convert("RGB")
    skin.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    skin.save(buffer, "PNG")
    return buffer.getvalue()


# ----- finished tattoos ---------------------------------------------------------------------------------
def is_tattoo_texture(name: str) -> bool:
    """A body or face tattoo as the game and its mods name them."""

    file = PurePosixPath(str(name).replace("\\", "/")).name.casefold()
    return file.endswith((".dds", ".png")) and "tattoo" in file and not file.startswith(("cd_itemicon", "cd_icon"))


def tattoo_textures_in(source: Path) -> list[str]:
    """The tattoo textures in a mod's folder or .zip, by their paths inside it."""

    source = filesystem_path(Path(source))
    if source.is_dir():
        names = (item.relative_to(source).as_posix() for item in sorted(source.rglob("*"))
                 if item.is_file() and not item.is_symlink())
    else:
        try:
            with zipfile.ZipFile(source) as archive:
                names = sorted(item.filename for item in archive.infolist() if not item.is_dir())
        except (OSError, zipfile.BadZipFile):
            raise TattooDesignError("The .zip could not be read.") from None
    found: list[str] = []
    for name in names:
        if is_tattoo_texture(name):
            found.append(name)
            if len(found) >= _MAX_LISTED:
                break
    return found


def read_from_mod(source: Path, name: str) -> bytes:
    """One listed texture's bytes from a mod's folder or .zip."""

    if name not in tattoo_textures_in(source):
        raise TattooDesignError(f"This mod has no tattoo texture {name}.")
    source = filesystem_path(Path(source))
    if source.is_dir():
        return read_file(source / PurePosixPath(name))
    try:
        with zipfile.ZipFile(source) as archive:
            if archive.getinfo(name).file_size > MAX_FILE_BYTES:
                raise TattooDesignError("The file is too large for a picture.")
            return archive.read(name)
    except (OSError, KeyError, zipfile.BadZipFile, RuntimeError) as error:
        raise TattooDesignError(f"The texture could not be read from the .zip: {error}.") from None


__all__ = ["DARK", "FORMATS", "Ink", "KEEP", "LIGHT", "PICTURE_ENDINGS", "Picture", "crop_picture", "find_background",
           "ink_of", "is_tattoo_texture", "on_skin", "png_bytes", "read_file", "read_from_mod", "read_picture",
           "tattoo_textures_in", "trim_empty", "white_to_clear"]
