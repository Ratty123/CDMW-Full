"""Rewrite material wrappers of a `.pac_xml` into the game's plain-PBR shader shape.

An imported glTF model brings PBR textures: an albedo, a normal map, a metallic/
roughness map, sometimes an emissive. The Builder's Full Import keeps the template's
layered `SkinnedMeshStandard_Ver2` material and smuggles those textures into it
(albedo through an overlay slot, roughness clamped to matte); the game then draws
its own detail layers over them. The shipped shader for texture-driven surfaces is
`SkinnedMeshStandard`: on 12,966 shipped `.pac_xml` files it carries

    _baseColorTexture   the albedo                (DXT1, or DXT5 with alpha)
    _normalTexture      the normal map            (BC5U)
    _materialTexture    the `_sp` map: G roughness, B metalness   (DXT1)
    _heightTexture, _maskTexture, _renderSettingFlag  (optional)

and nothing of the layer machinery (274 one-hand and 116 two-hand weapon materials
ship this way). `SkinnedMeshEmissive` is the same set plus `_emissiveIntensityTexture`,
`_emissiveColor` and `_emissiveIntensity` (140 shipped materials).

The `ItemID` of a well-known parameter is a small number counting down to the last
well-known one; shipped files disagree on the exact numbers for the same set (base
2 on 984 files, 7 on 158), so they cannot matter to the game and the most common
pattern is used. Everything else about a wrapper (its own attributes, its place in
the file, the file's newline convention and indentation) is kept.

This module is text in, text out; it reads no archives and knows no textures beyond
their paths. The `.pac` binary names no shader and no texture (checked on the
shipped swords), so the material a submesh draws with is this file's alone.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Callable, Dict, Mapping, Optional, Tuple

STANDARD_SHADER = "SkinnedMeshStandard"
EMISSIVE_SHADER = "SkinnedMeshEmissive"
TRANSLUCENT_SHADER = "SkinnedMeshTranslucent"
LAYERED_SHADER = "SkinnedMeshStandard_Ver2"

#: `_emissiveIntensityTexture`, `_emissiveColor`, `_emissiveIntensity` on every shipped
#: emissive material (`_emissiveIntensity` also ships as 2620614880788478 on some).
_EMISSIVE_TEXTURE_ID = "1638159983050750"
_EMISSIVE_COLOR_ID = "2065176433000446"
_EMISSIVE_INTENSITY_ID = "3419583792807934"

_WRAPPER_RE = re.compile(
    r'<SkinnedMeshMaterialWrapper\b(?P<attrs>[^>]*)>(?P<body>.*?)</SkinnedMeshMaterialWrapper>',
    re.S,
)
#: Every colour variant of a model lists its parts in one of these.
_VARIANT_RE = re.compile(r'<Vector Name="_subMeshResources"')
_MATERIAL_RE = re.compile(
    r'(?P<indent>[ \t]*)<Material Name="_resourceMaterial" _materialName="(?P<shader>[^"]*)">(?P<body>.*?)</Material>',
    re.S,
)
_PARAM_RE = re.compile(
    r'<MaterialParameter(?P<kind>\w+) StringItemID="(?P<name>[^"]+)" ItemID="(?P<item_id>\d+)" _name="[^"]*"'
    r'(?: _value="(?P<value>[^"]*)")? Index="(?P<index>\d+)"\s*(?:/>|>(?P<inner>.*?)</MaterialParameter\w+>)',
    re.S,
)
_TEXTURE_PATH_RE = re.compile(r'<ResourceReferencePath_ITexture Name="_value" _path="(?P<path>[^"]*)"')
_SUBMESH_RE = re.compile(r'_subMeshName="(?P<name>[^"]*)"')


class PacXmlMaterialError(ValueError):
    """The text is not a `.pac_xml` this module can rewrite."""


@dataclass(frozen=True, slots=True)
class MaterialParameter:
    kind: str
    name: str
    item_id: str
    value: str
    index: int
    texture_path: str = ""


@dataclass(frozen=True, slots=True)
class MaterialWrapper:
    """One `<SkinnedMeshMaterialWrapper>` and the `<Material>` it draws with."""

    submesh_name: str
    shader: str
    parameters: Tuple[MaterialParameter, ...]
    #: character offsets of the `<Material ...>...</Material>` block in the text, the
    #: block's own indentation included
    start: int
    end: int
    indent: str

    @property
    def textures(self) -> Dict[str, str]:
        """parameter name -> texture path, for the texture parameters."""

        return {p.name: p.texture_path for p in self.parameters if p.kind == "Texture" and p.texture_path}

    def value(self, name: str) -> Optional[str]:
        for parameter in self.parameters:
            if parameter.name == name:
                return parameter.value
        return None


@dataclass(frozen=True, slots=True)
class PlainMaterial:
    """What a rewritten wrapper draws with. Paths are game-relative texture paths."""

    base: str
    normal: str = ""
    #: the `_sp` map (G roughness, B metalness)
    material: str = ""
    emissive_texture: str = ""
    #: `#RRGGBBAA` as the file writes colours; used only with an emissive texture
    emissive_color: str = "#FFFFFFFF"
    emissive_intensity: float = 1.0
    #: `_renderSettingFlag`; None leaves it out (as most shipped weapon materials do)
    render_flag: Optional[int] = None
    #: Opt-in absorption controls, not conventional texture alpha blending.
    translucency: Optional[Tuple[float, float]] = None

    @property
    def shader(self) -> str:
        if self.translucency is not None:
            return TRANSLUCENT_SHADER
        return EMISSIVE_SHADER if self.emissive_texture else STANDARD_SHADER


@dataclass(frozen=True, slots=True)
class RewriteResult:
    text: str
    rewritten: Tuple[str, ...]
    #: submesh names the caller named that the file has no wrapper for
    missing: Tuple[str, ...] = ()
    notes: Tuple[str, ...] = field(default_factory=tuple)


def find_material_wrappers(text: str) -> Tuple[MaterialWrapper, ...]:
    """Every material wrapper in the file, in file order."""

    out = []
    for wrapper in _WRAPPER_RE.finditer(text):
        submesh = _SUBMESH_RE.search(wrapper.group("attrs"))
        body_start = wrapper.start("body")
        material = _MATERIAL_RE.search(wrapper.group("body"))
        if material is None:
            continue
        parameters = []
        for param in _PARAM_RE.finditer(material.group("body")):
            inner = param.group("inner") or ""
            texture = _TEXTURE_PATH_RE.search(inner)
            parameters.append(MaterialParameter(
                kind=param.group("kind"),
                name=param.group("name"),
                item_id=param.group("item_id"),
                value=param.group("value") or "",
                index=int(param.group("index")),
                texture_path=texture.group("path") if texture else "",
            ))
        out.append(MaterialWrapper(
            submesh_name=submesh.group("name") if submesh else "",
            shader=material.group("shader"),
            parameters=tuple(parameters),
            start=body_start + material.start(),
            end=body_start + material.end(),
            indent=material.group("indent"),
        ))
    return tuple(out)


def repeated_wrapper_names(text: str) -> frozenset[str]:
    """Keys of the part names that one colour variant of the file lists more than once.

    A file repeats every part in each of its colour variants, which is no conflict: the
    name still stands for one part.
    """

    starts = [match.start() for match in _VARIANT_RE.finditer(text)]
    seen, repeated = set(), set()
    for wrapper in find_material_wrappers(text):
        key = bisect_right(starts, wrapper.start), wrapper_key(wrapper.submesh_name)
        if key in seen:
            repeated.add(key[1])
        seen.add(key)
    return frozenset(repeated)


def rename_wrappers(text: str, rename: Callable[[MaterialWrapper], Optional[str]]) -> str:
    """Give wrappers another part name; ``rename`` returns None for those that keep theirs."""

    names = {wrapper.start: rename(wrapper) for wrapper in find_material_wrappers(text)}

    def edit(match: "re.Match[str]") -> str:
        material = _MATERIAL_RE.search(match.group("body"))
        name = names.get(match.start("body") + material.start()) if material is not None else None
        submesh = _SUBMESH_RE.search(match.group("attrs"))
        if name is None or submesh is None:
            return match.group()
        start = match.start("attrs") - match.start()
        return (match.group()[:start + submesh.start("name")] + name + match.group()[start + submesh.end("name"):])

    return _WRAPPER_RE.sub(edit, text)


def wrapper_key(name: object) -> str:
    """Normalize a XML wrapper or part name for matching (trimmed and case-folded)."""

    return str(name or "").strip().casefold()


def authored_translucency_values(text: str) -> Dict[str, Tuple[float, float]]:
    """Thickness and extinction of authored translucent wrappers, keyed by folded part name.

    Absent rows read the game's declared defaults (0.02, 0.3); unusable values are skipped.
    """

    values: Dict[str, Tuple[float, float]] = {}
    for wrapper in find_material_wrappers(text):
        if wrapper.shader != TRANSLUCENT_SHADER:
            continue
        try:
            pair = (float(wrapper.value("_thickness") or 0.02), float(wrapper.value("_extinctionCoefficient") or 0.3))
        except ValueError:
            continue
        if all(math.isfinite(value) and 0 <= value <= 1 for value in pair):
            values.setdefault(wrapper_key(wrapper.submesh_name), pair)
    return values


def _newline_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def plain_material_xml(material: PlainMaterial, *, indent: str = "", newline: str = "\n") -> str:
    """The `<Material>` block for `material`, indented like the block it replaces.

    Well-known parameters take the countdown `ItemID`s the most common shipped pattern
    uses (base first); the emissive ones the hashed ids every shipped emissive
    material carries. Indices run in file order.
    """

    if not material.base:
        raise PacXmlMaterialError("a plain material needs a base colour texture")
    if material.translucency is not None:
        if len(material.translucency) != 2 or any(not 0 <= value <= 1 for value in material.translucency):
            raise PacXmlMaterialError("translucency needs thickness and extinction in 0..1")
    known = [("_baseColorTexture", material.base)]
    if material.normal:
        known.append(("_normalTexture", material.normal))
    if material.material:
        known.append(("_materialTexture", material.material))
    lines = []
    tab = "\t"
    inner = indent + tab
    lines.append(f'{indent}<Material Name="_resourceMaterial" _materialName="{material.shader}">')
    lines.append(f'{inner}<Vector Name="_permutations"/>')
    lines.append(f'{inner}<Vector Name="_parameters">')
    p_indent = inner + tab
    t_indent = p_indent + tab
    index = 0
    # the countdown leaves 0 for the render flag when there is one, as the shipped files do
    count = len(known) + (1 if material.render_flag is not None else 0)
    for position, (name, path) in enumerate(known):
        item_id = count - 1 - position
        lines.append(f'{p_indent}<MaterialParameterTexture StringItemID="{name}" ItemID="{item_id}" _name="{name}" Index="{index}">')
        lines.append(f'{t_indent}<ResourceReferencePath_ITexture Name="_value" _path="{path}"/>')
        lines.append(f'{p_indent}</MaterialParameterTexture>')
        index += 1
    if material.render_flag is not None:
        lines.append(
            f'{p_indent}<MaterialParameterBitFlag32 StringItemID="_renderSettingFlag" ItemID="0" _name="_renderSettingFlag" '
            f'_value="{int(material.render_flag)}" Index="{index}"/>'
        )
        index += 1
    if material.translucency is not None:
        # Stable parameter IDs observed in stock SkinnedMeshTranslucent sidecars.
        for name, item_id, value in (
            ("_thickness", "3214133184954366", material.translucency[0]),
            ("_extinctionCoefficient", "3161969463918590", material.translucency[1]),
        ):
            lines.append(
                f'{p_indent}<MaterialParameterFloat StringItemID="{name}" ItemID="{item_id}" '
                f'_name="{name}" _value="{float(value):.6f}" Index="{index}"/>'
            )
            index += 1
    if material.emissive_texture:
        # SkinnedMeshTranslucentParameterSet also declares this map and colour.
        # Retain strength for round trips; its game interpretation may differ.
        lines.append(
            f'{p_indent}<MaterialParameterTexture StringItemID="_emissiveIntensityTexture" ItemID="{_EMISSIVE_TEXTURE_ID}" '
            f'_name="_emissiveIntensityTexture" Index="{index}">'
        )
        lines.append(f'{t_indent}<ResourceReferencePath_ITexture Name="_value" _path="{material.emissive_texture}"/>')
        lines.append(f'{p_indent}</MaterialParameterTexture>')
        index += 1
        lines.append(
            f'{p_indent}<MaterialParameterColor StringItemID="_emissiveColor" ItemID="{_EMISSIVE_COLOR_ID}" '
            f'_name="_emissiveColor" _value="{material.emissive_color}" Index="{index}"/>'
        )
        index += 1
        lines.append(
            f'{p_indent}<MaterialParameterFloat StringItemID="_emissiveIntensity" ItemID="{_EMISSIVE_INTENSITY_ID}" '
            f'_name="_emissiveIntensity" _value="{float(material.emissive_intensity):.6f}" Index="{index}"/>'
        )
        index += 1
    lines.append(f'{inner}</Vector>')
    lines.append(f'{indent}</Material>')
    return newline.join(lines)


def rewrite_emission(text: str, settings: Mapping[str, Tuple[str, str, float]]) -> str:
    """Change selected emission while retaining the authored material's other inputs."""
    if len(text) > 16 * 1024 * 1024:
        raise PacXmlMaterialError("Glow material sidecar exceeds the supported size limit.")
    settings = {wrapper_key(name): values for name, values in settings.items()}
    edits, found = [], set()
    for wrapper in find_material_wrappers(text):
        name = wrapper_key(wrapper.submesh_name)
        if name not in settings:
            continue
        found.add(name)
        texture, color, strength = settings[name]
        from cdmw.core.pac_xml_emission import validate_emission_shader, append_emission_parameter
        validate_emission_shader(wrapper)
        # Only the three emission parameter rows below are copied from this helper
        # block. Layered source shaders need not declare a plain base texture.
        material = PlainMaterial(base="emission-parameter-template",
                                 emissive_texture=texture, emissive_color=color, emissive_intensity=strength)
        generated = plain_material_xml(material)
        block = text[wrapper.start:wrapper.end]
        if wrapper.shader != TRANSLUCENT_SHADER:
            shader = "SkinnedMeshEmissive_Ver2" if wrapper.shader.endswith("_Ver2") else EMISSIVE_SHADER
            block = block.replace(f'_materialName="{wrapper.shader}"', f'_materialName="{shader}"', 1)
        for kind, parameter in (("Texture", "_emissiveIntensityTexture"),
                                ("Color", "_emissiveColor"), ("Float", "_emissiveIntensity")):
            pattern = (r'<MaterialParameter' + kind + r'\b[^>]*\bStringItemID="' + parameter + r'"[^>]*'
                       + (r'>.*?</MaterialParameterTexture>' if kind == "Texture" else r'/>'))
            block = re.sub(pattern, "", block, flags=re.S)
            row = re.search(pattern, generated, flags=re.S).group(0)
            used = [int(index) for index in re.findall(r'\bIndex="(\d+)"', block)]
            row = re.sub(r'\bIndex="\d+"', f'Index="{max(used, default=-1) + 1}"', row, count=1)
            block = append_emission_parameter(block, row)
        edits.append((wrapper.start, wrapper.end, block))
    if settings.keys() - found:
        raise PacXmlMaterialError("Glow material bindings were not found: " + ", ".join(sorted(settings.keys() - found)))
    for start, end, block in reversed(edits):
        text = text[:start] + block + text[end:]
    return text


def _append_parameters_row(block: str, row: str, newline: str, indent: str = "") -> str:
    """Insert a parameter row into `<Vector Name="_parameters">`, expanding self-closing vectors."""
    header = re.search(r'<Vector\b[^>]*\bName=["\']_parameters["\'][^>]*>', block)
    if header is None:
        position = block.rfind("</Vector>")
        if position < 0:
            raise PacXmlMaterialError("The material has no editable parameter vector.")
        return block[:position] + row + newline + indent + block[position:]
    if header.group().endswith("/>"):
        return block[:header.start()] + header.group()[:-2] + ">" + newline + row + newline + "</Vector>" + block[header.end():]
    depth = 1
    for tag in re.finditer(r'<(/?)Vector\b[^>]*>', block[header.end():]):
        if tag.group(1):
            depth -= 1
        elif not tag.group().endswith("/>"):
            depth += 1
        if depth == 0:
            end = header.end() + tag.start()
            return block[:end] + row + newline + indent + block[end:]
    raise PacXmlMaterialError("The material parameter vector is incomplete.")


def rewrite_translucency(text: str, settings: Mapping[str, Tuple[float, float]], *,
                         material_paths: Mapping[str, str] | None = None) -> str:
    """Edit only selected shaders and absorption, retaining every other parameter."""
    if len(text) > 16 * 1024 * 1024:
        raise PacXmlMaterialError("Translucency material sidecar exceeds the supported size limit.")
    settings = {wrapper_key(name): values for name, values in settings.items()}
    material_paths = {wrapper_key(name): path for name, path in (material_paths or {}).items()}
    if material_paths.keys() - settings.keys():
        raise PacXmlMaterialError("Surface overrides must belong to selected translucent materials.")
    for values in settings.values():
        if len(values) != 2 or any(not 0 <= value <= 1 for value in values):
            raise PacXmlMaterialError("translucency needs thickness and extinction in 0..1")
    edits, found = [], set()
    for wrapper in find_material_wrappers(text):
        name = wrapper_key(wrapper.submesh_name)
        if name not in settings:
            continue
        if not wrapper.textures.get("_baseColorTexture"):
            raise PacXmlMaterialError(
                f"{wrapper.submesh_name}: this material has no base colour texture. "
                "Convert it to Plain PBR before using translucency."
            )
        found.add(name)
        block = text[wrapper.start:wrapper.end]
        block = block.replace(f'_materialName="{wrapper.shader}"', f'_materialName="{TRANSLUCENT_SHADER}"', 1)
        newline = _newline_of(block)
        if name in material_paths:
            from xml.sax.saxutils import escape

            block = re.sub(r'<MaterialParameterTexture\b[^>]*\bStringItemID="_materialTexture"[^>]*>.*?</MaterialParameterTexture>',
                           "", block, flags=re.S)
            index = max((int(i) for i in re.findall(r'\bIndex="(\d+)"', block)), default=-1) + 1
            path = escape(material_paths[name], {'"': '&quot;'})
            row = (f'<MaterialParameterTexture StringItemID="_materialTexture" ItemID="6" _name="_materialTexture" Index="{index}">'
                   f'<ResourceReferencePath_ITexture Name="_value" _path="{path}"/></MaterialParameterTexture>')
            block = _append_parameters_row(block, row, newline)
        for parameter, item_id, value in (
            ("_thickness", "3214133184954366", settings[name][0]),
            ("_extinctionCoefficient", "3161969463918590", settings[name][1]),
        ):
            block = re.sub(r'<MaterialParameterFloat\b[^>]*\bStringItemID="' + parameter
                           + r'"[^>]*/>', "", block)
            used = [int(index) for index in re.findall(r'\bIndex="(\d+)"', block)]
            row = (f'<MaterialParameterFloat StringItemID="{parameter}" ItemID="{item_id}" '
                   f'_name="{parameter}" _value="{value:.6f}" Index="{max(used, default=-1) + 1}"/>')
            block = _append_parameters_row(block, row, newline, wrapper.indent + "\t")
        edits.append((wrapper.start, wrapper.end, block))
    if settings.keys() - found:
        raise PacXmlMaterialError("Translucency material bindings were not found: " + ", ".join(sorted(settings.keys() - found)))
    for start, end, block in reversed(edits):
        text = text[:start] + block + text[end:]
    return text


def rewrite_materials(text: str, replacements: Mapping[str, PlainMaterial]) -> RewriteResult:
    """Replace the `<Material>` of each named wrapper (by `_subMeshName`, case-insensitive)
    with the plain material given for it. Wrappers not named are left byte for byte."""

    wrappers = find_material_wrappers(text)
    if not wrappers:
        raise PacXmlMaterialError("no material wrappers were found in the sidecar")
    wanted = {wrapper_key(name): material for name, material in replacements.items()}
    newline = _newline_of(text)
    pieces = []
    cursor = 0
    rewritten = []
    for wrapper in wrappers:
        material = wanted.get(wrapper_key(wrapper.submesh_name))
        if material is None:
            continue
        pieces.append(text[cursor:wrapper.start])
        pieces.append(plain_material_xml(material, indent=wrapper.indent, newline=newline))
        cursor = wrapper.end
        rewritten.append(wrapper.submesh_name)
    pieces.append(text[cursor:])
    seen = {wrapper_key(name) for name in rewritten}
    missing = tuple(name for name in replacements if wrapper_key(name) not in seen)
    return RewriteResult(text="".join(pieces), rewritten=tuple(rewritten), missing=missing)


__all__ = [
    "EMISSIVE_SHADER",
    "LAYERED_SHADER",
    "STANDARD_SHADER",
    "MaterialParameter",
    "MaterialWrapper",
    "PacXmlMaterialError",
    "PlainMaterial",
    "RewriteResult",
    "wrapper_key",
    "authored_translucency_values",
    "find_material_wrappers",
    "repeated_wrapper_names",
    "plain_material_xml",
    "rewrite_materials",
    "rewrite_emission",
    "rewrite_translucency",
]
