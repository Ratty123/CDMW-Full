"""Lossless reader and editor for ship-part material files: `.pami` and `.pac_xml`.

Both are XML, and both are edited here as text: a value is found by its exact span
and only those characters change, so the BOM, line endings, attribute order, unknown
elements and every other byte stay as the game shipped them. Nothing is parsed into a
tree and written back.

* `.pami` (`<StaticMeshInstance Version="1">`): `<StaticMesh Path="..."/>` names the
  mesh; each `<Material PrimitiveName="...">` holds `<RepresentColor x= y= z=/>` and
  `MaterialParameterTexture|Color|Float Name= Value=` parameters. Colours are three
  decimals (`"0.600000 0.600000 0.600000"`).
* `.pac_xml` (`<SkinnedMeshPropertyCommon>` + `<ModelPropertyList>`): each
  `<SkinnedMeshMaterialWrapper _subMeshName="...">` holds parameters with `_name=`;
  a texture's path is the `_path` of its `ResourceReferencePath_ITexture` child, a
  colour is `_value="#rrggbbaa"` and a float `_value="0.400000"`.

Read against the 150 `.pami` and 21 `.pac_xml` files the 102 DLC ship parts use
(2026-11-25). Nothing here reads an archive.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional

__all__ = [
    "FORMAT_PAC_XML",
    "FORMAT_PAMI",
    "MaterialSidecar",
    "MaterialSidecarError",
    "SidecarMaterial",
    "SidecarParameter",
    "apply_material_edit",
    "read_material_sidecar",
    "retarget_sidecar_paths",
    "set_static_mesh",
    "sidecar_format",
]

FORMAT_PAMI = "pami"
FORMAT_PAC_XML = "pac_xml"
_BOM = "\ufeff"
_STATIC_MESH = re.compile(r'<StaticMesh\b[^>]*?\bPath="([^"]*)"')
_PAMI_MATERIAL = re.compile(r"<Material\b([^>]*)>(.*?)</Material>", re.S)
_PAC_MATERIAL = re.compile(r"<SkinnedMeshMaterialWrapper\b([^>]*)>(.*?)</SkinnedMeshMaterialWrapper>", re.S)
_ATTR = re.compile(r'([A-Za-z_][\w.:-]*)="([^"]*)"')
_PAMI_PARAMETER = re.compile(r'<MaterialParameter(Texture|Color|Float)\b([^>]*?)/>')
_PAC_PARAMETER = re.compile(r'<MaterialParameter(Texture|Color|Float)\b([^>]*?)(/>|>(.*?)</MaterialParameter\1>)', re.S)
_REPRESENT = re.compile(r"<RepresentColor\b([^>]*?)/>")
_PATH_VALUE = re.compile(r'(\b(?:Value|_path|Path|_physicsFileName)=")([^"]*)(")')


class MaterialSidecarError(ValueError):
    """The text is not a material file this module reads, or an edit matches nothing."""


@dataclass(frozen=True, slots=True)
class SidecarParameter:
    kind: str
    name: str
    value: str
    material: str
    #: Absolute span of the value text inside the decoded document.
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class SidecarMaterial:
    name: str
    shader: str
    represent_color: Optional[tuple[float, float, float]]


@dataclass(frozen=True, slots=True)
class MaterialSidecar:
    format: str
    text: str
    bom: bool
    static_mesh: str
    materials: tuple[SidecarMaterial, ...]
    parameters: tuple[SidecarParameter, ...]

    @property
    def texture_paths(self) -> tuple[str, ...]:
        seen = []
        for parameter in self.parameters:
            if parameter.kind == "texture" and parameter.value and parameter.value not in seen:
                seen.append(parameter.value)
        return tuple(seen)

    def parameter(self, material: str, name: str) -> Optional[SidecarParameter]:
        return next((p for p in self.parameters if p.material == material and p.name == name), None)


def sidecar_format(path: str) -> str:
    lower = str(path or "").lower()
    if lower.endswith(".pami"):
        return FORMAT_PAMI
    if lower.endswith(".pac_xml"):
        return FORMAT_PAC_XML
    raise MaterialSidecarError(f"{path} is not a .pami or .pac_xml material file.")


def _decode(data: bytes | str) -> tuple[str, bool]:
    if isinstance(data, str):
        text = data
    else:
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MaterialSidecarError(f"The material file is not UTF-8 text: {exc}") from None
    if text.startswith(_BOM):
        return text[1:], True
    return text, False


def _encode(text: str, bom: bool, original) -> bytes | str:
    if isinstance(original, str):
        return (_BOM if bom else "") + text
    return ((_BOM if bom else "") + text).encode("utf-8")


def _attrs(text: str) -> dict[str, tuple[str, int, int]]:
    return {m.group(1): (m.group(2), m.start(2), m.end(2)) for m in _ATTR.finditer(text)}


def _read_pami(text: str) -> tuple[str, list, list]:
    if "<StaticMeshInstance" not in text:
        raise MaterialSidecarError("This is not a .pami material file (no <StaticMeshInstance>).")
    mesh = _STATIC_MESH.search(text)
    materials, parameters = [], []
    for block in _PAMI_MATERIAL.finditer(text):
        head = _attrs(block.group(1))
        name = (head.get("PrimitiveName") or head.get("Name") or ("", 0, 0))[0].strip()
        body_start = block.start(2)
        body = block.group(2)
        common = re.search(r'<Common\b[^>]*?\bMaterialName="([^"]*)"', body)
        represent = _REPRESENT.search(body)
        colour = None
        if represent:
            values = _attrs(represent.group(1))
            try:
                colour = tuple(float(values[axis][0]) for axis in ("x", "y", "z"))
            except (KeyError, ValueError):
                colour = None
            for axis in ("x", "y", "z"):
                if axis in values:
                    _value, s, e = values[axis]
                    offset = body_start + represent.start(1)
                    parameters.append(SidecarParameter("represent", f"RepresentColor.{axis}", _value, name,
                                                       offset + s, offset + e))
        materials.append(SidecarMaterial(name, common.group(1) if common else "", colour))
        for match in _PAMI_PARAMETER.finditer(body):
            values = _attrs(match.group(2))
            if "Name" not in values or "Value" not in values:
                continue
            value, s, e = values["Value"]
            offset = body_start + match.start(2)
            parameters.append(SidecarParameter(match.group(1).lower(), values["Name"][0], value, name,
                                               offset + s, offset + e))
    return (mesh.group(1) if mesh else ""), materials, parameters


def _read_pac_xml(text: str) -> tuple[str, list, list]:
    if "<SkinnedMeshMaterialWrapper" not in text and "<ModelPropertyList" not in text:
        raise MaterialSidecarError("This is not a .pac_xml material file (no <ModelPropertyList>).")
    materials, parameters = [], []
    for block in _PAC_MATERIAL.finditer(text):
        head = _attrs(block.group(1))
        name = (head.get("_subMeshName") or ("", 0, 0))[0].strip()
        body_start = block.start(2)
        body = block.group(2)
        shader = re.search(r'<Material\b[^>]*?\b_materialName="([^"]*)"', body)
        materials.append(SidecarMaterial(name, shader.group(1) if shader else "", None))
        for match in _PAC_PARAMETER.finditer(body):
            values = _attrs(match.group(2))
            pname = (values.get("_name") or values.get("StringItemID") or ("", 0, 0))[0]
            if not pname:
                continue
            kind = match.group(1).lower()
            if kind == "texture":
                inner = match.group(4) or ""
                found = re.search(r'<ResourceReferencePath_ITexture\b[^>]*?\b_path="([^"]*)"', inner)
                if not found:
                    continue
                offset = body_start + match.start(4)
                parameters.append(SidecarParameter("texture", pname, found.group(1), name,
                                                   offset + found.start(1), offset + found.end(1)))
            elif "_value" in values:
                value, s, e = values["_value"]
                offset = body_start + match.start(2)
                parameters.append(SidecarParameter(kind, pname, value, name, offset + s, offset + e))
    return "", materials, parameters


def read_material_sidecar(data: bytes | str, path: str = "") -> MaterialSidecar:
    """Read a `.pami` or `.pac_xml`; the format comes from `path`, else from the text."""

    text, bom = _decode(data)
    kind = sidecar_format(path) if path else (FORMAT_PAMI if "<StaticMeshInstance" in text else FORMAT_PAC_XML)
    mesh, materials, parameters = _read_pami(text) if kind == FORMAT_PAMI else _read_pac_xml(text)
    return MaterialSidecar(kind, text, bom, mesh, tuple(materials), tuple(parameters))


def _splice(text: str, edits: Iterable[tuple[int, int, str]]) -> str:
    out, last = [], 0
    for start, end, value in sorted(edits):
        if start < last:
            raise MaterialSidecarError("Two edits overlap in one material file.")
        out.append(text[last:start])
        out.append(value)
        last = end
    out.append(text[last:])
    return "".join(out)


def _xml_attr(value: str) -> str:
    if any(ch in value for ch in '"<>&'):
        raise MaterialSidecarError(f"{value!r} cannot be written into a material file.")
    return value


def set_static_mesh(data: bytes | str, mesh_path: str) -> bytes | str:
    """The `.pami` with its `<StaticMesh Path>` pointed at `mesh_path`."""

    sidecar = read_material_sidecar(data, "x.pami")
    match = _STATIC_MESH.search(sidecar.text)
    if match is None:
        raise MaterialSidecarError("The material file names no static mesh.")
    text = _splice(sidecar.text, [(match.start(1), match.end(1), _xml_attr(str(mesh_path)))])
    return _encode(text, sidecar.bom, data)


def _colour_numbers(value: str) -> tuple[float, float, float]:
    parts = str(value).replace(",", " ").split()
    numbers = tuple(float(part) for part in parts)
    if len(numbers) != 3 or any(not math.isfinite(n) for n in numbers):
        raise MaterialSidecarError(f"{value!r} is not three colour numbers.")
    return numbers  # type: ignore[return-value]


def _hex_colour(numbers: tuple[float, float, float], old: str) -> str:
    alpha = old[7:9] if old.startswith("#") and len(old) == 9 else "ff"
    channels = "".join(f"{max(0, min(255, round(value * 255))):02x}" for value in numbers)
    return f"#{channels}{alpha}"


def _format_value(sidecar: MaterialSidecar, parameter: SidecarParameter, kind: str, value: str) -> str:
    if kind == "texture":
        return _xml_attr(str(value).replace("\\", "/").strip())
    if kind == "float":
        number = float(value)
        if not math.isfinite(number):
            raise MaterialSidecarError(f"{parameter.name}: needs a finite number.")
        return f"{number:.6f}"
    numbers = _colour_numbers(value)
    if sidecar.format == FORMAT_PAC_XML:
        return _hex_colour(numbers, parameter.value)
    return " ".join(f"{number:.6f}" for number in numbers)


def apply_material_edit(data: bytes | str, *, parameter: str, value: str, kind: str = "texture",
                        material: str = "", path: str = "") -> tuple[bytes | str, int]:
    """Set `parameter` in `material` (every material when ""); returns (edited data, values matched).

    Only values the file already has are set; a parameter the file does not ship is
    reported as zero matches, never inserted. A value already equal still counts. `RepresentColor` edits a `.pami`
    material's representative colour.
    """

    sidecar = read_material_sidecar(data, path)
    kind = str(kind or "").lower()
    wanted = str(parameter or "").strip()
    edits = []
    if wanted == "RepresentColor":
        if kind != "color" or sidecar.format != FORMAT_PAMI:
            raise MaterialSidecarError("RepresentColor is a .pami colour.")
        numbers = _colour_numbers(value)
        for item in sidecar.parameters:
            if item.kind == "represent" and (not material or item.material == material):
                axis = "xyz".index(item.name[-1])
                edits.append((item.start, item.end, f"{numbers[axis]:.6f}"))
    else:
        for item in sidecar.parameters:
            if item.name != wanted or (material and item.material != material) or item.kind != kind:
                continue
            edits.append((item.start, item.end, _format_value(sidecar, item, kind, value)))
    return _encode(_splice(sidecar.text, edits), sidecar.bom, data), len(edits)


def retarget_sidecar_paths(data: bytes | str, mapping: Mapping[str, str], path: str = "") -> tuple[bytes | str, int]:
    """Point every path attribute that equals a key of `mapping` at its value.

    Compares without case or a leading slash and keeps the file's own spelling of
    anything it does not change. Used when a clone owns its own copy of a texture, mesh
    or physics file (a `.pac_xml` names its physics in `_physicsFileName`). Returns
    (data, paths changed).
    """

    text, bom = _decode(data)
    wanted = {str(old).replace("\\", "/").strip().strip("/").lower(): str(new) for old, new in mapping.items()}
    edits = []
    for match in _PATH_VALUE.finditer(text):
        current = match.group(2)
        key = current.replace("\\", "/").strip().strip("/").lower()
        if key in wanted:
            new = wanted[key]
            if current.startswith("/") and not new.startswith("/"):
                new = "/" + new
            edits.append((match.start(2), match.end(2), _xml_attr(new)))
    return _encode(_splice(text, edits), bom, data), len(edits)
