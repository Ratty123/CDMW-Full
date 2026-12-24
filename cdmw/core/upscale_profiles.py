from __future__ import annotations

import re
import shutil
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from cdmw.constants import (
    SUPPORTED_DDS_FORMAT_CHOICES,
    UPSCALE_TEXTURE_PRESET_ALL,
    UPSCALE_TEXTURE_PRESET_BALANCED,
    UPSCALE_TEXTURE_PRESET_COLOR_UI,
    UPSCALE_TEXTURE_PRESET_COLOR_UI_EMISSIVE,
)
from cdmw.core.classification_registry import get_registered_texture_classification
from cdmw.core.common import raise_if_cancelled
from cdmw.domain.textures.semantics import (
    _PRESET_UPSCALE_TYPES,
    TextureUpscaleDecision,
    is_png_intermediate_high_risk,
    is_technical_texture_type,
    should_upscale_texture,
)

_PATH_TEXTURE_TYPE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("ui", re.compile(r"(^|[/\\])(ui|hud|menu|cursor|button|font)([/\\]|_|-|$)", re.IGNORECASE)),
    ("impostor", re.compile(r"(?:^|[_/\\-])impostor(?:$|[_/\\-])", re.IGNORECASE)),
)

_STEM_TEXTURE_TYPE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("normal", re.compile(r"(?:^|[_-])(wn|n|no|nor|normal|nrm|norm|normalmap|detailnormal|grimenormal)(?:$|[_-])", re.IGNORECASE)),
    (
        "vector",
        re.compile(
            r"(?:^|[_-])(xvector|yvector|zvector|vector|flow|velocity|pivotpainter|pivotpos|pivot|position|pos|dr|op)(?:$|[_-])",
            re.IGNORECASE,
        ),
    ),
    (
        "height",
        re.compile(
            r"(?:^|[_-])(height|hgt|hei|he|h|disp|displacement|dmap|depth|bump|parallax|pom|ssdm)(?:$|[_-])",
            re.IGNORECASE,
        ),
    ),
    ("roughness", re.compile(r"(?:^|[_-])(roughness|rough|rgh|gloss|gls|glossiness|smooth|smoothness)(?:$|[_-])", re.IGNORECASE)),
    (
        "mask",
        re.compile(
            r"(?:^|[_-])(ma|mg|m|mat|material|mask|masks|mask_1bit|mask_amg|orm|rma|mra|arm|ao|mixed_ao|opacity|alpha|1bit|grayscale|metal|metallic|metalness|spec|specular|sp|subsurface|detailmask|detailmaterial|colorblendingmask|grimematerial|emi|d)(?:$|[_-])",
            re.IGNORECASE,
        ),
    ),
    ("emissive", re.compile(r"(?:^|[_-])(emc|emissive|glow|illum|emit|emi|em)(?:$|[_-])", re.IGNORECASE)),
    ("color", re.compile(r"(?:^|[_-])(diff|dif|di|diffuse|albedo|alb|base|basecolor|base_color|bc|bcol|color|colour|col|detaildiffuse|detailcolor|grimediffuse)(?:$|[_-])", re.IGNORECASE)),
)

# How the game's own material files name the textures that carry no usual suffix: a base color ends in its
# number (sometimes with one more letter), overlay colors in _o or _old, scars in _scar and decals in _dec.
_GAME_COLOR_STEM_PATTERN = re.compile(r"(?:\d[a-z]?|_(?:o|old|over|overlay|scar|dec))$")
_COLOR_DDS_FORMAT_PREFIXES = ("BC1", "BC2", "BC3", "BC7", "R8G8B8A8", "B8G8R8A8")
_COLOR_INFIX_PATTERN = re.compile(r"[_-]cd(?:$|[_-])", re.IGNORECASE)

_EXACT_STEM_TEXTURE_TYPE_OVERRIDES: Dict[str, str] = {
    "snownormal": "normal",
    "snowmask": "mask",
    "nonetexturespecular": "mask",
}

_GROUP_SUFFIX_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"_(?:cd|dif|diff|di|color|colour|col|c|albedo|alb|base|basecolor|base_color|bc|bcol|detaildiffuse|detailcolor|grimediffuse)$", re.IGNORECASE),
    re.compile(r"_d$", re.IGNORECASE),
    re.compile(
        r"_(?:wn|n|no|nor|nm|nrm|norm|normal|normalmap|normal_greenup|normal_green_up|normal_opengl|normal_ogl|normal_gl|normal_directx|normal_dx|detailnormal|grimenormal)$",
        re.IGNORECASE,
    ),
    re.compile(r"_(?:xvector|yvector|zvector|vector|pivotpos|pivot|position|pos|flow|velocity|dr|op)$", re.IGNORECASE),
    re.compile(r"_(?:height|hgt|hei|he|h|disp|displacement|dmap|bump|parallax|pom|ssdm|depth)$", re.IGNORECASE),
    re.compile(r"_(?:mask_1bit)$", re.IGNORECASE),
    re.compile(r"_(?:1bit)$", re.IGNORECASE),
    re.compile(r"_(?:mask_amg)$", re.IGNORECASE),
    re.compile(r"_(?:ct)$", re.IGNORECASE),
    re.compile(r"_(?:sp|spec|specular|gloss|gls)$", re.IGNORECASE),
    re.compile(r"_(?:ma|mg|m|mat|material|mask|masks|orm|mra|rma|arm|ao|mixed_ao|o|metal|metallic|metalness|opacity|alpha|op|subsurface|detailmask|detailmaterial|colorblendingmask|grimematerial)$", re.IGNORECASE),
    re.compile(r"_(?:rough|roughness|rgh|smooth|smoothness)$", re.IGNORECASE),
    re.compile(r"_(?:em|emi|emc|emissive|glow|illum)$", re.IGNORECASE),
    re.compile(r"_(?:subsurface)$", re.IGNORECASE),
    re.compile(r"_(?:materials?|material|mat)$", re.IGNORECASE),
    re.compile(r"(?<=\d)[a-z]$", re.IGNORECASE),
)

_SIDECARE_EXTENSIONS = {".xml", ".pac_xml", ".material", ".shader", ".technique", ".json", ".pami"}
_TEXTURE_REFERENCE_EXTENSIONS = {".dds", ".png", ".jpg", ".jpeg", ".tga", ".bmp", ".tif", ".tiff"}

_PRESET_DESCRIPTIONS: Dict[str, str] = {
    UPSCALE_TEXTURE_PRESET_BALANCED: "Recommended first test. Upscale visible color/UI-style maps only; leave normals, masks, grayscale technical maps, vectors, and unknown maps unchanged.",
    UPSCALE_TEXTURE_PRESET_COLOR_UI: "Safer visible-only preset. Upscale color and UI textures only; leave technical maps unchanged.",
    UPSCALE_TEXTURE_PRESET_COLOR_UI_EMISSIVE: "Upscale color, UI, emissive, and impostor textures; leave technical maps unchanged.",
    UPSCALE_TEXTURE_PRESET_ALL: "Advanced/debug preset. Broadens eligibility to almost every image-like file, but planner/backend safety can still preserve technical maps unless you explicitly force an unsafe override.",
}

_ALL_TEXTURE_TYPES: Tuple[str, ...] = (
    "color",
    "ui",
    "emissive",
    "impostor",
    "normal",
    "height",
    "vector",
    "roughness",
    "mask",
    "unknown",
)

def _texture_path_text(path_value: object) -> str:
    return str(path_value or "").replace("\\", "/")


def _normalized_parameter_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


@dataclass(slots=True, frozen=True)
class TextureSidecarBinding:
    texture_path: str
    parameter_name: str = ""
    submesh_name: str = ""
    sidecar_path: str = ""
    sidecar_kind: str = ""
    linked_mesh_path: str = ""
    part_name: str = ""
    material_name: str = ""
    shader_family: str = ""
    texture_role: str = ""
    visualization_state: str = ""
    resolved_texture_exists: bool = False
    represent_color: Tuple[float, float, float] = ()
    tint_color: Tuple[float, float, float] = ()
    brightness: float = 1.0
    uv_scale: float = 1.0
    tile_type: str = ""
    srgb_mode: str = ""
    parameter_declared_by: str = ""
    material_output_quality: str = ""
    layer_role: str = ""
    layer_channel: str = ""
    blend_flags: Tuple[str, ...] = ()
    owner_slot_index: int = -1
    owner_wrapper_item_id: str = ""
    binding_authority: str = ""
    binding_disposition: str = ""
    source_kind: str = ""


@dataclass(slots=True, frozen=True)
class MaterialSidecarParameter:
    parameter_name: str
    tag_name: str
    string_item_id: str = ""
    item_id: str = ""
    index: int = -1
    value: str = ""
    texture_path: str = ""
    color_value: Tuple[float, float, float] = ()
    numeric_value: Optional[float] = None


@dataclass(slots=True, frozen=True)
class MaterialSidecarSlot:
    part_name: str
    material_name: str = ""
    shader_family: str = ""
    wrapper_item_id: str = ""
    owner_slot_index: int = -1
    texture_parameters: Tuple[MaterialSidecarParameter, ...] = ()
    color_parameters: Tuple[MaterialSidecarParameter, ...] = ()
    float_parameters: Tuple[MaterialSidecarParameter, ...] = ()
    flag_parameters: Tuple[MaterialSidecarParameter, ...] = ()
    byte4_parameters: Tuple[MaterialSidecarParameter, ...] = ()

    @property
    def visible_texture_count(self) -> int:
        count = 0
        for parameter in self.texture_parameters:
            key = _normalized_parameter_key(parameter.parameter_name)
            if any(token in key for token in ("mask", "material", "normal", "height", "displacement")):
                continue
            if any(token in key for token in ("base", "color", "diffuse", "albedo", "overlay", "emissive")):
                count += 1
        return count

    @property
    def is_emissive(self) -> bool:
        return "emissive" in _normalized_parameter_key(self.shader_family) or any(
            "emissive" in _normalized_parameter_key(parameter.parameter_name)
            for parameter in (*self.texture_parameters, *self.color_parameters, *self.float_parameters)
        )

    def parameter_value(self, parameter_name: str) -> str:
        wanted = _normalized_parameter_key(parameter_name)
        for parameter in (*self.flag_parameters, *self.byte4_parameters, *self.float_parameters, *self.color_parameters):
            if _normalized_parameter_key(parameter.parameter_name) == wanted:
                return parameter.value
        return ""


@dataclass(slots=True, frozen=True)
class MaterialSidecarProfile:
    sidecar_path: str
    sidecar_kind: str
    linked_mesh_path: str = ""
    materials: Tuple[MaterialSidecarSlot, ...] = ()

    @property
    def shader_families(self) -> Tuple[str, ...]:
        seen: set[str] = set()
        result: List[str] = []
        for material in self.materials:
            shader = str(material.shader_family or "").strip()
            key = shader.lower()
            if shader and key not in seen:
                seen.add(key)
                result.append(shader)
        return tuple(result)

    @property
    def texture_count(self) -> int:
        return sum(len(material.texture_parameters) for material in self.materials)


@dataclass(slots=True)
class TexturePresetDefinition:
    preset: str
    label: str
    description: str
    upscale_types: Tuple[str, ...]
    copy_types: Tuple[str, ...]
    warning: str = ""


@dataclass(slots=True)
class TextureSetBundle:
    group_key: str
    root_name: str
    members: List[str] = field(default_factory=list)
    texture_types: List[str] = field(default_factory=list)
    package_labels: List[str] = field(default_factory=list)
    sidecar_count: int = 0


@dataclass(slots=True)
class LooseTreeCopyResult:
    source_root: Path
    destination_root: Path
    total_files: int
    copied_files: int
    skipped_files: int
    overwritten_files: int
    created_dirs: int
    failed_files: int
    copied_paths: List[str] = field(default_factory=list)
    skipped_paths: List[str] = field(default_factory=list)
    failed_paths: List[str] = field(default_factory=list)


@dataclass(slots=True)
class NcnnRetryPlan:
    requested_tile_size: int
    candidate_tile_sizes: Tuple[int, ...]


@dataclass(slots=True)
class TextureSemanticProfile:
    path: str
    texture_type: str
    semantic_subtype: str
    confidence: int
    alpha_mode: str
    packed_channels: Tuple[str, ...] = ()
    evidence: List[str] = field(default_factory=list)


@dataclass(slots=True)
class TexturePreviewSample:
    mean_r: float
    mean_g: float
    mean_b: float
    mean_a: float
    luma_mean: float
    luma_range: float
    mean_chroma: float
    opaque_fraction: float
    transparent_fraction: float


def _strip_texture_sidecar_xml_namespace(tag: str) -> str:
    text = str(tag or "").strip()
    if "}" in text:
        return text.rsplit("}", 1)[-1]
    return text


def _looks_like_texture_sidecar_reference(value: str) -> bool:
    normalized = str(value or "").strip().strip("\x00").replace("\\", "/")
    if not normalized:
        return False
    if normalized.lower().startswith(("true", "false")):
        return False
    if len(normalized) < 3 or len(normalized) > 512:
        return False
    suffix = PurePosixPath(normalized).suffix.lower()
    if suffix in _TEXTURE_REFERENCE_EXTENSIONS:
        return True
    return "/" in normalized and ".dds" in normalized.lower()


def normalize_texture_reference_for_sidecar_lookup(value: str) -> str:
    normalized = str(value or "").strip().replace("\\", "/")
    if not normalized:
        return ""
    normalized = re.sub(r"/{2,}", "/", normalized)
    # PAMI level/proxy assets commonly serialize absolute-looking archive
    # references such as /leveldata/rootlevel/....dds. Archive indexes are
    # stored relative to the package root, so leading slashes must not force
    # a basename-only fallback.
    normalized = normalized.lstrip("/")
    return normalized.lower()


def _humanize_texture_parameter_name(parameter_name: str) -> str:
    raw_text = str(parameter_name or "").strip().lstrip("_")
    if not raw_text:
        return ""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_text)
    spaced = re.sub(r"[_\s]+", " ", spaced).strip()
    if not spaced:
        return ""
    return " ".join(part[:1].upper() + part[1:] for part in spaced.split())


def _texture_sidecar_kind(sidecar_path: str, sidecar_text: str) -> str:
    suffix = PurePosixPath(str(sidecar_path or "").replace("\\", "/")).suffix.lower()
    name = PurePosixPath(str(sidecar_path or "").replace("\\", "/")).name.lower()
    if name.endswith(".pac_xml"):
        return "pac_xml"
    if suffix == ".pami" or "<StaticMeshInstance" in sidecar_text:
        return "pami"
    if name.endswith(".pam_xml"):
        return "pam_xml"
    if name.endswith(".pamlod_xml"):
        return "pamlod_xml"
    if "<SkinnedMeshMaterialWrapper" in sidecar_text:
        return "pac_xml"
    return suffix.lstrip(".")


def _linked_mesh_path_from_sidecar(sidecar_path: str, sidecar_kind: str) -> str:
    normalized = str(sidecar_path or "").replace("\\", "/").strip()
    lowered = normalized.lower()
    if not normalized:
        return ""
    if sidecar_kind == "pac_xml" and lowered.endswith(".pac_xml"):
        linked = normalized[: -len(".pac_xml")] + ".pac"
        return linked.replace("/modelproperty/", "/model/")
    if sidecar_kind == "pam_xml" and lowered.endswith(".pam_xml"):
        return normalized[: -len(".pam_xml")] + ".pam"
    if sidecar_kind == "pamlod_xml" and lowered.endswith(".pamlod_xml"):
        return normalized[: -len(".pamlod_xml")] + ".pamlod"
    return ""


def _first_attr(element: ET.Element, names: Sequence[str]) -> str:
    for name in names:
        value = str(element.attrib.get(name) or "").strip()
        if value:
            return value
    return ""


def _parse_sidecar_float(value: str, default: float = 1.0) -> float:
    try:
        parsed = float(str(value or "").strip())
    except (TypeError, ValueError):
        return default
    if not (parsed == parsed) or parsed in (float("inf"), float("-inf")):
        return default
    return parsed


def _parse_sidecar_color(value: str) -> Tuple[float, float, float]:
    hex_text = str(value or "").strip()
    if re.fullmatch(r"#?[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", hex_text):
        normalized_hex = hex_text.lstrip("#")
        return (
            int(normalized_hex[0:2], 16) / 255.0,
            int(normalized_hex[2:4], 16) / 255.0,
            int(normalized_hex[4:6], 16) / 255.0,
        )
    parts = re.split(r"[\s,;]+", str(value or "").strip())
    values: List[float] = []
    for part in parts:
        if not part:
            continue
        try:
            values.append(float(part))
        except ValueError:
            continue
        if len(values) >= 3:
            break
    if len(values) >= 3:
        return tuple(max(0.0, min(2.0, value)) for value in values[:3])  # type: ignore[return-value]
    return ()


_RAW_XML_ATTRIBUTE_RE = re.compile(
    r"(?P<name>[A-Za-z_:][A-Za-z0-9_.:-]*)\s*=\s*(?P<quote>['\"])(?P<value>.*?)(?P=quote)",
    re.DOTALL,
)
_PAC_MODEL_PROPERTY_START_RE = re.compile(r"<(?:[A-Za-z_][\w.-]*:)?ModelProperty\b", re.IGNORECASE)
_PAC_MODEL_PROPERTY_END_RE = re.compile(r"</(?:[A-Za-z_][\w.-]*:)?ModelProperty\s*>", re.IGNORECASE)
_PAC_MATERIAL_WRAPPER_START_RE = re.compile(
    r"<(?P<tag>(?:[A-Za-z_][\w.-]*:)?SkinnedMeshMaterialWrapper)\b[^>]*>",
    re.IGNORECASE | re.DOTALL,
)
_PAC_TOLERANT_FIELD_BUCKET_BY_KIND = {
    "texture": "texture",
    "color": "color",
    "byte4": "byte4",
    "bool": "flag",
    "int": "flag",
    "uint": "flag",
    "bitflag32": "flag",
    "enum": "flag",
    "clothcategory": "flag",
    "lightpreset": "flag",
    "heightblendtype": "flag",
    "systemeffect": "flag",
    "float": "float",
    "float2": "float",
    "float3": "float",
    "half2": "float",
}


def _raw_xml_attribute(start_tag: str, names: Sequence[str]) -> str:
    wanted = {str(name).casefold() for name in names}
    for match in _RAW_XML_ATTRIBUTE_RE.finditer(str(start_tag or "")):
        if match.group("name").casefold() in wanted:
            return str(match.group("value") or "").strip()
    return ""


def _first_pac_model_property_fragment(sidecar_text: str) -> str:
    text = str(sidecar_text or "")
    start = _PAC_MODEL_PROPERTY_START_RE.search(text)
    if start is None:
        return text
    end = _PAC_MODEL_PROPERTY_END_RE.search(text, start.end())
    if end is not None:
        return text[start.start() : end.end()]
    next_start = _PAC_MODEL_PROPERTY_START_RE.search(text, start.end())
    return text[start.start() : (next_start.start() if next_start is not None else len(text))]


def _pac_field_parameter_record(field: object) -> MaterialSidecarParameter:
    value = str(getattr(field, "value", "") or "").strip()
    kind = str(getattr(field, "kind", "") or "").strip().casefold()
    parameter_type = str(getattr(field, "parameter_type", "") or "").strip()
    try:
        index = int(str(getattr(field, "index", "") or "").strip())
    except (TypeError, ValueError):
        index = -1
    numeric_value: Optional[float] = None
    if value:
        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            numeric_value = None
    return MaterialSidecarParameter(
        parameter_name=str(getattr(field, "parameter_name", "") or "").strip(),
        tag_name=(
            parameter_type
            if parameter_type.casefold().startswith("materialparameter")
            else f"MaterialParameter{parameter_type or kind.title()}"
        ),
        string_item_id=str(getattr(field, "parameter_name", "") or "").strip(),
        item_id=str(getattr(field, "item_id", "") or "").strip(),
        index=index,
        value=value,
        texture_path=value.replace("\\", "/") if kind == "texture" else "",
        color_value=_parse_sidecar_color(value) if kind == "color" else (),
        numeric_value=numeric_value,
    )


def _parse_tolerant_pac_xml_material_profile(
    sidecar_text: str,
    *,
    sidecar_path: str,
) -> MaterialSidecarProfile:
    """Recover the first PAC material group when the game XML is not strict XML.

    Some production PAC sidecars contain a malformed tag outside otherwise valid
    material wrappers.  The editor's PAC field reader can still parse each
    wrapper safely, so keep the same first-ModelProperty policy as the strict ET
    path and never fall back to filename-only material guesses.
    """

    from cdmw.domain.pac_xml_editor import parse_pac_xml_payload

    sidecar_kind = "pac_xml"
    linked_mesh_path = _linked_mesh_path_from_sidecar(sidecar_path, sidecar_kind)
    fragment = _first_pac_model_property_fragment(sidecar_text)
    starts = tuple(_PAC_MATERIAL_WRAPPER_START_RE.finditer(fragment))
    materials: List[MaterialSidecarSlot] = []
    order_key = lambda record: (
        record.index if record.index >= 0 else 999_999,
        record.parameter_name.lower(),
        record.texture_path.lower(),
    )
    for owner_slot_index, start in enumerate(starts):
        boundary = starts[owner_slot_index + 1].start() if owner_slot_index + 1 < len(starts) else len(fragment)
        wrapper_tag = str(start.group("tag") or "SkinnedMeshMaterialWrapper")
        close_re = re.compile(rf"</{re.escape(wrapper_tag)}\s*>", re.IGNORECASE)
        close = close_re.search(fragment, start.end(), boundary)
        if close is None:
            continue
        wrapper_text = fragment[start.start() : close.end()]
        try:
            document = parse_pac_xml_payload(wrapper_text.encode("utf-8"))
        except (TypeError, UnicodeError, ValueError):
            continue
        start_tag = start.group(0)
        part_name = _raw_xml_attribute(
            start_tag,
            ("_subMeshName", "subMeshName", "SubMeshName", "PrimitiveName", "primitiveName", "Name", "name"),
        )
        wrapper_item_id = _raw_xml_attribute(start_tag, ("ItemID", "itemID", "_itemID"))
        shader_family = next(
            (str(field.shader_name or "").strip() for field in document.fields if str(field.shader_name or "").strip()),
            "",
        )
        buckets: Dict[str, List[MaterialSidecarParameter]] = {
            "texture": [],
            "color": [],
            "float": [],
            "flag": [],
            "byte4": [],
        }
        for field in document.fields:
            record = _pac_field_parameter_record(field)
            kind = str(field.kind or "").strip().casefold()
            bucket = _PAC_TOLERANT_FIELD_BUCKET_BY_KIND.get(kind)
            if bucket is not None:
                buckets[bucket].append(record)
            elif record.numeric_value is not None:
                buckets["float"].append(record)
            else:
                buckets["flag"].append(record)
        if not any(buckets.values()):
            continue
        materials.append(
            MaterialSidecarSlot(
                part_name=part_name or f"Material {owner_slot_index}",
                material_name=part_name,
                shader_family=shader_family,
                wrapper_item_id=wrapper_item_id,
                owner_slot_index=owner_slot_index,
                texture_parameters=tuple(sorted(buckets["texture"], key=order_key)),
                color_parameters=tuple(sorted(buckets["color"], key=order_key)),
                float_parameters=tuple(sorted(buckets["float"], key=order_key)),
                flag_parameters=tuple(sorted(buckets["flag"], key=order_key)),
                byte4_parameters=tuple(sorted(buckets["byte4"], key=order_key)),
            )
        )
    return MaterialSidecarProfile(
        sidecar_path=sidecar_path,
        sidecar_kind=sidecar_kind,
        linked_mesh_path=linked_mesh_path,
        materials=tuple(materials),
    )


def _parse_sidecar_color_attrs(element: ET.Element) -> Tuple[float, float, float]:
    values: List[float] = []
    for name in ("x", "y", "z", "r", "g", "b", "_x", "_y", "_z", "_r", "_g", "_b"):
        raw = str(element.attrib.get(name) or "").strip()
        if not raw:
            continue
        try:
            values.append(float(raw))
        except ValueError:
            continue
        if len(values) >= 3:
            break
    if len(values) >= 3:
        return tuple(max(0.0, min(2.0, value)) for value in values[:3])  # type: ignore[return-value]
    return _parse_sidecar_color(_first_attr(element, ("Value", "_value", "value")))


def _sidecar_parameter_name(parameter: ET.Element) -> str:
    return _first_attr(
        parameter,
        (
            "_name",
            "StringItemID",
            "ParameterName",
            "parameterName",
            "_parameterName",
            "Name",
            "name",
            "ID",
            "id",
        ),
    )


def _sidecar_parameter_index(parameter: ET.Element) -> int:
    raw = _first_attr(parameter, ("Index", "index", "_index"))
    try:
        return int(raw)
    except (TypeError, ValueError):
        return -1


def _sidecar_parameter_value(parameter: ET.Element) -> str:
    return _first_attr(parameter, ("Value", "_value", "value", "_path", "path", "Path", "File", "file", "Texture", "texture"))


def _iter_sidecar_texture_paths(parameter: ET.Element) -> Iterable[str]:
    direct_value = _sidecar_parameter_value(parameter)
    if _looks_like_texture_sidecar_reference(direct_value):
        yield direct_value.replace("\\", "/")
    for resource in parameter.iter():
        if resource is parameter:
            continue
        resource_tag = _strip_texture_sidecar_xml_namespace(resource.tag)
        normalized_resource_tag = _normalized_parameter_key(resource_tag)
        tag_can_hold_texture = (
            resource_tag == "ResourceReferencePath_ITexture"
            or resource_tag == "TextureRef"
            or normalized_resource_tag == "textureref"
            or ("resourcereferencepath" in normalized_resource_tag and "texture" in normalized_resource_tag)
            or ("texture" in normalized_resource_tag and any(token in normalized_resource_tag for token in ("resource", "reference", "path", "file")))
        )
        if not tag_can_hold_texture:
            continue
        texture_path = _first_attr(resource, ("_path", "path", "Path", "_value", "Value", "value", "File", "file", "Texture", "texture"))
        if _looks_like_texture_sidecar_reference(texture_path):
            yield texture_path.replace("\\", "/")


def _material_parameter_record(parameter: ET.Element, *, texture_path: str = "") -> MaterialSidecarParameter:
    value = _sidecar_parameter_value(parameter)
    parsed_float: Optional[float] = None
    if value:
        try:
            parsed_float = float(str(value).strip())
        except (TypeError, ValueError):
            parsed_float = None
    return MaterialSidecarParameter(
        parameter_name=_sidecar_parameter_name(parameter),
        tag_name=_strip_texture_sidecar_xml_namespace(parameter.tag),
        string_item_id=_first_attr(parameter, ("StringItemID", "stringItemID", "_stringItemID")),
        item_id=_first_attr(parameter, ("ItemID", "itemID", "_itemID")),
        index=_sidecar_parameter_index(parameter),
        value=value,
        texture_path=texture_path.replace("\\", "/"),
        color_value=_parse_sidecar_color_attrs(parameter),
        numeric_value=parsed_float,
    )


def _material_definition_parameter_record(parameter: ET.Element) -> MaterialSidecarParameter:
    value = _first_attr(parameter, ("Value", "_value", "value", "DefaultValue", "defaultValue", "_defaultValue"))
    parsed_float: Optional[float] = None
    if value:
        try:
            parsed_float = float(str(value).strip())
        except (TypeError, ValueError):
            parsed_float = None
    return MaterialSidecarParameter(
        parameter_name=_sidecar_parameter_name(parameter),
        tag_name=_strip_texture_sidecar_xml_namespace(parameter.tag),
        string_item_id=_first_attr(parameter, ("StringItemID", "stringItemID", "_stringItemID")),
        item_id=_first_attr(parameter, ("ItemID", "itemID", "_itemID")),
        index=_sidecar_parameter_index(parameter),
        value=value,
        texture_path="",
        color_value=_parse_sidecar_color_attrs(parameter) or _parse_sidecar_color(value),
        numeric_value=parsed_float,
    )


def _shader_family_from_material_node(wrapper: ET.Element, sidecar_kind: str) -> str:
    for child in wrapper.iter():
        if _strip_texture_sidecar_xml_namespace(child.tag) != "Technique":
            continue
        technique = _first_attr(child, ("Name", "name", "Technique", "technique"))
        if technique:
            return technique
    for child in wrapper.iter():
        child_tag = _strip_texture_sidecar_xml_namespace(child.tag)
        if child_tag == "Common":
            shader_family = _first_attr(child, ("MaterialName", "materialName", "_materialName", "Name", "name"))
            if shader_family:
                return shader_family
    for child in wrapper.iter():
        child_tag = _strip_texture_sidecar_xml_namespace(child.tag)
        if child_tag != "Material":
            continue
        if child is wrapper and sidecar_kind != "pac_xml":
            shader_family = _first_attr(child, ("_materialName", "MaterialName", "materialName"))
        else:
            shader_family = _first_attr(child, ("_materialName", "MaterialName", "materialName", "Name", "name"))
        if shader_family:
            return shader_family
    return ""


def _definition_shader_family(root: ET.Element, sidecar_path: str) -> str:
    fallback = PurePosixPath(str(sidecar_path or "").replace("\\", "/")).stem
    first = ""
    for technique in root.iter():
        if _strip_texture_sidecar_xml_namespace(technique.tag) != "Technique":
            continue
        name = _first_attr(technique, ("Name", "name", "Technique", "technique"))
        if not name:
            continue
        if not first:
            first = name
        if str(_first_attr(technique, ("Abstract", "abstract")) or "").strip().lower() != "true":
            return name
    return first or fallback


def _append_definition_parameter(
    parameter: ET.Element,
    *,
    texture_parameters: List[MaterialSidecarParameter],
    color_parameters: List[MaterialSidecarParameter],
    float_parameters: List[MaterialSidecarParameter],
    flag_parameters: List[MaterialSidecarParameter],
    byte4_parameters: List[MaterialSidecarParameter],
) -> None:
    if _strip_texture_sidecar_xml_namespace(parameter.tag) != "Parameter":
        return
    type_key = str(_first_attr(parameter, ("Type", "type")) or "").strip().lower()
    record = _material_definition_parameter_record(parameter)
    if type_key == "texture":
        texture_parameters.append(record)
    elif type_key == "color":
        color_parameters.append(record)
    elif type_key == "bitflag32":
        flag_parameters.append(record)
    elif type_key == "byte4":
        byte4_parameters.append(record)
    elif record.numeric_value is not None:
        float_parameters.append(record)


def _append_material_parameter_record(
    parameter: ET.Element,
    *,
    texture_parameters: List[MaterialSidecarParameter],
    color_parameters: List[MaterialSidecarParameter],
    float_parameters: List[MaterialSidecarParameter],
    flag_parameters: List[MaterialSidecarParameter],
    byte4_parameters: List[MaterialSidecarParameter],
) -> bool:
    parameter_tag = _strip_texture_sidecar_xml_namespace(parameter.tag)
    if not parameter_tag.startswith("MaterialParameter"):
        return False
    normalized_tag = _normalized_parameter_key(parameter_tag)
    if "texture" in normalized_tag:
        texture_paths = tuple(_iter_sidecar_texture_paths(parameter))
        if texture_paths:
            for texture_path in texture_paths:
                texture_parameters.append(_material_parameter_record(parameter, texture_path=texture_path))
        else:
            texture_parameters.append(_material_parameter_record(parameter))
        return True
    if normalized_tag in {"materialparametercolor", "materialparametercolorpreset"}:
        color_parameters.append(_material_parameter_record(parameter))
        return True
    if normalized_tag == "materialparameterbyte4":
        byte4_parameters.append(_material_parameter_record(parameter))
        return True
    if normalized_tag in {
        "materialparameterbitflag32",
        "materialparameteruint",
        "materialparameterint",
        "materialparameterenum",
        "materialparameterclothcategory",
        "materialparameterlightpreset",
        "materialparameterheightblendtype",
        "materialparametersystemeffect",
    }:
        flag_parameters.append(_material_parameter_record(parameter))
        return True
    if normalized_tag in {
        "materialparameterfloat",
        "materialparameterfloat2",
        "materialparameterfloat3",
        "materialparameterhalf2",
    }:
        float_parameters.append(_material_parameter_record(parameter))
        return True
    return False


@lru_cache(maxsize=512)
def _parse_material_sidecar_profile_cached(sidecar_text_value: str, sidecar_path: str) -> MaterialSidecarProfile:
    sidecar_text = str(sidecar_text_value or "").replace("\ufeff", "").replace("\x00", "").strip()
    sidecar_kind = _texture_sidecar_kind(sidecar_path, sidecar_text)
    linked_mesh_path = _linked_mesh_path_from_sidecar(sidecar_path, sidecar_kind)
    if not sidecar_text:
        return MaterialSidecarProfile(sidecar_path=sidecar_path, sidecar_kind=sidecar_kind, linked_mesh_path=linked_mesh_path)
    sidecar_text = re.sub(r"^\s*<\?xml[^>]*\?>", "", sidecar_text, count=1, flags=re.IGNORECASE)
    try:
        root = ET.fromstring(f"<Root>{sidecar_text}</Root>")
    except ET.ParseError:
        if sidecar_kind == "pac_xml":
            return _parse_tolerant_pac_xml_material_profile(
                sidecar_text,
                sidecar_path=sidecar_path,
            )
        return MaterialSidecarProfile(sidecar_path=sidecar_path, sidecar_kind=sidecar_kind, linked_mesh_path=linked_mesh_path)

    materials: List[MaterialSidecarSlot] = []
    wrapper_tags = {"SkinnedMeshMaterialWrapper"} if sidecar_kind == "pac_xml" else {"Material"}
    if sidecar_kind not in {"pac_xml", "pami"}:
        wrapper_tags = {"SkinnedMeshMaterialWrapper", "Material"}

    wrapper_roots: Tuple[ET.Element, ...] = (root,)
    if sidecar_kind == "pac_xml":
        model_properties = tuple(
            element
            for element in root.iter()
            if _strip_texture_sidecar_xml_namespace(element.tag) == "ModelProperty"
        )
        if model_properties:
            wrapper_roots = (model_properties[0],)

    owner_slot_index = 0
    for wrapper_root in wrapper_roots:
        for wrapper in wrapper_root.iter():
            wrapper_tag = _strip_texture_sidecar_xml_namespace(wrapper.tag)
            if wrapper_tag not in wrapper_tags:
                continue
            current_owner_slot_index = owner_slot_index
            owner_slot_index += 1
            if sidecar_kind != "pac_xml" and wrapper_tag == "Material":
                part_name = _first_attr(wrapper, ("PrimitiveName", "primitiveName", "_subMeshName", "SubMeshName", "subMeshName", "Name", "name"))
            else:
                part_name = _first_attr(wrapper, ("_subMeshName", "subMeshName", "SubMeshName", "PrimitiveName", "primitiveName", "Name", "name"))
            shader_family = _shader_family_from_material_node(wrapper, sidecar_kind)
            material_name = part_name
            if not material_name:
                for child in wrapper.iter():
                    if _strip_texture_sidecar_xml_namespace(child.tag) == "Material":
                        material_name = _first_attr(child, ("PrimitiveName", "primitiveName", "SubMeshName", "subMeshName", "Name", "name"))
                        if material_name:
                            break

            texture_parameters: List[MaterialSidecarParameter] = []
            color_parameters: List[MaterialSidecarParameter] = []
            float_parameters: List[MaterialSidecarParameter] = []
            flag_parameters: List[MaterialSidecarParameter] = []
            byte4_parameters: List[MaterialSidecarParameter] = []
            for parameter in wrapper.iter():
                parameter_tag = _strip_texture_sidecar_xml_namespace(parameter.tag)
                if _append_material_parameter_record(
                    parameter,
                    texture_parameters=texture_parameters,
                    color_parameters=color_parameters,
                    float_parameters=float_parameters,
                    flag_parameters=flag_parameters,
                    byte4_parameters=byte4_parameters,
                ):
                    continue
                if parameter_tag == "Parameter":
                    _append_definition_parameter(
                        parameter,
                        texture_parameters=texture_parameters,
                        color_parameters=color_parameters,
                        float_parameters=float_parameters,
                        flag_parameters=flag_parameters,
                        byte4_parameters=byte4_parameters,
                    )
            order_key = lambda record: (record.index if record.index >= 0 else 999_999, record.parameter_name.lower(), record.texture_path.lower())
            if any((texture_parameters, color_parameters, float_parameters, flag_parameters, byte4_parameters)):
                materials.append(
                    MaterialSidecarSlot(
                        part_name=part_name or material_name or "Material",
                        material_name=material_name or part_name,
                        shader_family=shader_family,
                        wrapper_item_id=_first_attr(wrapper, ("ItemID", "itemID", "_itemID")),
                        owner_slot_index=current_owner_slot_index,
                        texture_parameters=tuple(sorted(texture_parameters, key=order_key)),
                        color_parameters=tuple(sorted(color_parameters, key=order_key)),
                        float_parameters=tuple(sorted(float_parameters, key=order_key)),
                        flag_parameters=tuple(sorted(flag_parameters, key=order_key)),
                        byte4_parameters=tuple(sorted(byte4_parameters, key=order_key)),
                    )
                )
    if not materials and sidecar_kind in {"material", "technique", "shader"}:
        texture_parameters = []
        color_parameters = []
        float_parameters = []
        flag_parameters = []
        byte4_parameters = []
        for parameter in root.iter():
            _append_definition_parameter(
                parameter,
                texture_parameters=texture_parameters,
                color_parameters=color_parameters,
                float_parameters=float_parameters,
                flag_parameters=flag_parameters,
                byte4_parameters=byte4_parameters,
            )
        if any((texture_parameters, color_parameters, float_parameters, flag_parameters, byte4_parameters)):
            order_key = lambda record: (record.index if record.index >= 0 else 999_999, record.parameter_name.lower(), record.texture_path.lower())
            material_name = PurePosixPath(str(sidecar_path or "").replace("\\", "/")).stem or "MaterialDefinition"
            materials.append(
                MaterialSidecarSlot(
                    part_name=material_name,
                    material_name=material_name,
                    shader_family=_definition_shader_family(root, sidecar_path),
                    texture_parameters=tuple(sorted(texture_parameters, key=order_key)),
                    color_parameters=tuple(sorted(color_parameters, key=order_key)),
                    float_parameters=tuple(sorted(float_parameters, key=order_key)),
                    flag_parameters=tuple(sorted(flag_parameters, key=order_key)),
                    byte4_parameters=tuple(sorted(byte4_parameters, key=order_key)),
                )
            )
    return MaterialSidecarProfile(
        sidecar_path=sidecar_path,
        sidecar_kind=sidecar_kind,
        linked_mesh_path=linked_mesh_path,
        materials=tuple(materials),
    )


def parse_material_sidecar_profile(sidecar_text: str, *, sidecar_path: str = "") -> MaterialSidecarProfile:
    if isinstance(sidecar_text, Path):
        try:
            text_value = sidecar_text.read_text(errors="ignore")
        except OSError:
            text_value = ""
        if not sidecar_path:
            sidecar_path = str(sidecar_text)
    else:
        text_value = str(sidecar_text or "")
    return _parse_material_sidecar_profile_cached(text_value, str(sidecar_path or ""))


@lru_cache(maxsize=512)
def _parse_texture_sidecar_bindings_cached(
    normalized_sidecar_text: str,
    sidecar_path: str,
) -> Tuple[TextureSidecarBinding, ...]:
    sidecar_text = str(normalized_sidecar_text or "").replace("\ufeff", "").replace("\x00", "").strip()
    if not sidecar_text:
        return ()
    sidecar_text = re.sub(r"^\s*<\?xml[^>]*\?>", "", sidecar_text, count=1, flags=re.IGNORECASE)
    sidecar_kind = _texture_sidecar_kind(sidecar_path, sidecar_text)
    wrapped_text = f"<Root>{sidecar_text}</Root>"
    strict_xml_ok = True
    try:
        root = ET.fromstring(wrapped_text)
    except ET.ParseError:
        strict_xml_ok = False
        root = ET.Element("Root")

    def _parameter_name_for(parameter: ET.Element) -> str:
        return _first_attr(
            parameter,
            (
                "_name",
                "StringItemID",
                "ParameterName",
                "parameterName",
                "_parameterName",
                "Name",
                "name",
                "ID",
                "id",
            ),
        )

    def _iter_texture_paths(parameter: ET.Element) -> Iterable[str]:
        direct_value = _first_attr(
            parameter,
            ("Value", "_value", "value", "_path", "path", "Path", "File", "file", "Texture", "texture"),
        )
        if _looks_like_texture_sidecar_reference(direct_value):
            yield direct_value.replace("\\", "/")
        for resource in parameter.iter():
            if resource is parameter:
                continue
            resource_tag = _strip_texture_sidecar_xml_namespace(resource.tag)
            normalized_resource_tag = re.sub(r"[^a-z0-9]+", "", resource_tag.lower())
            tag_can_hold_texture = (
                resource_tag == "ResourceReferencePath_ITexture"
                or resource_tag == "TextureRef"
                or normalized_resource_tag == "textureref"
                or ("resourcereferencepath" in normalized_resource_tag and "texture" in normalized_resource_tag)
                or ("texture" in normalized_resource_tag and any(token in normalized_resource_tag for token in ("resource", "reference", "path", "file")))
            )
            if not tag_can_hold_texture:
                continue
            texture_path = _first_attr(
                resource,
                ("_path", "path", "Path", "_value", "Value", "value", "File", "file", "Texture", "texture"),
            )
            if _looks_like_texture_sidecar_reference(texture_path):
                yield texture_path.replace("\\", "/")

    def _binding_layer_channel(parameter_name: str) -> str:
        key = _normalized_parameter_key(parameter_name)
        if not key:
            return ""
        for channel in ("r", "g", "b", "a"):
            if key.endswith(channel) and any(
                token in key
                for token in ("grime", "detail", "layer", "mask", "dyeing", "damage", "colorblending")
            ):
                return channel
        return ""

    def _binding_layer_role(parameter_name: str, texture_path: str) -> str:
        key = _normalized_parameter_key(parameter_name)
        stem = PurePosixPath(str(texture_path or "").replace("\\", "/")).stem.lower()
        if "flowtexture" in key or stem.endswith("_flow") or "ssdmhairdirectiontexture" in key or "hairdirection" in key:
            return "vector"
        if any(token in key for token in ("iris", "pupil", "eyecover", "eye")):
            return "eye"
        if "damage" in key:
            return "damage"
        if "grime" in key:
            return "grime"
        if "detaildiffuse" in key or "detailnormal" in key or "detailheight" in key or "detailmaterial" in key:
            return "detail"
        if "detailmask" in key or stem.endswith("_mg"):
            return "detail_mask"
        if "colorblendingmask" in key or stem.endswith("_ma"):
            return "mask"
        if "specular" in key or stem.endswith("_sp"):
            return "material_response"
        if "normal" in key or stem.endswith("_n"):
            return "normal"
        if "height" in key or "displacement" in key or stem.endswith("_disp") or stem.endswith("_h"):
            return "height"
        if any(token in key for token in ("emissive", "glow", "illum")) or stem.endswith(("_emi", "_emc")):
            return "emissive"
        if any(token in key for token in ("basecolor", "overlaycolor", "diffuse", "albedo", "colortexture")):
            return "base"
        if "material" in key or stem.endswith("_m"):
            return "material_response"
        return ""

    def _shader_family_supports_color_blending_mask(shader_family: str) -> bool:
        compact = re.sub(r"[^a-z0-9]+", "", str(shader_family or "").strip().lower())
        return bool(
            "standard" in compact
            or "staticmultitextured" in compact
            or "emissive" in compact
        )

    def _texture_binding_metadata(
        parameter_name: str,
        texture_path: str,
        shader_family: str,
        *,
        sidecar_kind_value: str,
    ) -> Dict[str, object]:
        key = _normalized_parameter_key(parameter_name)
        stem = PurePosixPath(str(texture_path or "").replace("\\", "/")).stem.lower()
        role = _binding_layer_role(parameter_name, texture_path)
        channel = _binding_layer_channel(parameter_name)
        if role in {"base", "emissive", "eye"}:
            srgb_mode = "srgb"
        elif role in {"normal", "height", "mask", "detail_mask", "material_response", "material", "vector"}:
            srgb_mode = "linear"
        else:
            srgb_mode = "auto"
        exact_mask = bool(
            key == "colorblendingmasktexture"
            and stem.endswith("_ma")
            and _shader_family_supports_color_blending_mask(shader_family)
        )
        if exact_mask or role in {"base", "normal", "height", "emissive"}:
            material_output_quality = "exact"
        elif role in {"grime", "detail", "damage", "detail_mask", "material_response", "vector", "eye"}:
            material_output_quality = "layer"
        elif role == "mask":
            material_output_quality = "inferred"
        else:
            material_output_quality = "approximate"
        blend_flags: list[str] = []
        if role:
            blend_flags.append(f"role:{role}")
        if channel:
            blend_flags.append(f"channel:{channel}")
        if exact_mask:
            blend_flags.append("crimson_ma_arm")
        from cdmw.rendering.crimson_shader_registry import decode_crimson_texture_binding

        decode = decode_crimson_texture_binding(
            shader_family=shader_family,
            parameter_name=parameter_name,
            source_path=texture_path,
            slot_name=role or "material",
            layer_channel=channel,
            blend_flags=blend_flags,
            sidecar_kind=sidecar_kind_value,
            parameter_declared_by=sidecar_kind_value or "sidecar",
        )
        return {
            "srgb_mode": srgb_mode,
            "parameter_declared_by": sidecar_kind_value or "sidecar",
            "material_output_quality": material_output_quality,
            "layer_role": role,
            "layer_channel": channel,
            "blend_flags": tuple(blend_flags),
            "binding_authority": str(decode.get("authority", "") or ""),
            "binding_disposition": str(decode.get("disposition", "") or ""),
            "source_kind": str(decode.get("source_kind", "") or ""),
        }

    def _append_binding(
        target: List[TextureSidecarBinding],
        *,
        texture_path: str,
        parameter_name: str = "",
        part_name: str = "",
        material_name: str = "",
        shader_family: str = "",
        linked_mesh_path: str = "",
        represent_color: Tuple[float, float, float] = (),
        tint_color: Tuple[float, float, float] = (),
        brightness: float = 1.0,
        uv_scale: float = 1.0,
        tile_type: str = "",
        owner_slot_index: int = -1,
        owner_wrapper_item_id: str = "",
    ) -> None:
        normalized_texture = normalize_texture_reference_for_sidecar_lookup(texture_path)
        if not normalized_texture:
            return
        metadata = _texture_binding_metadata(
            parameter_name,
            texture_path,
            shader_family,
            sidecar_kind_value=sidecar_kind,
        )
        target.append(
            TextureSidecarBinding(
                texture_path=texture_path.replace("\\", "/"),
                parameter_name=parameter_name,
                submesh_name=part_name or material_name,
                sidecar_path=sidecar_path,
                sidecar_kind=sidecar_kind,
                linked_mesh_path=linked_mesh_path or _linked_mesh_path_from_sidecar(sidecar_path, sidecar_kind),
                part_name=part_name,
                material_name=material_name,
                shader_family=shader_family,
                represent_color=represent_color,
                tint_color=tint_color,
                brightness=max(0.1, min(3.0, float(brightness or 1.0))),
                uv_scale=max(0.05, min(64.0, float(uv_scale or 1.0))),
                tile_type=tile_type,
                srgb_mode=str(metadata["srgb_mode"]),
                parameter_declared_by=str(metadata["parameter_declared_by"]),
                material_output_quality=str(metadata["material_output_quality"]),
                layer_role=str(metadata["layer_role"]),
                layer_channel=str(metadata["layer_channel"]),
                blend_flags=tuple(metadata["blend_flags"]),
                owner_slot_index=int(owner_slot_index),
                owner_wrapper_item_id=str(owner_wrapper_item_id or ""),
                binding_authority=str(metadata["binding_authority"]),
                binding_disposition=str(metadata["binding_disposition"]),
                source_kind=str(metadata["source_kind"]),
            )
        )

    def _preview_params_for_material(material: ET.Element) -> Tuple[Tuple[float, float, float], Tuple[float, float, float], float, float, str]:
        represent_color: Tuple[float, float, float] = ()
        tint_color: Tuple[float, float, float] = ()
        approximate_tint_colors: List[Tuple[Tuple[float, float, float], float]] = []
        brightness = 1.0
        uv_scale = 1.0
        tile_type = ""

        def _append_approximate_tint(child: ET.Element, parameter_name: str) -> None:
            normalized_name = re.sub(r"[^a-z0-9]+", "", str(parameter_name or "").strip().lower())
            weight = 0.0
            if normalized_name in {"tintcolorr", "tintcolorg", "tintcolorb"}:
                weight = 4.0
            elif normalized_name in {"dyeingcolormaskr", "dyeingcolormaskg", "dyeingcolormaskb"}:
                weight = 2.5
            elif normalized_name in {
                "dyeingdetaillayercolormaskr",
                "dyeingdetaillayercolormaskg",
                "dyeingdetaillayercolormaskb",
            }:
                weight = 1.5
            elif "tintcolor" in normalized_name or ("dyeing" in normalized_name and "color" in normalized_name):
                weight = 1.0
            if weight <= 0.0:
                return
            parsed_color = _parse_sidecar_color_attrs(child)
            if parsed_color:
                approximate_tint_colors.append((parsed_color, weight))

        for child in material.iter():
            tag_name = _strip_texture_sidecar_xml_namespace(child.tag)
            if tag_name == "Common":
                tile_type = _first_attr(child, ("TileType", "tileType", "_tileType"))
            if tag_name == "RepresentColor":
                represent_color = _parse_sidecar_color_attrs(child)
                continue
            if tag_name not in {"MaterialParameterFloat", "MaterialParameterColor"}:
                continue
            parameter_name = _parameter_name_for(child).strip().lower()
            if parameter_name == "_brightness":
                brightness = _parse_sidecar_float(_first_attr(child, ("Value", "_value", "value")), brightness)
            elif parameter_name == "_uvscale":
                uv_scale = _parse_sidecar_float(_first_attr(child, ("Value", "_value", "value")), uv_scale)
            elif parameter_name == "_tintcolor":
                parsed_color = _parse_sidecar_color_attrs(child)
                if parsed_color:
                    tint_color = parsed_color
            elif parameter_name == "_baseheighttintcolor" and not tint_color:
                parsed_color = _parse_sidecar_color_attrs(child)
                if parsed_color:
                    tint_color = parsed_color
            elif tag_name == "MaterialParameterColor":
                _append_approximate_tint(child, parameter_name)
        if not tint_color and approximate_tint_colors:
            total_weight = sum(weight for _color, weight in approximate_tint_colors)
            if total_weight > 0.0:
                tint_color = (
                    sum(color[0] * weight for color, weight in approximate_tint_colors) / total_weight,
                    sum(color[1] * weight for color, weight in approximate_tint_colors) / total_weight,
                    sum(color[2] * weight for color, weight in approximate_tint_colors) / total_weight,
                )
        return represent_color, tint_color, brightness, uv_scale, tile_type

    if not strict_xml_ok:
        if sidecar_kind != "pac_xml":
            return ()
        profile = parse_material_sidecar_profile(sidecar_text, sidecar_path=sidecar_path)
        pac_bindings: List[TextureSidecarBinding] = []
        for slot in profile.materials:
            tint_color: Tuple[float, float, float] = ()
            approximate_tints: List[Tuple[Tuple[float, float, float], float]] = []
            for parameter in slot.color_parameters:
                key = _normalized_parameter_key(parameter.parameter_name)
                if key in {"tintcolor", "baseheighttintcolor"} and parameter.color_value:
                    tint_color = parameter.color_value
                    break
                weight = 4.0 if key in {"tintcolorr", "tintcolorg", "tintcolorb"} else 0.0
                if key in {"dyeingcolormaskr", "dyeingcolormaskg", "dyeingcolormaskb"}:
                    weight = 2.5
                elif key in {
                    "dyeingdetaillayercolormaskr",
                    "dyeingdetaillayercolormaskg",
                    "dyeingdetaillayercolormaskb",
                }:
                    weight = 1.5
                elif weight <= 0.0 and ("tintcolor" in key or ("dyeing" in key and "color" in key)):
                    weight = 1.0
                if weight > 0.0 and parameter.color_value:
                    approximate_tints.append((parameter.color_value, weight))
            if not tint_color and approximate_tints:
                total_weight = sum(weight for _color, weight in approximate_tints)
                tint_color = tuple(
                    sum(color[channel] * weight for color, weight in approximate_tints) / total_weight
                    for channel in range(3)
                )  # type: ignore[assignment]
            brightness = _parse_sidecar_float(slot.parameter_value("_brightness"), 1.0)
            uv_scale = _parse_sidecar_float(slot.parameter_value("_uvScale"), 1.0)
            for parameter in slot.texture_parameters:
                if not parameter.texture_path:
                    continue
                _append_binding(
                    pac_bindings,
                    texture_path=parameter.texture_path,
                    parameter_name=parameter.parameter_name,
                    part_name=slot.part_name,
                    material_name=slot.material_name,
                    shader_family=slot.shader_family,
                    linked_mesh_path=profile.linked_mesh_path,
                    tint_color=tint_color,
                    brightness=brightness,
                    uv_scale=uv_scale,
                    owner_slot_index=slot.owner_slot_index,
                    owner_wrapper_item_id=slot.wrapper_item_id,
                )
        return tuple(pac_bindings)

    if sidecar_kind == "pami":
        linked_mesh_path = ""
        for static_mesh in root.iter():
            if _strip_texture_sidecar_xml_namespace(static_mesh.tag) == "StaticMesh":
                linked_mesh_path = _first_attr(static_mesh, ("Path", "path", "_path"))
                break
        pami_bindings: List[TextureSidecarBinding] = []
        for material in root.iter():
            if _strip_texture_sidecar_xml_namespace(material.tag) != "Material":
                continue
            part_name = _first_attr(material, ("PrimitiveName", "primitiveName", "Name", "name"))
            shader_family = _shader_family_from_material_node(material, sidecar_kind)
            represent_color, tint_color, brightness, uv_scale, tile_type = _preview_params_for_material(material)
            for child in material:
                if _strip_texture_sidecar_xml_namespace(child.tag) == "Common":
                    tile_type = tile_type or _first_attr(child, ("TileType", "tileType", "_tileType"))
                    break
            for parameter in material.iter():
                if _strip_texture_sidecar_xml_namespace(parameter.tag) != "MaterialParameterTexture":
                    continue
                parameter_name = _parameter_name_for(parameter)
                for texture_path in _iter_texture_paths(parameter):
                    _append_binding(
                        pami_bindings,
                        texture_path=texture_path,
                        parameter_name=parameter_name,
                        part_name=part_name,
                        material_name=part_name,
                        shader_family=shader_family,
                        linked_mesh_path=linked_mesh_path,
                        represent_color=represent_color,
                        tint_color=tint_color,
                        brightness=brightness,
                        uv_scale=uv_scale,
                        tile_type=tile_type,
                    )
        if pami_bindings:
            return tuple(pami_bindings)

    if sidecar_kind == "pac_xml":
        pac_bindings: List[TextureSidecarBinding] = []
        model_properties = tuple(
            element
            for element in root.iter()
            if _strip_texture_sidecar_xml_namespace(element.tag) == "ModelProperty"
        )
        wrapper_roots = (model_properties[0],) if model_properties else (root,)
        owner_slot_index = 0
        for wrapper_root in wrapper_roots:
            for wrapper in wrapper_root.iter():
                if _strip_texture_sidecar_xml_namespace(wrapper.tag) != "SkinnedMeshMaterialWrapper":
                    continue
                current_owner_slot_index = owner_slot_index
                owner_slot_index += 1
                owner_wrapper_item_id = _first_attr(wrapper, ("ItemID", "itemID", "_itemID"))
                part_name = _first_attr(wrapper, ("_subMeshName", "subMeshName", "SubMeshName", "Name", "name"))
                shader_family = _shader_family_from_material_node(wrapper, sidecar_kind)
                represent_color, tint_color, brightness, uv_scale, tile_type = _preview_params_for_material(wrapper)
                for child in wrapper.iter():
                    if _strip_texture_sidecar_xml_namespace(child.tag) == "Material":
                        tile_type = tile_type or _first_attr(child, ("TileType", "tileType", "_tileType"))
                        break
                wrapper_binding_count = len(pac_bindings)
                for parameter in wrapper.iter():
                    if _strip_texture_sidecar_xml_namespace(parameter.tag) != "MaterialParameterTexture":
                        continue
                    parameter_name = _parameter_name_for(parameter)
                    for texture_path in _iter_texture_paths(parameter):
                        _append_binding(
                            pac_bindings,
                            texture_path=texture_path,
                            parameter_name=parameter_name,
                            part_name=part_name,
                            material_name=part_name,
                            shader_family=shader_family,
                            represent_color=represent_color,
                            tint_color=tint_color,
                            brightness=brightness,
                            uv_scale=uv_scale,
                            tile_type=tile_type,
                            owner_slot_index=current_owner_slot_index,
                            owner_wrapper_item_id=owner_wrapper_item_id,
                        )
                if len(pac_bindings) == wrapper_binding_count:
                    for resource in wrapper.iter():
                        if resource is wrapper:
                            continue
                        resource_tag = _strip_texture_sidecar_xml_namespace(resource.tag)
                        normalized_resource_tag = re.sub(r"[^a-z0-9]+", "", resource_tag.lower())
                        if not (
                            resource_tag == "ResourceReferencePath_ITexture"
                            or ("resourcereferencepath" in normalized_resource_tag and "texture" in normalized_resource_tag)
                        ):
                            continue
                        parameter_name = _parameter_name_for(resource)
                        for texture_path in _iter_texture_paths(resource):
                            _append_binding(
                                pac_bindings,
                                texture_path=texture_path,
                                parameter_name=parameter_name,
                                part_name=part_name,
                                material_name=part_name,
                                shader_family=shader_family,
                                represent_color=represent_color,
                                tint_color=tint_color,
                                brightness=brightness,
                                uv_scale=uv_scale,
                                tile_type=tile_type,
                                owner_slot_index=current_owner_slot_index,
                                owner_wrapper_item_id=owner_wrapper_item_id,
                            )
        if pac_bindings:
            return tuple(pac_bindings)

    bindings: List[TextureSidecarBinding] = []
    seen: set[Tuple[str, str, str]] = set()

    def _submesh_name_for(wrapper: ET.Element) -> str:
        return str(
            wrapper.attrib.get("_subMeshName")
            or wrapper.attrib.get("subMeshName")
            or wrapper.attrib.get("SubMeshName")
            or wrapper.attrib.get("_submesh")
            or wrapper.attrib.get("submesh")
            or wrapper.attrib.get("Submesh")
            or wrapper.attrib.get("MaterialName")
            or wrapper.attrib.get("materialName")
            or wrapper.attrib.get("Name")
            or wrapper.attrib.get("name")
            or ""
        ).strip()

    def _is_texture_parameter_element(parameter: ET.Element) -> bool:
        tag_name = _strip_texture_sidecar_xml_namespace(parameter.tag)
        normalized_tag = re.sub(r"[^a-z0-9]+", "", tag_name.lower())
        if tag_name == "ResourceReferencePath_ITexture":
            return True
        if "resourcereferencepath" in normalized_tag and "texture" in normalized_tag:
            return True
        if tag_name == "MaterialParameterTexture":
            return True
        if "textureparameter" in normalized_tag:
            return True
        if "materialparameter" in normalized_tag and "texture" in normalized_tag:
            return True
        if "parameter" in normalized_tag:
            return any(True for _ in _iter_texture_paths(parameter))
        return False

    def _append_parameter_bindings(parameter: ET.Element, *, submesh_name: str = "") -> None:
        if not _is_texture_parameter_element(parameter):
            return
        parameter_name = _parameter_name_for(parameter)
        for texture_path in _iter_texture_paths(parameter):
            normalized_texture = normalize_texture_reference_for_sidecar_lookup(texture_path)
            if not normalized_texture:
                continue
            key = (
                normalized_texture,
                str(submesh_name or "").strip().lower(),
                str(parameter_name or "").strip().lower(),
            )
            if key in seen:
                continue
            seen.add(key)
            metadata = _texture_binding_metadata(
                parameter_name,
                texture_path,
                "",
                sidecar_kind_value=sidecar_kind,
            )
            bindings.append(
                TextureSidecarBinding(
                    texture_path=texture_path,
                    parameter_name=parameter_name,
                    submesh_name=submesh_name,
                    sidecar_path=sidecar_path,
                    sidecar_kind=sidecar_kind,
                    linked_mesh_path=_linked_mesh_path_from_sidecar(sidecar_path, sidecar_kind),
                    part_name=submesh_name,
                    material_name=submesh_name,
                    srgb_mode=str(metadata["srgb_mode"]),
                    parameter_declared_by=str(metadata["parameter_declared_by"]),
                    material_output_quality=str(metadata["material_output_quality"]),
                    layer_role=str(metadata["layer_role"]),
                    layer_channel=str(metadata["layer_channel"]),
                    blend_flags=tuple(metadata["blend_flags"]),
                    binding_authority=str(metadata["binding_authority"]),
                    binding_disposition=str(metadata["binding_disposition"]),
                    source_kind=str(metadata["source_kind"]),
                )
            )

    wrapper_count = 0
    for wrapper in root.iter():
        wrapper_tag = _strip_texture_sidecar_xml_namespace(wrapper.tag)
        normalized_wrapper_tag = re.sub(r"[^a-z0-9]+", "", wrapper_tag.lower())
        submesh_name = _submesh_name_for(wrapper)
        if not (
            wrapper_tag == "SkinnedMeshMaterialWrapper"
            or "materialwrapper" in normalized_wrapper_tag
            or ("submesh" in normalized_wrapper_tag and submesh_name)
        ):
            continue
        wrapper_count += 1
        for parameter in wrapper.iter():
            _append_parameter_bindings(parameter, submesh_name=submesh_name)

    if bindings:
        return tuple(bindings)

    for parameter in root.iter():
        _append_parameter_bindings(parameter)
    return tuple(bindings)


def parse_texture_sidecar_bindings(
    sidecar_text: str,
    *,
    sidecar_path: str = "",
) -> Tuple[TextureSidecarBinding, ...]:
    if isinstance(sidecar_text, Path):
        try:
            text_value = sidecar_text.read_text(errors="ignore")
        except OSError:
            text_value = ""
        if not sidecar_path:
            sidecar_path = str(sidecar_text)
    else:
        text_value = str(sidecar_text or "")
    return _parse_texture_sidecar_bindings_cached(text_value, str(sidecar_path or ""))


def _semantic_priority_for_exact_sidecar_hint(texture_type: str) -> int:
    normalized = str(texture_type or "").strip().lower()
    return {
        "color": 6,
        "emissive": 6,
        "normal": 5,
        "height": 5,
        "vector": 5,
        "roughness": 4,
        "mask": 3,
    }.get(normalized, 0)


def _semantic_hint_from_sidecar_parameter(
    parameter_name: str,
) -> Optional[Tuple[str, str, int, Tuple[str, ...], Tuple[str, ...]]]:
    normalized = re.sub(r"[^a-z0-9]+", "", str(parameter_name or "").strip().lower())
    if not normalized:
        return None
    label = _humanize_texture_parameter_name(parameter_name) or str(parameter_name or "").strip()
    evidence = (f"sidecar exact binding: {label}",)

    if "grimediffuse" in normalized:
        return "color", "diffuse", 99, evidence, ()
    if "grimenormal" in normalized:
        return "normal", "normal", 99, evidence, ()
    if "grimematerial" in normalized:
        return "mask", "material_mask", 99, evidence, ()
    if "colorblendingmask" in normalized:
        return "mask", "color_blending_mask", 99, evidence, ("blend",)
    if normalized == "rgbtexture":
        return "mask", "layer_blend_mask", 99, evidence, ("layer_r", "layer_g", "layer_b", "layer_a")
    if "detailmask" in normalized:
        return "mask", "detail_mask", 99, evidence, ("detail",)
    if any(token in normalized for token in ("detaildiffuse", "detailalbedo", "detailcolor")):
        return "color", "detail_diffuse", 98, evidence, ()
    if "detailnormal" in normalized:
        return "normal", "detail_normal", 98, evidence, ()
    if "detailmaterial" in normalized:
        return "mask", "detail_material_mask", 98, evidence, ("detail",)
    if "emissive" in normalized or "glow" in normalized:
        return "emissive", "emissive", 99, evidence, ()
    if any(token in normalized for token in ("basecolor", "basecolour", "overlaycolor", "diffuse", "albedo", "colortexture", "basetexture", "tintcolor")):
        semantic_subtype = "albedo" if any(token in normalized for token in ("basecolor", "basecolour", "albedo", "overlaycolor", "colortexture", "basetexture")) else "diffuse"
        return "color", semantic_subtype, 99, evidence, ()
    if "normal" in normalized:
        semantic_subtype = "world_normal" if "world" in normalized else "normal"
        return "normal", semantic_subtype, 99, evidence, ()
    if any(token in normalized for token in ("height", "displacement", "parallax", "pom", "ssdm", "bump")):
        if any(token in normalized for token in ("displacement", "ssdm")):
            semantic_subtype = "displacement"
        elif "bump" in normalized:
            semantic_subtype = "bump"
        elif any(token in normalized for token in ("parallax", "pom")):
            semantic_subtype = "parallax_height"
        else:
            semantic_subtype = "height"
        return "height", semantic_subtype, 98, evidence, ()
    if any(token in normalized for token in ("flow", "direction", "vector", "velocity", "position", "pivot")):
        if any(token in normalized for token in ("flow", "velocity")):
            semantic_subtype = "flow_vector"
        elif "direction" in normalized:
            semantic_subtype = "direction_vector"
        elif "pivot" in normalized:
            semantic_subtype = "pivot_position"
        elif "position" in normalized:
            semantic_subtype = "position_vector"
        else:
            semantic_subtype = "vector"
        return "vector", semantic_subtype, 96, evidence, ()
    if any(token in normalized for token in ("roughness", "rough", "gloss", "gls", "smooth", "smoothness")):
        semantic_subtype = "gloss_or_smoothness" if any(token in normalized for token in ("gloss", "smoothness")) else "roughness"
        return "roughness", semantic_subtype, 97, evidence, ()
    if "specular" in normalized:
        return "mask", "specular", 97, evidence, ("specular",)
    if "subsurface" in normalized:
        return "mask", "subsurface", 97, evidence, ("subsurface",)
    if "metallic" in normalized or "metalness" in normalized:
        return "mask", "metallic", 97, evidence, ("metallic",)
    if "occlusion" in normalized or "ambientocclusion" in normalized or normalized.endswith("ao"):
        return "mask", "ao", 97, evidence, ("ao",)
    if "material" in normalized:
        return "mask", "packed_mask", 98, evidence, ()
    if "opacity" in normalized or "alpha" in normalized:
        return "mask", "opacity_mask", 98, evidence, ("alpha",)
    if "mask" in normalized:
        return "mask", "mask", 96, evidence, ()
    return None


@lru_cache(maxsize=512)
def _exact_sidecar_semantic_binding_rows(
    sidecar_text: str,
) -> Tuple[Tuple[str, str, Tuple[str, str, int, Tuple[str, ...], Tuple[str, ...]]], ...]:
    """Pre-normalized (path, basename, hint) rows for one sidecar text.

    A preview resolves semantics for every texture against the same few
    sidecars, so the per-binding normalization work is done once per text
    instead of once per texture-times-binding pair.
    """

    rows: List[Tuple[str, str, Tuple[str, str, int, Tuple[str, ...], Tuple[str, ...]]]] = []
    for binding in parse_texture_sidecar_bindings(sidecar_text):
        normalized_binding = normalize_texture_reference_for_sidecar_lookup(binding.texture_path)
        if not normalized_binding:
            continue
        semantic_hint = _semantic_hint_from_sidecar_parameter(binding.parameter_name)
        if semantic_hint is None:
            continue
        rows.append((normalized_binding, PurePosixPath(normalized_binding).name, semantic_hint))
    return tuple(rows)


def _select_exact_sidecar_semantic_hint(
    path_value: str | Path,
    sidecar_texts: Sequence[str],
) -> Optional[Tuple[str, str, int, Tuple[str, ...], Tuple[str, ...]]]:
    normalized_target = normalize_texture_reference_for_sidecar_lookup(path_value)
    if not normalized_target:
        return None
    target_basename = PurePosixPath(normalized_target).name
    if not target_basename:
        return None

    best_hint: Optional[Tuple[str, str, int, Tuple[str, ...], Tuple[str, ...]]] = None
    best_score: Tuple[int, int, int, int] = (-1, -1, -1, -1)
    for sidecar_text in sidecar_texts:
        for normalized_binding, binding_basename, semantic_hint in _exact_sidecar_semantic_binding_rows(
            str(sidecar_text or "")
        ):
            if normalized_binding == normalized_target:
                path_score = 2
            elif binding_basename == target_basename:
                path_score = 1
            else:
                continue
            texture_type, semantic_subtype, confidence, evidence, packed_channels = semantic_hint
            candidate_score = (
                path_score,
                _semantic_priority_for_exact_sidecar_hint(texture_type),
                confidence,
                len(normalized_binding),
            )
            if candidate_score > best_score:
                best_score = candidate_score
                best_hint = (texture_type, semantic_subtype, confidence, evidence, packed_channels)
    return best_hint


def get_texture_preset_definition(preset: str) -> TexturePresetDefinition:
    normalized = str(preset or "").strip().lower()
    upscale_types = _PRESET_UPSCALE_TYPES.get(normalized, _PRESET_UPSCALE_TYPES[UPSCALE_TEXTURE_PRESET_BALANCED])
    if normalized == UPSCALE_TEXTURE_PRESET_COLOR_UI:
        label = "Color + UI only (safer)"
    elif normalized == UPSCALE_TEXTURE_PRESET_COLOR_UI_EMISSIVE:
        label = "Color + UI + emissive"
    elif normalized == UPSCALE_TEXTURE_PRESET_ALL:
        label = "All textures (advanced)"
    else:
        label = "Balanced mixed textures (recommended)"
        normalized = UPSCALE_TEXTURE_PRESET_BALANCED
    copy_types = tuple(texture_type for texture_type in _ALL_TEXTURE_TYPES if texture_type not in upscale_types)
    warning = ""
    if normalized == UPSCALE_TEXTURE_PRESET_ALL:
        warning = (
            "This preset broadens technical-map eligibility, but unsafe technical upscaling still depends on planner/backend rules unless the expert override is enabled. "
            "Expect more failures, darker output, or broken shading unless you verify the results carefully."
        )
    return TexturePresetDefinition(
        preset=normalized,
        label=label,
        description=_PRESET_DESCRIPTIONS.get(normalized, _PRESET_DESCRIPTIONS[UPSCALE_TEXTURE_PRESET_BALANCED]),
        upscale_types=upscale_types,
        copy_types=copy_types,
        warning=warning,
    )


def describe_texture_preset(preset: str) -> str:
    return get_texture_preset_definition(preset).description


def classify_texture_type(path_value: str | Path) -> str:
    normalized = _texture_path_text(path_value)
    registered = get_registered_texture_classification(normalized)
    if registered is not None:
        return str(registered.texture_type or "unknown").strip().lower() or "unknown"
    lowered = normalized.lower()
    suffix = PurePosixPath(normalized).suffix.lower()
    if suffix in _SIDECARE_EXTENSIONS:
        return "sidecar"
    stem = PurePosixPath(normalized).stem.lower()
    exact_override = _EXACT_STEM_TEXTURE_TYPE_OVERRIDES.get(stem)
    if exact_override is not None:
        return exact_override
    if re.search(r"(?:^|[_-])ct$", stem, re.IGNORECASE):
        return "color"
    if stem.endswith("_f"):
        return "vector"  # the game's fur and hair flow maps
    for texture_type, pattern in _PATH_TEXTURE_TYPE_PATTERNS:
        if pattern.search(lowered):
            return texture_type
    for texture_type, pattern in _STEM_TEXTURE_TYPE_PATTERNS:
        if pattern.search(stem):
            return texture_type
    if stem.endswith("normal"):
        return "normal"
    if stem.endswith("specular") or stem.endswith("mask"):
        return "mask"
    if _COLOR_INFIX_PATTERN.search(stem):
        return "color"
    return "unknown"


def _contains_any(text: str, needles: Sequence[str]) -> bool:
    return any(needle in text for needle in needles)


def _sorted_tuple(values: Iterable[str]) -> Tuple[str, ...]:
    unique = {value.strip().lower() for value in values if value and value.strip()}
    return tuple(sorted(unique))


def _path_stem(path_value: str | Path) -> str:
    normalized = _texture_path_text(path_value)
    return PurePosixPath(normalized).stem.lower()


def _stem_has_token(stem_value: str, *tokens: str) -> bool:
    for token in tokens:
        if re.search(rf"(?:^|[_-]){re.escape(token)}(?:$|[_-])", stem_value, re.IGNORECASE):
            return True
    return False


def _infer_family_semantics(
    path_value: str | Path,
    *,
    family_members: Sequence[str],
) -> Optional[Tuple[str, str, int, str]]:
    normalized_path = _texture_path_text(path_value)
    current_normalized = normalized_path.lower()
    current_stem = _path_stem(normalized_path)
    sibling_stems = {
        _path_stem(member)
        for member in family_members
        if str(member).replace("\\", "/").lower() != current_normalized
    }
    sibling_types = {
        classify_texture_type(member)
        for member in family_members
        if str(member).replace("\\", "/").lower() != current_normalized
    }
    sibling_types.discard("unknown")

    if re.search(r"(?:^|[_-])(sp|spec|specular)$", current_stem):
        return "mask", "specular", 84, "family-aware specular suffix"

    if re.search(r"(?:^|[_-])m$", current_stem) and sibling_types.intersection({"normal", "height", "roughness", "mask", "color", "emissive"}):
        semantic_subtype = "packed_mask" if sibling_types.intersection({"roughness", "mask"}) else "mask"
        return "mask", semantic_subtype, 72, "family-aware _m suffix beside related texture maps"

    if re.search(r"(?:^|[_-])ct$", current_stem) and sibling_types.intersection({"normal", "height", "roughness", "mask", "emissive"}):
        return "color", "albedo_variant", 70, "family-aware _ct variant beside related texture maps"

    relaxed_stem = re.sub(r"(?<=\d)[a-z]$", "", current_stem)
    if relaxed_stem != current_stem and (relaxed_stem in sibling_stems or sibling_types):
        return "color", "albedo_variant", 68, "family-aware trailing variant suffix"
    if relaxed_stem != current_stem:
        sibling_relaxed_stems = {
            re.sub(r"(?<=\d)[a-z]$", "", stem)
            for stem in sibling_stems
        }
        if relaxed_stem in sibling_relaxed_stems:
            return "color", "albedo_variant", 67, "family of trailing variant suffixes"

    trailing_variant_pattern = re.compile(rf"^{re.escape(current_stem)}[a-z]$", re.IGNORECASE)
    if any(trailing_variant_pattern.match(stem) for stem in sibling_stems):
        return "color", "albedo", 67, "family base file beside trailing variant suffixes"

    if sibling_types.intersection({"normal", "height", "roughness", "mask"}) and not re.search(
        r"(?:^|[_-])(m|sp|spec|specular)$",
        current_stem,
    ):
        return "color", "albedo", 66, "family contains technical companion maps"

    return None


def _infer_preview_semantics(
    preview_sample: TexturePreviewSample,
    *,
    original_dds_format: str,
    has_alpha: bool,
    family_members: Sequence[str],
) -> Optional[Tuple[str, str, int, str]]:
    del has_alpha
    original_upper = original_dds_format.strip().upper()
    sibling_types = {classify_texture_type(member) for member in family_members}
    sibling_types.discard("unknown")
    mean_rg = abs(preview_sample.mean_r - preview_sample.mean_g)
    mean_gb = abs(preview_sample.mean_g - preview_sample.mean_b)
    mean_rb = abs(preview_sample.mean_r - preview_sample.mean_b)
    max_mean_delta = max(mean_rg, mean_gb, mean_rb)
    blue_dominance = preview_sample.mean_b - max(preview_sample.mean_r, preview_sample.mean_g)

    if original_upper in {"BC5_UNORM", "BC5_SNORM"}:
        return "normal", "normal", 82, "BC5 source format is commonly used for normals"

    if blue_dominance >= 28.0 and preview_sample.mean_b >= 150.0 and preview_sample.opaque_fraction >= 0.95:
        return "normal", "normal", 78, "preview is strongly blue-dominant like a normal map"

    if preview_sample.mean_chroma <= 7.0 and preview_sample.luma_range >= 18.0:
        if original_upper.startswith("BC4") or original_upper.startswith("R8"):
            return "roughness", "roughness", 66, "preview is nearly grayscale and the source format is single-channel-like"
        return "mask", "grayscale_data", 62, "preview is nearly grayscale and looks like technical scalar data"

    if (
        original_upper.endswith("_SRGB")
        or sibling_types.intersection({"normal", "height", "roughness", "mask"})
        or preview_sample.transparent_fraction > 0.01
    ) and preview_sample.mean_chroma >= 12.0 and blue_dominance < 24.0 and max_mean_delta >= 8.0:
        return "color", "albedo", 70, "preview shows persistent color variation consistent with a visible color texture"

    return None


@lru_cache(maxsize=64)
def _combined_lowered_sidecar_text(sidecar_texts: Tuple[str, ...]) -> str:
    return "\n".join(text.lower() for text in sidecar_texts if text).lower()


def infer_texture_semantics(
    path_value: str | Path,
    *,
    sidecar_texts: Sequence[str] = (),
    original_dds_format: str = "",
    has_alpha: bool = False,
    family_members: Sequence[str] = (),
    preview_sample: Optional[TexturePreviewSample] = None,
) -> TextureSemanticProfile:
    path_text = _texture_path_text(path_value)
    lowered = path_text.lower()
    stem_lower = _path_stem(path_text)
    texture_type = classify_texture_type(path_text)
    semantic_subtype = texture_type
    confidence = 55 if texture_type == "unknown" else 72
    alpha_mode = "present" if has_alpha else "none"
    packed_channels: List[str] = []
    evidence: List[str] = []
    combined_sidecar_text = _combined_lowered_sidecar_text(tuple(sidecar_texts))
    original_upper = original_dds_format.strip().upper()
    exact_sidecar_hint = _select_exact_sidecar_semantic_hint(path_text, sidecar_texts)

    if exact_sidecar_hint is not None:
        texture_type, semantic_subtype, confidence, exact_evidence, exact_packed_channels = exact_sidecar_hint
        evidence.extend(exact_evidence)
        packed_channels.extend(exact_packed_channels)
    elif texture_type == "height":
        semantic_subtype = "height"
        if _stem_has_token(stem_lower, "disp", "displacement", "dmap") or _contains_any(
            combined_sidecar_text,
            ("displacement", "displace", "vertex offset", "vertex_offset"),
        ):
            semantic_subtype = "displacement"
            confidence = 90
            evidence.append("displacement naming/material hint")
        elif _stem_has_token(stem_lower, "bump", "bmp") or _contains_any(combined_sidecar_text, ("bump", "bumpmap")):
            semantic_subtype = "bump"
            confidence = 88
            evidence.append("bump naming/material hint")
        elif _stem_has_token(stem_lower, "parallax", "pom", "ssdm") or _contains_any(
            combined_sidecar_text,
            ("parallax", "pom", "ssdm"),
        ):
            semantic_subtype = "parallax_height"
            confidence = 92
            evidence.append("parallax/POM/SSDM hint")
        else:
            confidence = 78
            evidence.append("generic height/displacement naming")
    elif texture_type == "vector":
        semantic_subtype = "vector"
        if _stem_has_token(stem_lower, "dr"):
            semantic_subtype = "direction_vector"
            confidence = 94
            evidence.append("direction-vector suffix")
        elif _stem_has_token(stem_lower, "op"):
            semantic_subtype = "effect_vector"
            confidence = 90
            evidence.append("effect/distortion vector suffix")
        elif _contains_any(lowered, ("pivotpainter",)):
            semantic_subtype = "pivot_position"
            confidence = 94
            evidence.append("pivot-painter naming")
        elif _contains_any(lowered, ("pivotpos", "pivot_pos")):
            semantic_subtype = "pivot_position"
            confidence = 96
            evidence.append("pivot-position naming")
        elif _contains_any(lowered, ("flow", "velocity")) or _contains_any(
            combined_sidecar_text,
            ("flow", "velocity"),
        ):
            semantic_subtype = "flow_vector"
            confidence = 92
            evidence.append("flow/velocity hint")
        elif _contains_any(lowered, ("position", "/pos", "_pos", "worldpos", "world_pos")) or _contains_any(
            combined_sidecar_text,
            ("position", "world position", "pivot"),
        ):
            semantic_subtype = "position_vector"
            confidence = 90
            evidence.append("position/vector hint")
        else:
            confidence = 82
            evidence.append("generic vector naming")
    elif texture_type == "mask":
        semantic_subtype = "mask"
        sibling_types = {
            classify_texture_type(member)
            for member in family_members
            if str(member).replace("\\", "/").lower() != lowered
        }
        sibling_types.discard("unknown")
        if _contains_any(lowered, ("_orm", "/orm", "-orm")) or _contains_any(combined_sidecar_text, ("orm", "occlusion roughness metallic")):
            semantic_subtype = "orm"
            packed_channels.extend(("ao", "roughness", "metallic"))
            confidence = 95
            evidence.append("ORM packed-map hint")
        elif _contains_any(lowered, ("_rma", "/rma", "-rma")) or _contains_any(combined_sidecar_text, ("rma", "roughness metallic ao")):
            semantic_subtype = "rma"
            packed_channels.extend(("roughness", "metallic", "ao"))
            confidence = 95
            evidence.append("RMA packed-map hint")
        elif _contains_any(lowered, ("_mra", "/mra", "-mra")) or _contains_any(combined_sidecar_text, ("mra", "metallic roughness ao")):
            semantic_subtype = "mra"
            packed_channels.extend(("metallic", "roughness", "ao"))
            confidence = 95
            evidence.append("MRA packed-map hint")
        elif _contains_any(lowered, ("_arm", "/arm", "-arm")) or _contains_any(combined_sidecar_text, ("arm", "ao roughness metallic")):
            semantic_subtype = "arm"
            packed_channels.extend(("ao", "roughness", "metallic"))
            confidence = 95
            evidence.append("ARM packed-map hint")
        elif _stem_has_token(stem_lower, "sp", "spec", "specular"):
            semantic_subtype = "specular"
            packed_channels.append("specular")
            confidence = 90
            evidence.append("specular suffix")
        elif _stem_has_token(stem_lower, "ma"):
            semantic_subtype = "material_mask"
            confidence = 92
            evidence.append("material-mask suffix")
        elif _stem_has_token(stem_lower, "mg"):
            semantic_subtype = "material_response"
            confidence = 90
            evidence.append("material-response suffix")
        elif _stem_has_token(stem_lower, "m"):
            semantic_subtype = "packed_mask" if sibling_types.intersection({"roughness", "mask"}) else "mask"
            confidence = 80 if semantic_subtype == "packed_mask" else 76
            evidence.append("family-aware _m mask suffix")
        elif _stem_has_token(stem_lower, "subsurface") or _contains_any(combined_sidecar_text, ("subsurface", "sss")):
            semantic_subtype = "subsurface"
            confidence = 90
            evidence.append("subsurface/SSS hint")
        elif _stem_has_token(stem_lower, "emi"):
            semantic_subtype = "emissive_intensity"
            confidence = 88
            evidence.append("emissive-intensity suffix")
        elif _stem_has_token(stem_lower, "o"):
            semantic_subtype = "ao"
            packed_channels.append("ao")
            confidence = 90
            evidence.append("occlusion suffix")
        elif _contains_any(lowered, ("ao", "occlusion")) or _contains_any(combined_sidecar_text, ("ambient occlusion", "occlusion")):
            semantic_subtype = "ao"
            packed_channels.append("ao")
            confidence = 88
            evidence.append("ambient-occlusion hint")
        elif _contains_any(lowered, ("metal", "metallic")) or _contains_any(combined_sidecar_text, ("metallic", "metalness")):
            semantic_subtype = "metallic"
            packed_channels.append("metallic")
            confidence = 88
            evidence.append("metallic hint")
        elif _contains_any(lowered, ("spec", "specular")) or _contains_any(combined_sidecar_text, ("specular", "gloss")):
            semantic_subtype = "specular"
            packed_channels.append("specular")
            confidence = 88
            evidence.append("specular/gloss hint")
        elif _contains_any(lowered, ("opacity", "alpha", "1bit", "cutout")) or _contains_any(
            combined_sidecar_text,
            ("opacity", "alpha", "alpha mask", "cutout"),
        ):
            semantic_subtype = "opacity_mask"
            packed_channels.append("alpha")
            confidence = 90
            evidence.append("opacity/alpha mask hint")
        elif _contains_any(lowered, ("depth_grayscale", "grayscale")):
            semantic_subtype = "grayscale_data"
            confidence = 86
            evidence.append("grayscale scalar-data hint")
        elif _stem_has_token(stem_lower, "d"):
            semantic_subtype = "detail_support"
            confidence = 74
            evidence.append("grayscale support/detail suffix")
        else:
            confidence = 78
            evidence.append("generic mask naming")
    elif texture_type == "roughness":
        semantic_subtype = "roughness"
        if _contains_any(lowered, ("gloss", "smooth")) or _contains_any(combined_sidecar_text, ("gloss", "smoothness")):
            semantic_subtype = "gloss_or_smoothness"
            confidence = 86
            evidence.append("gloss/smoothness hint")
        else:
            confidence = 80
            evidence.append("roughness naming")
    elif texture_type == "color":
        semantic_subtype = "albedo" if (_contains_any(lowered, ("albedo", "basecolor", "base_color")) or _stem_has_token(stem_lower, "color", "albedo", "basecolor", "base_color", "col") or _COLOR_INFIX_PATTERN.search(stem_lower)) else "diffuse"
        confidence = 84
        evidence.append("color/albedo naming")
    elif texture_type == "normal":
        semantic_subtype = "world_normal" if _stem_has_token(stem_lower, "wn") else "normal"
        confidence = 96
        evidence.append("normal-map naming")
    elif texture_type == "emissive":
        semantic_subtype = "emissive_color" if _stem_has_token(stem_lower, "emc") else "emissive"
        confidence = 90
        evidence.append("emissive/glow naming")
    elif texture_type == "ui":
        semantic_subtype = "ui"
        confidence = 92
        evidence.append("UI naming/folder hint")
    elif texture_type == "impostor":
        semantic_subtype = "impostor"
        confidence = 92
        evidence.append("impostor naming")

    if has_alpha:
        if _contains_any(lowered, ("cutout", "clip", "alphatest", "alpha_test", "foliage", "holdout", "1bit")) or _contains_any(
            combined_sidecar_text,
            (
                "cutout",
                "alpha test",
                "alphatest",
                "clip(",
                "clip ",
                "keep coverage",
                "alpha coverage",
                "holdout",
                "alpha_to_coverage",
                "alpha to coverage",
            ),
        ):
            alpha_mode = "cutout"
            confidence = max(confidence, 88)
            evidence.append("alpha-test/cutout hint")
        elif _contains_any(combined_sidecar_text, ("premult", "premul", "premultiplied", "premultiplied alpha")):
            alpha_mode = "premultiplied"
            confidence = max(confidence, 84)
            evidence.append("premultiplied-alpha hint")
        elif semantic_subtype in {
            "orm",
            "rma",
            "mra",
            "arm",
            "packed_mask",
            "opacity_mask",
            "material_mask",
            "material_response",
            "ao",
            "metallic",
            "specular",
            "detail_support",
            "subsurface",
            "emissive_intensity",
            "grayscale_data",
        }:
            alpha_mode = "channel_data"
            evidence.append("alpha channel treated as data, not transparency")
        else:
            alpha_mode = "straight"

    if combined_sidecar_text and texture_type == "unknown":
        if _contains_any(combined_sidecar_text, ("normal", "normalmap")):
            texture_type = "normal"
            semantic_subtype = "normal"
            confidence = 74
            evidence.append("sidecar normal hint")
        elif _contains_any(combined_sidecar_text, ("roughness", "gloss", "smoothness")):
            texture_type = "roughness"
            semantic_subtype = "roughness"
            confidence = 72
            evidence.append("sidecar roughness hint")
        elif _contains_any(combined_sidecar_text, ("metallic", "specular", "ao", "occlusion", "mask")):
            texture_type = "mask"
            semantic_subtype = "packed_mask"
            confidence = 72
            evidence.append("sidecar packed-mask hint")
        elif _contains_any(combined_sidecar_text, ("height", "displacement", "bump", "parallax", "pom", "ssdm")):
            texture_type = "height"
            if _contains_any(combined_sidecar_text, ("displacement", "displace", "vertex offset", "vertex_offset")):
                semantic_subtype = "displacement"
                confidence = 80
                evidence.append("sidecar displacement hint")
            elif _contains_any(combined_sidecar_text, ("bump", "bumpmap")):
                semantic_subtype = "bump"
                confidence = 78
                evidence.append("sidecar bump hint")
            elif _contains_any(combined_sidecar_text, ("parallax", "pom", "ssdm")):
                semantic_subtype = "parallax_height"
                confidence = 82
                evidence.append("sidecar parallax/POM/SSDM hint")
            else:
                semantic_subtype = "height"
                confidence = 74
                evidence.append("sidecar height hint")
        elif _contains_any(combined_sidecar_text, ("basecolor", "albedo", "diffuse", "emissive")):
            texture_type = "color"
            semantic_subtype = "albedo"
            confidence = 70
            evidence.append("sidecar color hint")

    if texture_type == "unknown":
        if original_upper.endswith("_SRGB"):
            texture_type = "color"
            semantic_subtype = "albedo"
            confidence = max(confidence, 68)
            evidence.append(f"sRGB source format {original_upper}")
        elif original_upper in {"BC5_UNORM", "BC5_SNORM"}:
            texture_type = "normal"
            semantic_subtype = "normal"
            confidence = max(confidence, 78)
            evidence.append(f"BC5 source format {original_upper}")
        elif original_upper.startswith("BC4") or original_upper.startswith("R8"):
            texture_type = "mask"
            semantic_subtype = "grayscale_data"
            confidence = max(confidence, 62)
            evidence.append(f"single-channel-like source format {original_upper}")

    if texture_type == "unknown" and family_members:
        family_hint = _infer_family_semantics(path_text, family_members=family_members)
        if family_hint is not None:
            texture_type, semantic_subtype, confidence, reason = family_hint
            evidence.append(reason)

    if (
        texture_type == "unknown"
        and _GAME_COLOR_STEM_PATTERN.search(stem_lower)
        and (not original_upper or original_upper.startswith(_COLOR_DDS_FORMAT_PREFIXES))
    ):
        texture_type, semantic_subtype = "color", "albedo"
        confidence = max(confidence, 70)
        evidence.append("the game names color textures this way")

    if texture_type == "unknown" and preview_sample is not None:
        preview_hint = _infer_preview_semantics(
            preview_sample,
            original_dds_format=original_dds_format,
            has_alpha=has_alpha,
            family_members=family_members,
        )
        if preview_hint is not None:
            texture_type, semantic_subtype, confidence, reason = preview_hint
            evidence.append(reason)

    if "FLOAT" in original_upper or "SNORM" in original_upper:
        evidence.append(f"precision-sensitive format {original_upper}")
        confidence = max(confidence, 90)

    registered = get_registered_texture_classification(path_text)
    if registered is not None:
        texture_type = str(registered.texture_type or texture_type).strip().lower() or texture_type
        semantic_subtype = str(registered.semantic_subtype or texture_type).strip().lower() or texture_type
        confidence = 100
        evidence = [
            f"user classification registry: {texture_type}/{semantic_subtype}",
            *[item for item in evidence if not item.startswith("user classification registry:")],
        ]
        if texture_type in {"color", "ui", "emissive", "impostor", "normal", "roughness", "height", "vector"}:
            packed_channels = []

    return TextureSemanticProfile(
        path=path_text,
        texture_type=texture_type,
        semantic_subtype=semantic_subtype,
        confidence=confidence,
        alpha_mode=alpha_mode,
        packed_channels=_sorted_tuple(packed_channels),
        evidence=evidence,
    )


def suggest_texture_upscale_decision(
    path_value: str | Path,
    *,
    preset: str = UPSCALE_TEXTURE_PRESET_BALANCED,
    original_dds_format: str = "",
    has_alpha: bool = False,
    sidecar_texts: Sequence[str] = (),
    enable_automatic_rules: bool = True,
    family_members: Sequence[str] = (),
    preview_sample: Optional[TexturePreviewSample] = None,
) -> TextureUpscaleDecision:
    semantic = infer_texture_semantics(
        path_value,
        sidecar_texts=sidecar_texts,
        original_dds_format=original_dds_format,
        has_alpha=has_alpha,
        family_members=family_members,
        preview_sample=preview_sample,
    )
    texture_type = semantic.texture_type
    should_upscale = should_upscale_texture(texture_type, preset)
    notes: List[str] = []
    color_space = "unknown"
    format_strategy = "match_original"
    recommended_dds_format = original_dds_format.strip().upper()
    preserve_alpha = has_alpha
    preserve_original_due_to_intermediate = False
    intermediate_policy = "png_ok"
    precision_sensitive = False
    source_evidence = list(semantic.evidence)

    if texture_type in {"color", "ui", "emissive", "impostor"}:
        color_space = "srgb"
        format_strategy = "bc7_srgb"
        recommended_dds_format = "BC7_UNORM_SRGB"
        notes.append("Treat as color data and keep sRGB handling enabled.")
        if texture_type == "ui":
            notes.append("UI textures should avoid linear-color conversion.")
    elif texture_type == "normal":
        color_space = "linear"
        if has_alpha:
            format_strategy = "normal_with_alpha_linear"
            recommended_dds_format = "BC7_UNORM"
            preserve_alpha = True
            notes.append("Normal map appears to use alpha, so an alpha-capable linear format is safer than BC5.")
        else:
            format_strategy = "bc5_linear"
            recommended_dds_format = "BC5_UNORM"
            preserve_alpha = False
            notes.append("Normal maps should stay linear and usually compress to BC5.")
    elif texture_type == "height":
        color_space = "linear"
        format_strategy = "preserve_linear_scalar"
        if original_dds_format.strip().upper().startswith("R") and "FLOAT" in original_dds_format.strip().upper():
            recommended_dds_format = original_dds_format.strip().upper()
        else:
            recommended_dds_format = "BC4_UNORM"
        preserve_alpha = False
        notes.append(f"{semantic.semantic_subtype.replace('_', ' ')} maps are technical grayscale data and should stay linear.")
        notes.append("PNG intermediates can lose precision for these maps, so safer presets leave them unchanged.")
    elif texture_type == "vector":
        color_space = "linear"
        format_strategy = "preserve_vector_precision"
        recommended_dds_format = original_dds_format.strip().upper() or "BC5_UNORM"
        preserve_alpha = False
        notes.append(f"{semantic.semantic_subtype.replace('_', ' ')} maps often store signed or high-precision data and should stay linear.")
        notes.append("PNG intermediates can quantize vector data, so safer presets leave them unchanged.")
    elif texture_type == "roughness":
        color_space = "linear"
        format_strategy = "bc4_linear"
        recommended_dds_format = "BC4_UNORM"
        preserve_alpha = False
        notes.append("Roughness/gloss maps are usually safest as single-channel linear data.")
    elif texture_type == "mask":
        color_space = "linear"
        if semantic.semantic_subtype in {"orm", "rma", "mra", "arm", "packed_mask"}:
            format_strategy = "preserve_packed_channels"
            recommended_dds_format = original_dds_format.strip().upper() or ("BC7_UNORM" if has_alpha else "BC1_UNORM")
            preserve_alpha = has_alpha
            notes.append("Packed channel maps should preserve exact channel meaning and stay linear.")
        elif semantic.semantic_subtype == "opacity_mask":
            format_strategy = "alpha_mask_linear"
            recommended_dds_format = "BC7_UNORM" if has_alpha else "BC4_UNORM"
            preserve_alpha = has_alpha
            notes.append("Opacity/alpha masks should stay linear and preserve alpha semantics.")
        else:
            format_strategy = "bc7_linear" if has_alpha else "bc4_linear"
            recommended_dds_format = "BC7_UNORM" if has_alpha else "BC4_UNORM"
            notes.append("Packed or mask maps should stay linear; keep alpha if the source uses it.")
    else:
        if recommended_dds_format not in SUPPORTED_DDS_FORMAT_CHOICES:
            recommended_dds_format = original_dds_format.strip().upper() or "MATCH_ORIGINAL"
        notes.append("Unknown textures should be reviewed before forcing a new format.")

    if semantic.alpha_mode == "cutout":
        preserve_alpha = True
        notes.append("Alpha-tested/cutout texture detected; alpha-aware mip handling is recommended.")
    elif semantic.alpha_mode == "premultiplied":
        preserve_alpha = True
        notes.append("Possible premultiplied-alpha texture detected; verify blend behavior after rebuild.")
    elif semantic.alpha_mode == "channel_data":
        notes.append("Alpha appears to be channel data rather than transparency; separate-alpha mip handling may be safer.")

    if original_dds_format:
        original_upper = original_dds_format.strip().upper()
        if "FLOAT" in original_upper or "SNORM" in original_upper:
            precision_sensitive = True
        if original_upper in SUPPORTED_DDS_FORMAT_CHOICES and original_upper != recommended_dds_format:
            notes.append(f"Source format is {original_upper}; compare it against the suggested output format before changing it.")
        elif texture_type in {"height", "vector"} and original_upper and original_upper != recommended_dds_format:
            notes.append(f"Source format is {original_upper}; preserve it if this map carries precision-sensitive technical data.")

    if enable_automatic_rules:
        original_upper = original_dds_format.strip().upper()
        if "FLOAT" in original_upper or "SNORM" in original_upper:
            precision_sensitive = True
            preserve_original_due_to_intermediate = True
            intermediate_policy = "preserve_original"
            notes.append("Automatic rules will preserve the original DDS because the source format is precision-sensitive.")
        elif texture_type == "vector":
            preserve_original_due_to_intermediate = True
            intermediate_policy = "preserve_original"
            notes.append("Automatic rules will preserve the original DDS for vector-style technical maps.")
        elif texture_type == "height":
            preserve_original_due_to_intermediate = True
            intermediate_policy = "preserve_original"
            notes.append("Automatic rules will preserve the original DDS for grayscale height/displacement support maps.")
        elif texture_type == "roughness":
            preserve_original_due_to_intermediate = True
            intermediate_policy = "preserve_original"
            notes.append("Automatic rules will preserve the original DDS for roughness/gloss-style scalar maps.")
        elif texture_type == "mask":
            preserve_original_due_to_intermediate = True
            intermediate_policy = "preserve_original"
            notes.append("Automatic rules will preserve the original DDS for mask, support, and packed-channel maps.")
        elif is_png_intermediate_high_risk(texture_type, original_dds_format):
            intermediate_policy = "risky_png"
            notes.append("PNG intermediates are risky for this texture type or source format.")

    if semantic.alpha_mode == "cutout" and intermediate_policy == "png_ok":
        intermediate_policy = "risky_png"
    if source_evidence:
        notes.append("semantic evidence: " + "; ".join(source_evidence[:4]))

    return TextureUpscaleDecision(
        path=path_value,
        texture_type=texture_type,
        semantic_subtype=semantic.semantic_subtype,
        semantic_confidence=semantic.confidence,
        should_upscale=should_upscale,
        recommended_colorspace=color_space,
        format_strategy=format_strategy,
        recommended_dds_format=recommended_dds_format,
        preserve_alpha=preserve_alpha,
        alpha_mode=semantic.alpha_mode,
        packed_channels=semantic.packed_channels,
        precision_sensitive=precision_sensitive,
        preserve_original_due_to_intermediate=preserve_original_due_to_intermediate,
        intermediate_policy=intermediate_policy,
        source_evidence=source_evidence,
        notes=notes,
    )


def build_texture_upscale_decisions(
    paths: Sequence[str | Path],
    *,
    preset: str = UPSCALE_TEXTURE_PRESET_BALANCED,
    original_dds_format: str = "",
) -> List[TextureUpscaleDecision]:
    return [
        suggest_texture_upscale_decision(str(path), preset=preset, original_dds_format=original_dds_format)
        for path in paths
    ]


def build_ncnn_retry_tile_candidates(
    tile_size: int,
    *,
    minimum_tile_size: int = 32,
    include_full_frame_fallback: bool = False,
) -> NcnnRetryPlan:
    requested = max(0, int(tile_size))
    minimum = max(1, int(minimum_tile_size))
    candidates: List[int] = []
    if requested == 0:
        for candidate in (512, 256, 128, 64, 32):
            if candidate >= minimum and candidate not in candidates:
                candidates.append(candidate)
        return NcnnRetryPlan(requested_tile_size=requested, candidate_tile_sizes=tuple(candidates))

    current = max(0, requested // 2)
    while current >= minimum:
        if current not in candidates:
            candidates.append(current)
        if current == minimum:
            break
        next_value = max(minimum, current // 2)
        if next_value == current:
            break
        current = next_value

    if requested > 0 and include_full_frame_fallback and 0 not in candidates:
        candidates.append(0)

    return NcnnRetryPlan(requested_tile_size=requested, candidate_tile_sizes=tuple(candidates))


def _strip_family_suffix(stem: str) -> str:
    candidate = stem
    changed = True
    while changed:
        changed = False
        for pattern in _GROUP_SUFFIX_PATTERNS:
            updated = pattern.sub("", candidate)
            if updated != candidate:
                candidate = updated
                changed = True
    candidate = candidate.rstrip("._- ")
    return candidate or stem


def derive_texture_group_key(path_value: str | Path) -> str:
    normalized = _texture_path_text(path_value)
    if "/" in normalized:
        folder, filename = normalized.rsplit("/", 1)
    else:
        folder, filename = "", normalized
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    extension = f".{filename.rsplit('.', 1)[1].lower()}" if "." in filename else ""
    if extension in _SIDECARE_EXTENSIONS:
        return f"{folder}/{stem}" if folder else stem
    family = _strip_family_suffix(stem)
    return f"{folder}/{family}" if folder else family


def group_texture_paths(paths: Sequence[str | Path]) -> List[TextureSetBundle]:
    grouped: Dict[str, TextureSetBundle] = {}
    for value in paths:
        path_text = str(value).replace("\\", "/")
        group_key = derive_texture_group_key(path_text)
        if "/" in path_text:
            folder, filename = path_text.rsplit("/", 1)
        else:
            folder, filename = "", path_text
        stem = filename.rsplit(".", 1)[0] if "." in filename else filename
        extension = f".{filename.rsplit('.', 1)[1].lower()}" if "." in filename else ""
        texture_type = classify_texture_type(path_text) if extension not in _SIDECARE_EXTENSIONS else "sidecar"
        bundle = grouped.setdefault(
            group_key,
            TextureSetBundle(
                group_key=group_key,
                root_name=group_key.rsplit("/", 1)[-1],
            ),
        )
        bundle.members.append(path_text)
        bundle.texture_types.append(texture_type)
        if folder:
            package_label = folder.split("/", 1)[0]
            if package_label and package_label not in bundle.package_labels:
                bundle.package_labels.append(package_label)
        if extension in _SIDECARE_EXTENSIONS:
            bundle.sidecar_count += 1
    bundles = sorted(grouped.values(), key=lambda item: (item.group_key.lower(), item.root_name.lower()))
    for bundle in bundles:
        bundle.members.sort(key=str.lower)
        bundle.texture_types = list(dict.fromkeys(bundle.texture_types))
        bundle.package_labels.sort(key=str.lower)
    return bundles


def copy_loose_tree_preserving_paths(
    source_root: Path,
    destination_root: Path,
    *,
    selected_paths: Optional[Sequence[Path | str]] = None,
    overwrite: bool = False,
    dry_run: bool = False,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_log: Optional[Callable[[str], None]] = None,
) -> LooseTreeCopyResult:
    resolved_source = Path(source_root)
    resolved_destination = Path(destination_root)
    if not resolved_source.exists() or not resolved_source.is_dir():
        raise ValueError(f"Source root does not exist: {resolved_source}")

    if selected_paths is None:
        source_files = [path for path in resolved_source.rglob("*") if path.is_file()]
    else:
        source_files = []
        for entry in selected_paths:
            candidate = Path(entry)
            if not candidate.is_absolute():
                candidate = resolved_source / candidate
            source_files.append(candidate)

    created_dirs: set[Path] = set()
    copied_files = 0
    skipped_files = 0
    overwritten_files = 0
    failed_files = 0
    copied_paths: List[str] = []
    skipped_paths: List[str] = []
    failed_paths: List[str] = []

    total = len(source_files)
    for index, source_file in enumerate(source_files, start=1):
        try:
            source_file = source_file.resolve()
            rel_path = source_file.relative_to(resolved_source.resolve())
            destination_file = resolved_destination / rel_path
            destination_file.parent.mkdir(parents=True, exist_ok=True)
            created_dirs.add(destination_file.parent)
            if destination_file.exists() and not overwrite:
                skipped_files += 1
                skipped_paths.append(rel_path.as_posix())
                if on_log:
                    on_log(f"Skipping existing file: {rel_path.as_posix()}")
            else:
                if destination_file.exists():
                    overwritten_files += 1
                if not dry_run:
                    shutil.copy2(source_file, destination_file)
                copied_files += 1
                copied_paths.append(rel_path.as_posix())
                if on_log:
                    action = "DRYRUN COPY" if dry_run else "COPY"
                    on_log(f"{action} {rel_path.as_posix()}")
        except Exception:
            failed_files += 1
            failed_paths.append(str(source_file))
            if on_log:
                on_log(f"Failed to copy {source_file}")
        if on_progress:
            on_progress(index, total, f"{index} / {total} files")

    return LooseTreeCopyResult(
        source_root=resolved_source,
        destination_root=resolved_destination,
        total_files=total,
        copied_files=copied_files,
        skipped_files=skipped_files,
        overwritten_files=overwritten_files,
        created_dirs=len(created_dirs),
        failed_files=failed_files,
        copied_paths=copied_paths,
        skipped_paths=skipped_paths,
        failed_paths=failed_paths,
    )


def _copy_file_with_cancellation(
    source: Path,
    destination: Path,
    stop_event: threading.Event,
) -> None:
    with source.open("rb") as source_handle, destination.open("wb") as destination_handle:
        while chunk := source_handle.read(1024 * 1024):
            raise_if_cancelled(stop_event)
            destination_handle.write(chunk)
    raise_if_cancelled(stop_event)
    shutil.copystat(source, destination)


def copy_mod_ready_loose_tree(
    source_root: Path,
    destination_root: Path,
    *,
    selected_paths: Optional[Sequence[Path | str]] = None,
    overwrite: bool = False,
    dry_run: bool = False,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> LooseTreeCopyResult:
    from cdmw.core.mod_package import (
        is_mod_package_payload_path,
        normalize_mod_package_payload_path,
    )

    resolved_source = Path(source_root)
    resolved_destination = Path(destination_root)
    if not resolved_source.exists() or not resolved_source.is_dir():
        raise ValueError(f"Source root does not exist: {resolved_source}")

    if selected_paths is None:
        source_files = []
        for path in resolved_source.rglob("*"):
            raise_if_cancelled(stop_event)
            if path.is_file():
                source_files.append(path)
    else:
        source_files = []
        for entry in selected_paths:
            raise_if_cancelled(stop_event)
            candidate = Path(entry)
            if not candidate.is_absolute():
                candidate = resolved_source / candidate
            source_files.append(candidate)

    created_dirs: set[Path] = set()
    copied_files = 0
    skipped_files = 0
    overwritten_files = 0
    failed_files = 0
    copied_paths: List[str] = []
    skipped_paths: List[str] = []
    failed_paths: List[str] = []

    total = len(source_files)
    for index, source_file in enumerate(source_files, start=1):
        raise_if_cancelled(stop_event)
        try:
            source_file = source_file.resolve()
            source_rel_path = source_file.relative_to(resolved_source.resolve())
            if not is_mod_package_payload_path(source_rel_path):
                if on_log:
                    on_log(f"Skipping non-payload package file: {source_rel_path.as_posix()}")
                if on_progress:
                    on_progress(index, total, f"{index} / {total} files")
                continue
            rel_path = Path(normalize_mod_package_payload_path(source_rel_path).as_posix())
            destination_file = resolved_destination / rel_path
            destination_file.parent.mkdir(parents=True, exist_ok=True)
            created_dirs.add(destination_file.parent)
            if destination_file.exists() and not overwrite:
                skipped_files += 1
                skipped_paths.append(rel_path.as_posix())
                if on_log:
                    on_log(f"Skipping existing file: {rel_path.as_posix()}")
            else:
                if destination_file.exists():
                    overwritten_files += 1
                if not dry_run:
                    if stop_event is None:
                        shutil.copy2(source_file, destination_file)
                    else:
                        _copy_file_with_cancellation(source_file, destination_file, stop_event)
                    raise_if_cancelled(stop_event)
                copied_files += 1
                copied_paths.append(rel_path.as_posix())
                if on_log:
                    action = "DRYRUN COPY" if dry_run else "COPY"
                    on_log(f"{action} {rel_path.as_posix()}")
        except Exception:
            raise_if_cancelled(stop_event)
            failed_files += 1
            failed_paths.append(str(source_file))
            if on_log:
                on_log(f"Failed to copy {source_file}")
        if on_progress:
            on_progress(index, total, f"{index} / {total} files")

    return LooseTreeCopyResult(
        source_root=resolved_source,
        destination_root=resolved_destination,
        total_files=total,
        copied_files=copied_files,
        skipped_files=skipped_files,
        overwritten_files=overwritten_files,
        created_dirs=len(created_dirs),
        failed_files=failed_files,
        copied_paths=copied_paths,
        skipped_paths=skipped_paths,
        failed_paths=failed_paths,
    )
