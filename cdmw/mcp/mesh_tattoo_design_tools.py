"""Tattoos made from the ground up, brought in from elsewhere, and looked at.

* ``mesh.tattoo_draw`` draws a design from SVG and brush strokes;
* ``mesh.tattoo_import`` turns a picture, a photo or a finished tattoo (a game texture or
  one from a mod) into a design or into the sheet under everything placed;
* ``mesh.tattoo_spots`` lists the places on the body or face that have a name;
* ``mesh.tattoo_view`` returns a picture of a placed tattoo, a place, a design or the sheet.

Each works on the Tattoos tool of the shown document (``mesh_tattoo_tools``): a design made
here is in its panel at once, where the user can place and change it by hand as well.
"""

from __future__ import annotations

import base64
import binascii
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from cdmw.mcp.errors import FAILED, INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.mesh_tattoo_tools import (
    _FILE, ALL_SPOTS, NUMBERS_3, _control, _entry, _shown_mesh_path, _targets_for, _tattoo_kind)
from cdmw.mcp.names import EDIT, READ
from cdmw.mcp.tools import ON_WORKER, Tool, object_schema

#: One message holds at most 16 MiB; base64 makes a picture a third larger.
MAX_DATA_CHARS = 14 * 1024 * 1024
_PICTURE_SIDE = 768
_WHOLE = ("front", "back", "left", "right")
#: The view modes that show the skin's texture, and the ink with it.
_INK_MODES = ("textured", "game_outdoor", "base_color")
#: A body that has just opened may still be loading its textures.
_TEXTURES_S = 8.0


def _state(call, arguments: dict[str, object]) -> dict[str, object]:
    answer = _control(call, arguments)
    if not answer.get("ok"):
        raise ToolError(FAILED, str(answer.get("message") or "The Mesh Editor did not take it."))
    return dict(answer.get("state") or {})


@contextmanager
def _handed_over(name: str, data: bytes) -> Iterator[Path]:
    """A file the editor reads while it answers. It is gone afterwards."""

    folder = Path(tempfile.mkdtemp(prefix="cdmw-tattoo-"))
    try:
        path = folder / (re.sub(r"[^\w .()-]+", "_", name).strip(" .")[-120:] or "design.png")
        path.write_bytes(data)
        yield path
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _give_design(call, pixels, name: str, facts: dict[str, object]):
    """Add the design, or give design_id this picture, and return how it looks on skin."""

    from cdmw.mcp.server import ImageResult
    from cdmw.services.mesh_tattoo_picture import on_skin, png_bytes

    replaced = call.arguments.get("design_id")
    message = {"action": "add_design"} if replaced is None else {"action": "update_design", "design_id": replaced}
    if replaced is None or call.arguments.get("name"):
        message["name"] = name
    with _handed_over("design.png", png_bytes(pixels)) as path:
        state = _state(call, {**message, "path": str(path), "white_is_clear": False})
    designs = [dict(design) for design in state.get("designs") or ()]
    wanted = replaced if replaced is not None else max((design["design_id"] for design in designs), default=None)
    design = next((design for design in designs if design["design_id"] == wanted), None)
    if design is None:
        raise ToolError(FAILED, "The Mesh Editor did not keep the design.")
    picture = on_skin(pixels, own_colours=bool(state.get("keep_colours")), max_side=_PICTURE_SIDE)
    return ImageResult(picture, {**design, "replaced": replaced is not None, **facts,
                                 "next": "mesh_tattoo place puts it on the skin; mesh_tattoo_view shows it there."})


def _name(call, fallback: str) -> str:
    name = " ".join(str(call.arguments.get("name") or fallback).split())
    return name[:120] or "Design"


# ----- draw -----------------------------------------------------------------------------------------
def _draw(call):
    from cdmw.services.mesh_tattoo_design import TattooDesignError, draw_design, installed_fonts
    from cdmw.services.mesh_tattoo_picture import trim_empty, white_to_clear

    a = call.arguments
    try:
        drawing = draw_design(a.get("svg"), a.get("strokes"), width=int(a.get("width", 1024)),
                              height=int(a.get("height", 1024)))
    except TattooDesignError as error:
        raise ToolError(INVALID_ARGUMENTS, str(error)) from None
    call.check_cancelled()
    pixels = white_to_clear(drawing.pixels) if a.get("white_is_clear", True) else drawing.pixels
    if not (pixels[..., 3] > 10).any():
        raise ToolError(INVALID_ARGUMENTS, "The drawing has no ink. White counts as clear skin unless white_is_clear "
                                           "is false.")
    if a.get("trim", True):
        pixels = trim_empty(pixels)
    facts: dict[str, object] = {"ink_share": round(float((pixels[..., 3] > 24).mean()), 3),
                                "notes": list(drawing.notes)}
    if any("font" in note.casefold() for note in drawing.notes):
        facts["installed_fonts"] = installed_fonts()[:400]
    return _give_design(call, pixels, _name(call, "Drawing"), facts)


# ----- import -----------------------------------------------------------------------------------------
def _from_disk(call, path: Path) -> tuple[str, bytes] | dict[str, object]:
    from cdmw.services.mesh_tattoo_picture import PICTURE_ENDINGS, read_file, read_from_mod, tattoo_textures_in

    if not path.is_absolute() or not path.exists():
        raise ToolError(INVALID_ARGUMENTS, "path must be the full path of an existing file or folder.")
    ending = path.suffix.casefold()
    if path.is_dir() or ending == ".zip":
        found = tattoo_textures_in(path)
        if not found:
            raise ToolError(NOT_FOUND, "There is no body or face tattoo texture in this mod.")
        wanted = str(call.arguments.get("file") or "").replace("\\", "/").strip("/")
        chosen = wanted or (found[0] if len(found) == 1 else "")
        if not chosen:
            return {"imported": False, "tattoo_textures": found,
                    "message": "This mod has several tattoo textures. Name one of them with 'file'."}
        return PurePosixPath(chosen).name, read_from_mod(path, chosen)
    if ending == ".cdmwtattoo":
        raise ToolError(INVALID_ARGUMENTS, "This is a tattoo project. mesh_tattoo open_project brings it back with "
                                           "every tattoo still movable.")
    if ending not in PICTURE_ENDINGS:
        raise ToolError(INVALID_ARGUMENTS, f"CDMW does not read {ending or 'this'} pictures here. It reads "
                                           f"{', '.join(PICTURE_ENDINGS)}, and a mod's folder or .zip.")
    return path.name, read_file(path)


def _from_game(call, wanted: str) -> tuple[str, bytes]:
    from cdmw.services.archive_read_service import read_archive_entry_data
    from cdmw.services.mesh_tattoo_picture import is_tattoo_texture

    path = wanted.replace("\\", "/").strip().strip("/").casefold()
    if not is_tattoo_texture(path):
        _wearer, targets = _targets_for(call, _tattoo_kind(call), _shown_mesh_path(call))
        path = next((target.path for target in targets if target.label.casefold() == path), "")
    entry = _entry(call, path) if path else None
    if entry is None:
        raise ToolError(NOT_FOUND, f"The loaded archives have no tattoo {wanted}. mesh_tattoo_targets lists the "
                                   "game's.")
    return PurePosixPath(path).name, read_archive_entry_data(entry)[0]


def _from_data(text: str) -> bytes:
    if len(text) > MAX_DATA_CHARS:
        raise ToolError(INVALID_ARGUMENTS, "data is too large for one message. Give the picture's path instead.")
    if text.startswith("data:"):
        text = text.partition(",")[2]
    try:
        return base64.b64decode("".join(text.split()), validate=True)
    except (ValueError, binascii.Error):
        raise ToolError(INVALID_ARGUMENTS, "data must be a picture file in base64.") from None


def _is_sheet(call, name: str, picture) -> bool:
    """A finished tattoo texture is the whole skin's; anything else is one design."""

    from cdmw.services.mesh_tattoo_picture import is_tattoo_texture

    height, width = picture.pixels.shape[:2]
    return (is_tattoo_texture(name) and min(height, width) >= 512 and width in (height, height * 2)
            and bool((picture.pixels[..., 3] < 250).any()) and call.arguments.get("crop") is None)


def _import(call):
    from cdmw.services.mesh_tattoo_design import TattooDesignError
    from cdmw.services.mesh_tattoo_picture import crop_picture, ink_of, read_picture

    a = call.arguments
    if sum(a.get(key) is not None for key in ("path", "data", "game_tattoo")) != 1:
        raise ToolError(INVALID_ARGUMENTS, "Give exactly one of path, data or game_tattoo.")
    if a.get("file") is not None and a.get("path") is None:
        raise ToolError(INVALID_ARGUMENTS, "'file' names a texture inside the mod in 'path'.")
    try:
        if a.get("path") is not None:
            source = _from_disk(call, Path(str(a["path"])))
        elif a.get("game_tattoo") is not None:
            source = _from_game(call, str(a["game_tattoo"]))
        else:
            source = _name(call, "Picture"), _from_data(str(a["data"]))
        if isinstance(source, dict):
            return source
        name, data = source
        call.check_cancelled()
        picture = read_picture(data)
        kind = str(a.get("as") or "auto")
        if kind == "sheet" or (kind == "auto" and _is_sheet(call, name, picture)):
            return _give_sheet(call, name, data, picture)
        pixels = picture.pixels if a.get("crop") is None else crop_picture(picture.pixels, a["crop"])
        ink = ink_of(pixels, background=str(a.get("background") or "auto"), levels=a.get("levels"),
                     trim=bool(a.get("trim", True)), white_is_clear=a.get("white_is_clear"))
    except TattooDesignError as error:
        raise ToolError(INVALID_ARGUMENTS, str(error)) from None
    height, width = picture.pixels.shape[:2]
    facts = {"imported": True, "as": "design", "format": picture.format, "source_px": [width, height],
             "background": ink.background, "white_is_clear": ink.white_cleared, "ink_share": round(ink.coverage, 3),
             "notes": list(picture.notes)}
    return _give_design(call, ink.pixels, _name(call, name), facts)


def _give_sheet(call, name: str, data: bytes, picture):
    from cdmw.mcp.server import ImageResult
    from cdmw.services.mesh_tattoo_picture import on_skin, png_bytes

    for key in ("design_id", "background", "levels", "white_is_clear", "crop"):
        if call.arguments.get(key) is not None:
            raise ToolError(INVALID_ARGUMENTS, f"{key} is for a design. A finished sheet is taken as it is; pass as: "
                                               "design to take a part of it.")
    if picture.format not in ("DDS", "PNG"):
        name, data = f"{Path(name).stem}.png", png_bytes(picture.pixels)
    with _handed_over(name, data) as path:
        state = _state(call, {"action": "base_sheet", "path": str(path)})
    notes = list(picture.notes)
    kind = str(state.get("kind") or "")
    if kind in ("body", "face") and ("head_tattoo" in name.casefold()) != (kind == "face"):
        notes.append(f"By its name this is not a {kind} tattoo, and a {kind} is open. Look at it before you go on.")
    height, width = picture.pixels.shape[:2]
    return ImageResult(on_skin(picture.pixels, own_colours=bool(state.get("keep_colours")), max_side=_PICTURE_SIDE),
                       {"imported": True, "as": "sheet", "base_sheet": state.get("base_sheet"),
                        "format": picture.format, "source_px": [width, height], "notes": notes,
                        "next": "It lies under everything placed. mesh_tattoo_view shows it on the skin; mesh_tattoo "
                                "base_sheet with path null takes it off."})


# ----- places and pictures ------------------------------------------------------------------------------
def _spots(call) -> dict[str, object]:
    state = _state(call, {"action": "spots"})
    return {"kind": state.get("kind"), "spots": state.get("spots") or []}


def _written(call, name: object):
    """The pixels of a picture the editor wrote into its session folder."""

    from cdmw.mcp.mesh_tools import ready_document
    from cdmw.services.mesh_tattoo_design import TattooDesignError
    from cdmw.services.mesh_tattoo_export import TattooExportError, sheet_file
    from cdmw.services.mesh_tattoo_picture import read_file, read_picture

    root = call.context.ui_call(lambda: Path(ready_document(call.context).standalone_rust_authoring_session.root))
    try:
        return read_picture(read_file(sheet_file(root, name))).pixels
    except (TattooExportError, TattooDesignError) as error:
        raise ToolError(FAILED, str(error)) from None


def _view(call):
    from cdmw.mcp.server import ImageResult
    from cdmw.mcp.view_tools import _capture_mesh_editor
    from cdmw.services.mesh_tattoo_picture import on_skin

    a = call.arguments
    side = int(a.get("max_side", 1024))
    flat = [key for key in ("design_id", "sheet") if a.get(key)]
    placed = [key for key in ("tattoo_id", "spot", "point", "whole") if a.get(key) is not None]
    if len(flat) + len(placed) != 1:
        raise ToolError(INVALID_ARGUMENTS, "Give exactly one of tattoo_id, spot, point, whole, design_id or sheet.")
    if flat:
        for key in ("size_cm", "around_degrees", "other_side"):
            if a.get(key) is not None:
                raise ToolError(INVALID_ARGUMENTS, f"{key} is for a view of the body.")
        if flat == ["sheet"]:
            if not _state(call, {"action": "state"}).get("on"):
                raise ToolError(UNAVAILABLE, "Tattoos is off. mesh_tattoo start turns it on.")
            state = _state(call, {"action": "sheet"})
            written, facts = dict(state.get("sheet") or {}), {"shows": "sheet", "kind": state.get("kind")}
        else:
            state = _state(call, {"action": "design_picture", "design_id": a["design_id"]})
            written, facts = dict(state.get("picture") or {}), {"shows": "design", "design_id": a["design_id"]}
        pixels = _written(call, written.get("file"))
        height, width = pixels.shape[:2]
        return ImageResult(on_skin(pixels, own_colours=bool(state.get("keep_colours")), max_side=side),
                           {**facts, "source_px": [width, height]})
    look = {key: a[key] for key in (*placed, "size_cm", "around_degrees", "other_side") if a.get(key) is not None}
    state = _state(call, {"action": "look", **look})
    deadline = time.monotonic() + _TEXTURES_S
    while not (shows_ink := _view_mode(state) in _INK_MODES) and time.monotonic() < deadline:
        call.check_cancelled()
        time.sleep(0.25)
        state = _state(call, {"action": "look", **look})
    picture = _capture_mesh_editor(call, side)
    shown = {key: value for key, value in picture.facts.items() if key != "view"}
    tattoo = next((dict(row) for row in state.get("tattoos") or () if row.get("tattoo_id") == a.get("tattoo_id")), None)
    picture.facts = {"shows": placed[0], **look, "camera": state.get("look"), **shown,
                     **({"tattoo": tattoo} if tattoo else {})}
    if not shows_ink:
        picture.facts["note"] = ("The body's textures are not loaded, so this picture shows no ink. Look again later, or "
                                 "use sheet true for the flat texture.")
    return picture


def _view_mode(state: dict[str, object]) -> str:
    return str(dict(state.get("look") or {}).get("view_mode") or "")


def mesh_tattoo_design_tools() -> list[Tool]:
    flag = {"type": "boolean"}
    whole = {"type": "integer", "minimum": 1}
    name = {"type": "string", "minLength": 1, "maxLength": 120}
    share = {"type": "number", "minimum": 0, "maximum": 1}
    number = {"type": "number"}
    stroke = object_schema({
        "points": {"type": "array", "minItems": 1, "maxItems": 4000,
                   "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": number}},
        "width": {"type": ["number", "array"], "items": number, "maxItems": 4000},
        "taper": {"type": ["number", "array"], "items": number, "maxItems": 2},
        "closed": flag, "fill": flag, "smooth": flag, "erase": flag, "strength": share,
        "colour": {"type": "string", "minLength": 3, "maxLength": 32}}, ["points"])
    return [
        Tool(name="mesh.tattoo_draw", family="mesh", title="Draw a Tattoo Design",
             description=(
                 "Draw a tattoo design from nothing (experimental) and add it to the Tattoos tool; returns its "
                 "design_id and a picture of the ink on skin. The canvas is 'width' by 'height' pixels, see-through, "
                 "with [0, 0] at its top left. 'svg' is an SVG document or just its elements (paths, shapes, text, "
                 "gradients, masks, clip paths, patterns; no text along a path and no outside files). 'strokes' go "
                 "over it in order: points [[x, y], ...], width in pixels (one number, or one for each point), taper "
                 "(0 to 1, how much of the line thins out to a tip; or [start, end]), closed, fill, smooth (default "
                 "true: a curve through the points), strength 0 to 1, erase (takes ink away) and colour. Draw in "
                 "black: the game has one ink, its darkness is the ink's strength, and white is clear skin unless "
                 "'white_is_clear' is false. Fine lines need about 6 pixels on a 1024 canvas to survive on the body. "
                 "'trim' (default true) cuts the empty rim off, so a placed width_cm is the ink's own width. "
                 "'design_id' redraws that design and keeps everything placed with it; use trim false there when the "
                 "drawing's outline changes."),
             input_schema=object_schema({
                 "svg": {"type": "string", "minLength": 1, "maxLength": 2_000_000},
                 "strokes": {"type": "array", "minItems": 1, "maxItems": 2000, "items": stroke},
                 "width": {"type": "integer", "minimum": 16, "maximum": 4096, "default": 1024},
                 "height": {"type": "integer", "minimum": 16, "maximum": 4096, "default": 1024},
                 "name": name, "design_id": whole, "white_is_clear": {"type": "boolean", "default": True},
                 "trim": {"type": "boolean", "default": True}}),
             effect=EDIT, route="helper:editor_control tattoo", handler=_draw, runs_on=ON_WORKER,
             keywords=("tattoo", "draw", "svg", "ink", "design", "lettering")),
        Tool(name="mesh.tattoo_import", family="mesh", title="Import a Tattoo",
             description=(
                 "Bring a picture or a finished tattoo into the Tattoos tool (experimental). Give one source: 'path' "
                 "(PNG, JPEG, WebP, BMP, TIFF, GIF, TGA, PSD, DDS or SVG; or a mod's folder or .zip, with 'file' for "
                 "one texture when it has several), 'data' (such a file in base64), or 'game_tattoo' (a path or label "
                 "from mesh_tattoo_targets). A picture becomes a design: its background is taken out and dark becomes "
                 "ink, also from a phone photo of a drawing or of a tattoo on skin. 'background' says what lies "
                 "behind the lines: auto, light, dark, or keep (already see-through); 'levels' [none, full] sets "
                 "which darkness counts as no ink and full ink; 'crop' [left, top, right, bottom] from 0 to 1 takes "
                 "one part; 'white_is_clear' takes white areas out of a see-through picture; 'trim' cuts the empty "
                 "rim off. A finished tattoo texture covers the whole skin, so it goes under everything placed as it "
                 "is ('as': sheet); 'as' design with a crop takes one motif from it. Tattoos painted into a body's "
                 "own skin texture cannot be brought in whole; crop a motif out of such a picture instead. "
                 "'design_id' gives that design the new picture and keeps everything placed with it."),
             input_schema=object_schema({
                 "path": _FILE, "file": {"type": "string", "minLength": 1, "maxLength": 1024},
                 "data": {"type": "string", "minLength": 16, "maxLength": MAX_DATA_CHARS},
                 "game_tattoo": {"type": "string", "minLength": 3, "maxLength": 512},
                 "as": {"type": "string", "enum": ["auto", "design", "sheet"], "default": "auto"},
                 "background": {"type": "string", "enum": ["auto", "keep", "light", "dark"]},
                 "levels": {"type": "array", "minItems": 2, "maxItems": 2, "items": share},
                 "crop": {"type": "array", "minItems": 4, "maxItems": 4, "items": share},
                 "white_is_clear": flag, "trim": {"type": "boolean", "default": True}, "name": name,
                 "design_id": whole}),
             effect=EDIT, route="helper:editor_control tattoo", handler=_import, runs_on=ON_WORKER,
             keywords=("tattoo", "import", "photo", "scan", "picture", "flash")),
        Tool(name="mesh.tattoo_spots", family="mesh", title="Places for a Tattoo",
             description="The named places on the body or face open in the Tattoos tool (experimental), each with its "
                         "point on the skin and the direction the skin faces. mesh_tattoo and mesh_tattoo_view take "
                         "the names as 'spot'. Left and right are the character's own.",
             input_schema=object_schema({}), effect=READ, route="helper:editor_control tattoo", handler=_spots,
             runs_on=ON_WORKER, keywords=("tattoo", "body", "where")),
        Tool(name="mesh.tattoo_view", family="mesh", title="Look at a Tattoo",
             description="Return a picture (experimental) of one thing: 'tattoo_id' (a placed tattoo, close up), "
                         "'spot' or 'point' (that skin), 'whole' (the character from the front, back, left or right), "
                         "'design_id' (the design's ink by itself) or 'sheet' true (the finished flat texture). For "
                         "the first four the 3D view turns there, and the character is shown as in the game: its left "
                         "side is on the right when it faces you, and writing reads as it will there. 'size_cm' is how "
                         "much skin to show; 'around_degrees' looks from further around the limb or place; "
                         "'other_side' shows a mirrored tattoo's copy.",
             input_schema=object_schema({
                 "tattoo_id": whole, "spot": {"type": "string", "enum": list(ALL_SPOTS)}, "point": NUMBERS_3,
                 "whole": {"type": "string", "enum": list(_WHOLE)}, "design_id": whole, "sheet": flag,
                 "size_cm": {"type": "number", "minimum": 2, "maximum": 300},
                 "around_degrees": {"type": "number", "minimum": -180, "maximum": 180}, "other_side": flag,
                 "max_side": {"type": "integer", "minimum": 256, "maximum": 2048, "default": 1024}}),
             effect=READ, route="helper:editor_control tattoo", handler=_view, runs_on=ON_WORKER,
             keywords=("tattoo", "picture", "close-up", "check")),
    ]


__all__ = ["mesh_tattoo_design_tools"]
