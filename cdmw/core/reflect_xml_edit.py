"""Edit attribute values of the two global environment XML presets, byte for byte.

``miscellaneous/postprocess/default.xml`` is a ``ReflectObjectXMLData`` document
(``ReflectObjectXMLDataVersion="9"``): a ``ScenePostProcessing`` element whose
attributes are members, with ``Material`` / ``MaterialParameter*`` children.
``miscellaneous/lightpreset.xml`` is a plain ``LightPreset`` table of ``Unit``
and ``Light`` elements.

Both are edited by replacing the text inside one attribute's quotes and nothing
else. Re-serialising through an XML library would drop the byte-order mark,
CRLF line ends, tab alignment, Korean comments and the files' mixed number
formats, so the no-edit round trip would already differ. Instead the file is
tokenised once to find each attribute's byte span; an edit rewrites only those
spans, and the result is parsed again, checked well-formed, and must read back
with every other value unchanged.

Keys, like the prefab editor's:

* ``ScenePostProcessing._minLuminance`` -- an attribute of the root (or of any
  other reflect element, by its tag);
* ``material:PostProcessUnderwater._underWaterTintColor`` -- a material
  parameter's ``_value``;
* ``texture:material:PostProcessSky._moonTexture`` -- a texture parameter's path;
* ``light:Lumen.Candlelight.Value`` -- a light's value or ``ColorTemperature``.

``Color`` values are ``#RRGGBBAA`` here; the binary presets store the same
colour as B, G, R, A (see :mod:`cdmw.domain.archives.prefab_values`).
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from typing import Mapping, Optional

from cdmw.domain.archives.prefab_values import color_from_xml, color_to_xml

_TOKEN = re.compile(
    rb'<!--.*?-->|<\?.*?\?>|<(/?)([A-Za-z_][\w.\-:]*)((?:\s+[^\s=/>]+\s*=\s*"[^"]*")*)\s*(/?)>',
    re.DOTALL,
)
_ATTRIBUTE = re.compile(rb'([^\s=/>]+)\s*=\s*"([^"]*)"')
_NUMBER = re.compile(r"^-?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{8}$")
_PATH = re.compile(r"\.(dds|png|tga|xml|prefab)$", re.IGNORECASE)
#: Members the reflection data declares as integers.
_INT_NAMES = frozenset({"_gaussianBlurIteration", "_whiteBalance", "_localToneMappingMip",
                        "_localToneMappingDisplayMip", "_priority", "ColorTemperature"})
_READ_ONLY = frozenset({"ReflectObjectXMLDataVersion", "IdBase", "ItemID", "StringItemID", "Name",
                        "isOverrided", "_name", "_materialName"})


class ReflectXmlError(ValueError):
    """An XML preset edit that cannot be made; the message is for the user."""


@dataclass(frozen=True, slots=True)
class XmlValue:
    """One editable attribute value and where its text sits."""

    key: str
    element: str
    attribute: str
    text: str
    kind: str
    #: Byte span of the text between the quotes.
    start: int
    end: int
    #: ``material`` name for a material parameter, or the ``Unit`` of a light.
    group: str = ""

    @property
    def value(self) -> object:
        return parse_xml_value(self.kind, self.text)

    def to_data(self) -> dict[str, object]:
        value = self.value
        return {"key": self.key, "element": self.element, "attribute": self.attribute, "kind": self.kind,
                "text": self.text, "value": list(value) if isinstance(value, tuple) else value,
                "group": self.group}


@dataclass(frozen=True, slots=True)
class XmlPreset:
    values: tuple[XmlValue, ...]
    root: str
    _by_key: dict = field(default_factory=dict, compare=False, repr=False)

    def value(self, key: str) -> Optional[XmlValue]:
        if not self._by_key:
            self._by_key.update({item.key: item for item in self.values})
        return self._by_key.get(key)

    def to_data(self) -> dict[str, object]:
        return {"root": self.root, "values": [item.to_data() for item in self.values]}


def _kind(attribute: str, text: str) -> str:
    if attribute in _READ_ONLY:
        return "text"
    stripped = text.strip()
    if _COLOR.match(stripped):
        return "color"
    if stripped.lower() in ("true", "false"):
        return "bool"
    if _PATH.search(stripped):
        return "path"
    parts = stripped.split()
    if parts and all(_NUMBER.match(part) for part in parts):
        if len(parts) == 1:
            return "int" if attribute in _INT_NAMES and "." not in stripped else "float"
        if len(parts) in (2, 3, 4):
            return f"float{len(parts)}"
    return "text"


def parse_xml_value(kind: str, text: str) -> object:
    stripped = text.strip()
    if kind == "color":
        return color_from_xml(stripped)
    if kind == "bool":
        return stripped.lower() == "true"
    if kind == "int":
        return int(stripped)
    if kind == "float":
        return float(stripped)
    if kind in ("float2", "float3", "float4"):
        return tuple(float(part) for part in stripped.split())
    return text


def _format_number(value: float, like: str) -> str:
    decimals = like.split(".", 1)[1] if "." in like else ""
    if decimals and decimals.isdigit() and len(decimals) == 6:
        return f"{value:.6f}"
    if "." not in like and float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    text = repr(float(value))
    if "e" in text or "E" in text:
        text = f"{value:.12f}".rstrip("0").rstrip(".")
    return text


def format_xml_value(kind: str, value: object, like: str) -> str:
    """``value`` as text in the style of the text it replaces (``like``)."""

    if kind == "color":
        text = color_to_xml(value)
        digits = like.strip()[1:]
        upper = any(c.isalpha() for c in digits) and digits == digits.upper()
        return "#" + text[1:].upper() if upper else text
    if kind == "bool":
        if not isinstance(value, bool):
            raise ReflectXmlError("A yes/no value needs true or false.")
        word = "true" if value else "false"
        return word.capitalize() if like[:1].isupper() else word
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) != int(value):
            raise ReflectXmlError("This value is a whole number.")
        return str(int(value))
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ReflectXmlError("This value must be a finite number.")
        return _format_number(float(value), like.strip())
    if kind in ("float2", "float3", "float4"):
        count = int(kind[-1])
        items = tuple(value)  # type: ignore[arg-type]
        if len(items) != count or any(isinstance(item, bool) or not isinstance(item, (int, float))
                                       or not math.isfinite(float(item)) for item in items):
            raise ReflectXmlError(f"This value needs {count} finite numbers.")
        parts = like.split()
        return " ".join(_format_number(float(item), parts[min(index, len(parts) - 1)])
                        for index, item in enumerate(items))
    if kind == "path":
        text = str(value or "").replace("\\", "/").strip()
        if not text or text.startswith("/") or ".." in text.split("/") or not text.lower().endswith(".dds"):
            raise ReflectXmlError(f"{value!r} is not a texture path (a game path ending in .dds).")
        if not text.isascii() or any(ch in text for ch in '<>&"|?*:'):
            raise ReflectXmlError(f"{value!r} is not a texture path the game can use.")
        return text
    raise ReflectXmlError("This value cannot be edited.")


def read_xml_preset(data: bytes) -> XmlPreset:
    """Every attribute value of an environment XML preset, with its byte span."""

    data = bytes(data)
    try:
        text_start = 3 if data.startswith(b"\xef\xbb\xbf") else 0
        ElementTree.fromstring(data[text_start:])
    except ElementTree.ParseError as exc:
        raise ReflectXmlError(f"The XML preset is not well-formed: {exc}") from exc
    values: list[XmlValue] = []
    stack: list[tuple[str, dict[str, str]]] = []
    seen: dict[str, int] = {}
    root = ""
    position = 0
    for match in _TOKEN.finditer(data):
        between = data[position:match.start()]
        if b"<" in between or b">" in between:
            raise ReflectXmlError("The XML preset holds markup this editor does not read.")
        position = match.end()
        closing, tag_bytes, attrs_bytes, empty = match.group(1), match.group(2), match.group(3), match.group(4)
        if tag_bytes is None:
            continue  # comment or declaration
        tag = tag_bytes.decode("utf-8")
        if closing:
            if not stack or stack[-1][0] != tag:
                raise ReflectXmlError(f"The XML preset closes {tag} out of order.")
            stack.pop()
            continue
        attrs_at = match.start(3)
        attributes: list[tuple[str, str, int, int]] = []
        for attr in _ATTRIBUTE.finditer(attrs_bytes or b""):
            name = attr.group(1).decode("utf-8")
            value = attr.group(2).decode("utf-8")
            attributes.append((name, value, attrs_at + attr.start(2), attrs_at + attr.end(2)))
        named = {name: value for name, value, _s, _e in attributes}
        if not stack:
            root = tag
        values.extend(_values_of(tag, attributes, named, stack, seen))
        if not empty:
            stack.append((tag, named))
    if stack or data[position:].strip(b" \t\r\n"):
        raise ReflectXmlError("The XML preset does not end where its root element does.")
    return XmlPreset(tuple(values), root)


def _unique(key: str, seen: dict[str, int]) -> str:
    count = seen.get(key, 0) + 1
    seen[key] = count
    return key if count == 1 else f"{key}#{count}"


def _values_of(tag, attributes, named, stack, seen):
    found = []
    material = next((attrs.get("_materialName", "") for name, attrs in reversed(stack) if name == "Material"), "")
    if tag == "Light":
        unit = next((attrs.get("Name", "") for name, attrs in reversed(stack) if name == "Unit"), "")
        light = named.get("Name", "")
        for name, value, start, end in attributes:
            if name == "Name":
                continue
            found.append(XmlValue(_unique(f"light:{unit}.{light}.{name}", seen), tag, name, value,
                                  _kind(name, value), start, end, unit))
        return found
    if tag.startswith("MaterialParameter"):
        param = named.get("_name", "")
        for name, value, start, end in attributes:
            if name == "_value":
                found.append(XmlValue(_unique(f"material:{material}.{param}", seen), tag, name, value,
                                      _kind(name, value), start, end, material))
        return found
    if tag.startswith("ResourceReferencePath") and stack and stack[-1][0].startswith("MaterialParameter"):
        param = stack[-1][1].get("_name", "")
        for name, value, start, end in attributes:
            if name == "_path":
                found.append(XmlValue(_unique(f"texture:material:{material}.{param}", seen), tag, name, value,
                                      "path", start, end, material))
        return found
    for name, value, start, end in attributes:
        kind = _kind(name, value)
        if kind == "text":
            continue
        found.append(XmlValue(_unique(f"{tag}.{name}", seen), tag, name, value, kind, start, end, material))
    return found


def apply_xml_values(data: bytes, values: Mapping[str, object]) -> bytes:
    """Rewrite the named attribute values; every other byte stays as it was.

    A texture key takes a path. The result must parse, read back with each
    edited value as asked and every other value's text unchanged.
    """

    data = bytes(data)
    preset = read_xml_preset(data)
    if not values:
        return data
    replacements: list[tuple[int, int, bytes]] = []
    wanted: dict[str, str] = {}
    for key, value in values.items():
        item = preset.value(str(key))
        if item is None:
            raise ReflectXmlError(f"{key} is not a value this XML preset has.")
        if item.kind == "text":
            raise ReflectXmlError(f"{key} cannot be edited.")
        try:
            text = format_xml_value(item.kind, value, item.text)
        except (TypeError, ValueError) as exc:
            raise ReflectXmlError(f"{key}: {exc}") from exc
        if any(ch in text for ch in '"<>&'):
            raise ReflectXmlError(f"{key}: the value holds a character an attribute cannot.")
        wanted[item.key] = text
        if text != item.text:
            replacements.append((item.start, item.end, text.encode("ascii")))
    out = data
    for start, end, encoded in sorted(replacements, reverse=True):
        out = out[:start] + encoded + out[end:]
    after = read_xml_preset(out)
    if [item.key for item in after.values] != [item.key for item in preset.values]:
        raise ReflectXmlError("The edited XML preset does not read back with the same values.")
    for item in preset.values:
        now = after.value(item.key)
        expected = wanted.get(item.key, item.text)
        if now is None or now.text != expected:
            raise ReflectXmlError(f"{item.key} reads back as {now.text if now else None!r}, not {expected!r}.")
    return out


__all__ = [
    "ReflectXmlError",
    "XmlPreset",
    "XmlValue",
    "apply_xml_values",
    "format_xml_value",
    "parse_xml_value",
    "read_xml_preset",
]
