"""Native `.pac_xml` / `.pami` material block transplant for Existing Game Materials.

Transplants real Crimson Desert `<Material Name="_resourceMaterial" ...>...</Material>`
shader/texture/mask/dye graphs from donor game `.pac_xml` sidecars into a target
replacement `.pac_xml`, keeping target submesh wrapper bindings and untouched wrappers
intact.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Mapping
from xml.sax.saxutils import escape

from cdmw.core.item_dye_material import has_dye_wiring
from cdmw.core.material_shader_controls import edit_material_variants
from cdmw.core.pac_xml_standard_material import (
    _MATERIAL_RE,
    _WRAPPER_RE,
    MaterialWrapper,
    find_material_wrappers,
    wrapper_key,
)

_SUBMESH_ATTR_RE = re.compile(r'(_subMeshName=")([^"]*)(")')
_INDEX_ATTR_RE = re.compile(r'\bIndex="(\d+)"')
_XML_DECLARATION_RE = re.compile(r"^\s*<\?xml\b[^>]*\?>", re.IGNORECASE)


def _validate_transplanted_xml(text: str) -> None:
    normalized = str(text).lstrip("\ufeff")
    normalized = _XML_DECLARATION_RE.sub("", normalized, count=1)
    try:
        root = ET.fromstring(f"<PacXmlTransplantRoot>{normalized}</PacXmlTransplantRoot>")
    except ET.ParseError as exc:
        raise ValueError(f"Transplanted .pac_xml failed XML validation: {exc}") from exc
    if not len(root):
        raise ValueError("Transplanted .pac_xml failed XML validation: document contains no XML elements.")


@dataclass(frozen=True, slots=True)
class PacXmlMaterialInfo:
    """Summary of one `<SkinnedMeshMaterialWrapper>` material inside a `.pac_xml`."""

    wrapper_name: str
    shader: str
    has_dye_wiring: bool
    texture_paths: tuple[str, ...]
    dye_slot_hint: str = ""


def extract_donor_texture_paths(wrapper: MaterialWrapper) -> tuple[str, ...]:
    """Return sorted unique normalized game-relative texture paths referenced by `wrapper`."""

    paths: list[str] = []
    seen: set[str] = set()
    for raw in wrapper.textures.values():
        norm = str(raw or "").strip().replace("\\", "/").lstrip("/").lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        paths.append(norm)
    return tuple(paths)


def list_pac_xml_materials(xml_text: str) -> tuple[PacXmlMaterialInfo, ...]:
    """List distinct submesh material wrappers declared in a `.pac_xml` / `.pami` file."""

    out: list[PacXmlMaterialInfo] = []
    seen: set[str] = set()
    for wrapper in find_material_wrappers(xml_text):
        key = wrapper_key(wrapper.submesh_name)
        if not key or key in seen:
            continue
        seen.add(key)
        dyeable = has_dye_wiring(wrapper)
        hint = "Ver2 dye mask/channel wired" if dyeable else "No dye channel wiring"
        out.append(
            PacXmlMaterialInfo(
                wrapper_name=wrapper.submesh_name,
                shader=wrapper.shader,
                has_dye_wiring=dyeable,
                texture_paths=extract_donor_texture_paths(wrapper),
                dye_slot_hint=hint,
            )
        )
    return tuple(out)


def _newline_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _reindent_block(block: str, *, from_indent: str, to_indent: str, newline: str) -> str:
    lines = block.splitlines()
    adjusted: list[str] = []
    for line in lines:
        if from_indent and line.startswith(from_indent):
            rest = line[len(from_indent):]
        else:
            rest = line.lstrip(" \t") if line.strip() else ""
        adjusted.append(f"{to_indent}{rest}" if rest else "")
    return newline.join(adjusted)


def _find_donor_wrapper(donor_xml_text: str, donor_wrapper_name: str) -> tuple[MaterialWrapper, str, str]:
    wanted_exact = str(donor_wrapper_name or "").strip()
    wanted_key = wrapper_key(wanted_exact)
    wrappers = find_material_wrappers(donor_xml_text)
    matched: MaterialWrapper | None = None
    for candidate in wrappers:
        if candidate.submesh_name == wanted_exact:
            matched = candidate
            break
        if matched is None and wrapper_key(candidate.submesh_name) == wanted_key:
            matched = candidate
    if matched is None:
        raise ValueError(
            f"Donor material wrapper {donor_wrapper_name!r} was not found in the selected .pac_xml."
        )
    full_wrapper_xml = ""
    full_wrapper_indent = ""
    fallback_full_xml = ""
    fallback_indent = ""
    for w_match in _WRAPPER_RE.finditer(donor_xml_text):
        attrs = w_match.group("attrs")
        attr_match = _SUBMESH_ATTR_RE.search(attrs)
        attr_name = attr_match.group(2).strip() if attr_match is not None else ""
        if not attr_name:
            continue
        line_start = donor_xml_text.rfind("\n", 0, w_match.start()) + 1
        raw_indent = donor_xml_text[line_start : w_match.start()]
        wrapper_indent = raw_indent if (raw_indent and not raw_indent.strip()) else ""
        if attr_name == wanted_exact:
            if _MATERIAL_RE.search(w_match.group("body")) is not None:
                full_wrapper_xml = w_match.group(0)
                full_wrapper_indent = wrapper_indent
                break
        elif not fallback_full_xml and wrapper_key(attr_name) == wanted_key:
            if _MATERIAL_RE.search(w_match.group("body")) is not None:
                fallback_full_xml = w_match.group(0)
                fallback_indent = wrapper_indent
    if not full_wrapper_xml:
        full_wrapper_xml = fallback_full_xml
        full_wrapper_indent = fallback_indent
    return matched, full_wrapper_xml, full_wrapper_indent


def _clone_missing_wrapper(donor_full_xml: str, target_wrapper_name: str, newline: str) -> str:
    if not donor_full_xml:
        raise ValueError(f"Cannot synthesize missing wrapper block for {target_wrapper_name!r}.")
    escaped_name = escape(str(target_wrapper_name), {'"': "&quot;"})
    replaced, count = _SUBMESH_ATTR_RE.subn(
        lambda match: f"{match.group(1)}{escaped_name}{match.group(3)}",
        donor_full_xml,
        count=1,
    )
    if count != 1:
        raise ValueError(f"Donor wrapper attributes could not be retargeted to {target_wrapper_name!r}.")
    return newline.join(replaced.splitlines())


def transplant_pac_xml_materials(
    target_xml_text: str,
    transplants: Mapping[str, tuple[str, str]],
    *,
    allow_append: bool = True,
) -> str:
    """Replace named target `<Material>` blocks with exact donor `<Material>` blocks.

    `transplants` maps `target_wrapper_name -> (donor_xml_text, donor_wrapper_name)`.
    Untouched wrappers, target `_subMeshName` bindings, comments, indentation, and
    line endings are preserved.
    """

    if not target_xml_text.strip():
        raise ValueError("Target .pac_xml text is empty.")
    if not transplants:
        return target_xml_text

    donor_by_key: dict[str, tuple[str, MaterialWrapper, str, str, str]] = {}
    for target_name, pair in transplants.items():
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError(f"Invalid material transplant specification for {target_name!r}.")
        donor_xml, donor_wrapper_name = str(pair[0] or ""), str(pair[1] or "")
        donor_wrapper, donor_full_xml, donor_wrapper_indent = _find_donor_wrapper(donor_xml, donor_wrapper_name)
        key = wrapper_key(target_name)
        if not key:
            raise ValueError("Target wrapper name cannot be empty.")
        donor_by_key[key] = (
            str(target_name),
            donor_wrapper,
            donor_xml[donor_wrapper.start : donor_wrapper.end],
            donor_full_xml,
            donor_wrapper_indent,
        )

    newline = _newline_of(target_xml_text)
    replaced_keys: set[str] = set()

    def _edit_variant(fragment: str) -> tuple[str, None]:
        wrappers = find_material_wrappers(fragment)
        out = fragment
        for wrapper in reversed(wrappers):
            key = wrapper_key(wrapper.submesh_name)
            spec = donor_by_key.get(key)
            if spec is None:
                continue
            _orig_target, donor_wrapper, donor_block, _full_xml, _donor_indent = spec
            reindented = _reindent_block(
                donor_block,
                from_indent=donor_wrapper.indent,
                to_indent=wrapper.indent,
                newline=newline,
            )
            out = out[: wrapper.start] + reindented + out[wrapper.end :]
            replaced_keys.add(key)
        return out, None

    result_text, _ = edit_material_variants(target_xml_text, _edit_variant)

    missing_keys = [k for k in donor_by_key if k not in replaced_keys]
    if missing_keys:
        if not allow_append:
            missing_names = ", ".join(donor_by_key[k][0] for k in missing_keys)
            raise ValueError(
                f"Target .pac_xml does not define wrapper(s): {missing_names}."
            )
        matches = list(_WRAPPER_RE.finditer(result_text))
        if not matches:
            raise ValueError(
                "Target .pac_xml contains no <SkinnedMeshMaterialWrapper> blocks to transplant into."
            )
        last_match = matches[-1]
        insert_pos = last_match.end()
        line_start = result_text.rfind("\n", 0, last_match.start()) + 1
        wrapper_indent = result_text[line_start : last_match.start()]
        if wrapper_indent and not wrapper_indent.strip():
            indent_prefix = wrapper_indent
        else:
            indent_prefix = ""
        additions: list[str] = []
        for key in missing_keys:
            orig_target, _donor_wrapper, _donor_block, full_xml, donor_wrapper_indent = donor_by_key[key]
            cloned = _clone_missing_wrapper(full_xml, orig_target, newline)
            additions.append(
                _reindent_block(
                    cloned,
                    from_indent=donor_wrapper_indent,
                    to_indent=indent_prefix,
                    newline=newline,
                )
            )
        result_text = result_text[:insert_pos] + newline + newline.join(additions) + result_text[insert_pos:]

    _validate_transplanted_xml(result_text)

    return result_text


def assess_slot_dye_compatibility(
    target_mesh_path: str,
    donor_shader: str,
    donor_has_dye_wiring: bool,
    *,
    prefab_dye_info: object = None,
) -> tuple[str, str]:
    """Assess whether a transplanted material carries shader/slot dye compatibility."""

    shader = str(donor_shader or "").strip()
    if not donor_has_dye_wiring:
        return (
            "dye_limited",
            f"Donor shader ({shader or 'standard'}) has no Ver2 dye mask/channel wiring; textures will match the donor asset, but in-game dyeing may not apply.",
        )
    if prefab_dye_info is not None:
        can_dye = bool(getattr(prefab_dye_info, "dyeable", True))
        if not can_dye:
            return (
                "dye_limited",
                f"Target slot {target_mesh_path or 'mesh'} prefab dye table does not list active dye channels for this material.",
            )
    return (
        "dyeable",
        f"Layered {shader or 'Ver2'} shader carries dye mask/channel wiring (verify final dye response in-game).",
    )


__all__ = [
    "PacXmlMaterialInfo",
    "assess_slot_dye_compatibility",
    "extract_donor_texture_paths",
    "list_pac_xml_materials",
    "transplant_pac_xml_materials",
]
