"""Synthesised environment preset prefabs, laid out like the shipped ones.

A root ``SceneObject`` whose ``_components`` hold a ``WeatherComponent`` and a
``ScenePostProcessingComponent``. Each component points (kind 5) at a pointee
read by its stated type -- ``WeatherConstant`` and ``ScenePostProcessing`` --
whose presence mask selects the members it stores, exactly as
``weather.prefab`` does. ``WeatherConstant`` also holds a climate texture as a
kind-4 ``ResourceReferencePath_ITexture`` pointee. Owned fixtures: no shipped
bytes.
"""

from __future__ import annotations

import struct
from typing import Mapping, Sequence

from cdmw.core.prefab_binary import KIND_COLLECTION, KIND_INLINE, KIND_OBJECT, KIND_POINTER, KIND_STRING


def _text(value: str) -> bytes:
    raw = value.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _member(name: str, type_name: str, flags: int, size: int, attr: int = 0) -> bytes:
    return _text(name) + _text(type_name) + struct.pack("<HHHH", flags, size, attr, 0)


def _type(name: str, members: Sequence[bytes]) -> bytes:
    return _text(name) + struct.pack("<H", len(members)) + b"".join(members)


#: (name, declared type, size). Inline unless the type is ReflectObject.
WEATHER_MEMBERS: tuple[tuple[str, str, int], ...] = (
    ("_BlendCheckToggle", "bool", 1),
    ("_climateTexture1", "ReflectObject", 8),
    ("_check__cloudiness", "bool", 1),
    ("_cloudiness", "float", 4),
    ("_check__windSpeed", "bool", 1),
    ("_windSpeed", "float", 4),
    ("_check__precipitation", "bool", 1),
    ("_precipitation", "float", 4),
    ("_mieScatterColor", "Color", 4),
    ("_seedPoint", "float2", 8),
    ("_rain", "float", 4),
)
POST_MEMBERS: tuple[tuple[str, str, int], ...] = (
    ("_bEyeAdapt", "bool", 1),
    ("_exposureCompensation", "float", 4),
    ("_chromaticAberrationRatio", "float", 4),
    ("_vignettingRatio", "float", 4),
    ("_filmGrainRatio", "float", 4),
    ("_saturation", "float", 4),
    ("_whiteBalance", "int", 4),
)
WEATHER_COMPONENT = (("_isEnable", "bool", 1), ("_priority", "int32", 4), ("_constantRef", "ReflectObjectPtr", 8))
POST_COMPONENT = (("_isEnable", "bool", 1), ("_postProcessingInfo", "ReflectObjectPtr", 8), ("_priority", "int", 4))

DEFAULT_WEATHER = {
    "_cloudiness": struct.pack("<f", 0.5),
    "_check__windSpeed": b"\x00",
    "_windSpeed": struct.pack("<f", 2.0),
    "_mieScatterColor": bytes((0x19, 0x24, 0xFF, 0xFF)),  # B, G, R, A of #ff2419ff
    "_climateTexture1": "texture/climate_texture_1.dds",
}
DEFAULT_POST = {
    "_exposureCompensation": struct.pack("<f", 0.25),
    "_filmGrainRatio": struct.pack("<f", 0.4),
    "_vignettingRatio": struct.pack("<f", 0.3),
}

_TYPES = ("SceneObject", "WeatherComponent", "WeatherConstant", "ResourceReferencePath_ITexture",
          "ScenePostProcessingComponent", "ScenePostProcessing")
_INDEX = {name: index for index, name in enumerate(_TYPES)}


def _flags(type_name: str) -> int:
    if type_name == "ReflectObject":
        return KIND_OBJECT
    if type_name == "ReflectObjectPtr":
        return KIND_POINTER
    return KIND_INLINE


def _type_table() -> bytes:
    table = bytearray()
    table += _type("SceneObject", [_member("_components", "ReflectObjectPtr", KIND_COLLECTION, 0, 0x1008),
                                   _member("_childSceneObjects", "ReflectObjectPtr", KIND_COLLECTION, 0, 0x1028)])
    table += _type("WeatherComponent", [_member(n, t, _flags(t), s) for n, t, s in WEATHER_COMPONENT])
    table += _type("WeatherConstant", [_member(n, t, _flags(t), s, 0x20 if n.startswith("_check__") else 0)
                                       for n, t, s in WEATHER_MEMBERS])
    table += _type("ResourceReferencePath_ITexture", [_member("_path", "NormalizedPathA", KIND_STRING, 1)])
    table += _type("ScenePostProcessingComponent", [_member(n, t, _flags(t), s) for n, t, s in POST_COMPONENT])
    table += _type("ScenePostProcessing", [_member(n, t, _flags(t), s) for n, t, s in POST_MEMBERS])
    return bytes(table)


class _Blob:
    def __init__(self, base: int) -> None:
        self.base = base
        self.out = bytearray()

    def here(self) -> int:
        return self.base + len(self.out)

    def pointer_record(self, *, presence_byte: bool, mask: int, width: int, type_index: int) -> int:
        """Header, owner and self pointer; returns the pointee start (relative)."""
        if presence_byte:
            self.out += b"\x01"
        self.out += struct.pack("<H", width) + mask.to_bytes(width, "little")
        self.out += struct.pack("<H", type_index) + b"\x00"
        self.out += b"\xff" * 8
        self.out += struct.pack("<I", self.here() + 4)
        start = len(self.out)
        self.out += struct.pack("<HH", 0, 0)
        return start

    def close(self, start: int) -> None:
        self.out += struct.pack("<I", len(self.out) - start)

    def path(self, text: str) -> None:
        start = self.pointer_record(presence_byte=False, mask=1, width=1, type_index=_INDEX["ResourceReferencePath_ITexture"])
        self.out += _text(text)
        self.close(start)

    def stated(self, type_name: str, members, values: Mapping[str, object]) -> None:
        mask = sum(1 << bit for bit, (name, _t, _s) in enumerate(members) if name in values)
        width = max(1, (len(members) + 7) // 8)
        start = self.pointer_record(presence_byte=True, mask=mask, width=width, type_index=_INDEX[type_name])
        for name, type_name_, _size in members:
            if name not in values:
                continue
            value = values[name]
            if type_name_ == "ReflectObject":
                self.path(str(value))
            else:
                self.out += bytes(value)  # type: ignore[arg-type]
        self.close(start)


def build_environment_prefab(
    *,
    weather: Mapping[str, object] | None = None,
    post: Mapping[str, object] | None = None,
    with_weather: bool = True,
    with_post: bool = True,
    priority: int = 50,
) -> bytes:
    """A preset prefab: ``weather`` and ``post`` map member names to stored bytes (a path for a texture)."""

    weather = dict(DEFAULT_WEATHER if weather is None else weather)
    post = dict(DEFAULT_POST if post is None else post)
    components = []
    if with_weather:
        components.append("WeatherComponent")
    if with_post:
        components.append("ScenePostProcessingComponent")
    types = _type_table()
    header = bytearray(struct.pack("<HHH", 0xFFFF, 4, 0) + b"\x00" * 8)
    header += struct.pack("<I", 15) + struct.pack("<H", len(_TYPES)) + types
    pool = struct.pack("<I", 0)
    base = len(header) + len(pool) + 28
    blob = _Blob(base)
    blob.out += struct.pack("<H", 2) + (0b1).to_bytes(6, "little")
    blob.out += b"\x00" + struct.pack("<I", len(components))
    # The list preamble the shipped presets carry: no ids, u32 2, u32 0, no keys.
    blob.out += b"\x00" + struct.pack("<III", 2, 0, 0)
    for number, component in enumerate(components):
        members = WEATHER_COMPONENT if component == "WeatherComponent" else POST_COMPONENT
        mask = (1 << len(members)) - 1
        blob.out += struct.pack("<H", 1) + bytes((mask,)) + struct.pack("<H", _INDEX[component]) + b"\x00"
        blob.out += b"\x00" * 8
        blob.out += struct.pack("<I", blob.here() + 4)
        name_start = len(blob.out)
        blob.out += struct.pack("<HHH", 0, 1, 0) + _text(f"{component}_{number}")
        for name, type_name, _size in members:
            if name == "_isEnable":
                blob.out += b"\x01"
            elif name == "_priority":
                blob.out += struct.pack("<i", priority)
            elif component == "WeatherComponent":
                blob.stated("WeatherConstant", WEATHER_MEMBERS, weather)
            else:
                blob.stated("ScenePostProcessing", POST_MEMBERS, post)
        blob.out += struct.pack("<I", len(blob.out) - name_start)
    blob.out += b"\x01"  # the unselected, empty _childSceneObjects
    data_header = struct.pack("<III", 1, base + len(blob.out), 0) + struct.pack("<Q", 0xFFFFFFFFFFFFFFFF)
    data_header += struct.pack("<II", base, len(blob.out))
    return bytes(header + pool + data_header + blob.out)


POSTPROCESS_XML = (
    "﻿<ScenePostProcessing ReflectObjectXMLDataVersion=\"9\" _minLuminance=\"0.000001\" "
    "_focusDistance=\"3.000000\" _blurOrientation=\"1.000000 0.000000\">\r\n"
    "\t<Vector Name=\"_materialSky\" IdBase=\"0\" isOverrided=\"true\">\r\n"
    "\t\t<Material ItemID=\"0\" _materialName=\"PostProcessSky\">\r\n"
    "\t\t\t<Vector Name=\"_parameters\" IdBase=\"2\" isOverrided=\"true\">\r\n"
    "\t\t\t\t<MaterialParameterTexture StringItemID=\"_moonTexture\" ItemID=\"1\" _name=\"_moonTexture\">\r\n"
    "\t\t\t\t\t<ResourceReferencePath_ITexture Name=\"_value\" _path=\"texture/moon.dds\"/>\r\n"
    "\t\t\t\t</MaterialParameterTexture>\r\n"
    "\t\t\t\t<MaterialParameterFloat StringItemID=\"_starRatio\" ItemID=\"2\" _name=\"_starRatio\" "
    "_value=\"0.500000\"/>\r\n"
    "\t\t\t\t<MaterialParameterColor StringItemID=\"_enemyMaskColor\" ItemID=\"3\" _name=\"_enemyMaskColor\" "
    "_value=\"#ff2419ff\"/>\r\n"
    "\t\t\t\t<!-- 주석: a comment the editor must keep -->\r\n"
    "\t\t\t</Vector>\r\n"
    "\t\t</Material>\r\n"
    "\t</Vector>\r\n"
    "</ScenePostProcessing>\r\n"
).encode("utf-8")

LIGHT_PRESET_XML = (
    "﻿<LightPreset>\r\n"
    "\t<Unit Name=\"Lux\">\r\n"
    "\t\t<Light Name=\"Sun\" Value=\"1000\"/>\r\n"
    "\t\t<Light Name=\"Moon\" Value=\"0.1\"/>\r\n"
    "\t</Unit>\r\n"
    "\t<Unit Name=\"Lumen\">\r\n"
    "\t\t<Light Name=\"Candlelight\" \t\t\tValue=\"12.57\" \tColorTemperature=\"1850\"/>\r\n"
    "\t</Unit>\r\n"
    "\t<Unit Name=\"Nit\">\r\n"
    "\t\t<!-- 촛불 -->\r\n"
    "\t\t<Light Name=\"Spark\" Value=\"60000\" AutoExposure=\"True\"/>\r\n"
    "\t</Unit>\r\n"
    "</LightPreset>\r\n"
).encode("utf-8")
