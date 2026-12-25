"""Exact material/submesh dye wiring, preserving shipped shader parameter blocks."""
import re
from cdmw.core.pac_xml_standard_material import find_material_wrappers

_PROPERTY = re.compile(r'<ModelProperty\b[^>]*\bIndex="(\d+)"[^>]*>(.*?)</ModelProperty>', re.S)
_TEXTURE = re.compile(r'(<ResourceReferencePath_ITexture\b[^>]*\b_path=")[^"]*(")')


def material_dye_bindings(raw):
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    result = {}
    for match in _PROPERTY.finditer(text):
        index = int(match.group(1))
        for wrapper in find_material_wrappers(match.group(2)):
            key = index, wrapper.submesh_name
            if key in result:
                raise ValueError("Duplicate material binding in a model property")
            result[key] = wrapper
    if not result:
        raise ValueError("The material's model-property boundaries are unsupported")
    return result


def has_dye_wiring(wrapper):
    return (any(parameter.name.startswith("_dyeing") for parameter in wrapper.parameters)
            and bool(wrapper.textures.get("_colorBlendingMaskTexture") or wrapper.textures.get("_maskTexture")))


def undyed_parts(raw):
    """The parts no look of this material document gives dye wiring."""

    bindings = material_dye_bindings(raw)
    return {name for _index, name in bindings} - {
        name for (_index, name), wrapper in bindings.items() if has_dye_wiring(wrapper)}


def copy_dye_materials(target, source, assignments, mask_paths, *, preserve_materials=False):
    """Copy only explicit donor materials at the same exact property indices.

Unedited mappings retain the donor's material and flags. Preserved appearance
edits keep compatible same-part dye wiring. An RGB mask changes only its proven
texture parameter, never an inferred or fuzzy material binding.

A shipped model can leave a dyed part without dye wiring in one of its looks (the
broken look of a shield) or in all of them (some pistols). The part keeps its material
there, as the game ships it; only another part's mapping needs a donor that is wired.
"""
    from cdmw.domain.pac_xml_editor import decode_pac_xml_payload, encode_pac_xml_text

    source_text = source.decode("utf-8-sig")
    target_text, target_format = decode_pac_xml_payload(target)
    source_properties = {int(match.group(1)): match.group(2) for match in _PROPERTY.finditer(source_text)}
    selected = {entry.target_submesh:entry for entry in assignments}
    undyed = undyed_parts(source_text)
    for entry in assignments:
        if entry.source_submesh in undyed and (entry.source_submesh != entry.target_submesh
                                              or mask_paths.get(entry.target_submesh)):
            raise ValueError(f"{entry.source_submesh} has no dye material in this template, so {entry.target_submesh} "
                             "cannot take its dyes. Choose another source part.")
    seen, dyed = set(), set()
    edits = []
    for match in _PROPERTY.finditer(target_text):
        property_index = int(match.group(1))
        source_property = source_properties.get(property_index)
        donors = {w.submesh_name:w for w in find_material_wrappers(source_property or "")}
        for wrapper in find_material_wrappers(match.group(2)):
            entry = selected.get(wrapper.submesh_name)
            if entry is None:
                continue
            donor = donors.get(entry.source_submesh)
            if donor is None or not has_dye_wiring(donor):
                seen.add(entry.target_submesh)
                continue
            material = source_property[donor.start:donor.end]
            original = donors.get(wrapper.submesh_name)
            original_material = source_property[original.start:original.end] if original is not None else None
            current_material = match.group(2)[wrapper.start:wrapper.end]
            if preserve_materials and current_material != original_material:
                # A same-part mapping can retain proven dye wiring after compatible
                # edits (for example Standard_Ver2 -> Emissive_Ver2). Grafting a
                # different donor or a layered dye block onto Plain PBR glass would
                # silently replace those edits or invent unsupported shader inputs.
                compatible = (wrapper.shader.replace("SkinnedMeshEmissive", "SkinnedMeshStandard")
                              == donor.shader.replace("SkinnedMeshEmissive", "SkinnedMeshStandard"))
                if entry.source_submesh != wrapper.submesh_name or not has_dye_wiring(wrapper) or not compatible:
                    raise ValueError(f"{wrapper.submesh_name}: this dye mapping would replace the edited material. "
                                     "Remove its dye mapping or restore its appearance edits.")
                material = current_material
            mask = mask_paths.get(entry.target_submesh)
            if mask:
                name = "_colorBlendingMaskTexture" if "_colorBlendingMaskTexture" in donor.textures else "_maskTexture"
                pattern = re.compile(r'(<MaterialParameterTexture\b[^>]*\bStringItemID="'+re.escape(name)+r'"[^>]*>)(.*?)(</MaterialParameterTexture>)',re.S)
                def replace_texture(m):
                    inner,count = _TEXTURE.subn(lambda value:value.group(1)+mask+value.group(2),m.group(2))
                    if count != 1:
                        raise ValueError("The dye mask parameter has an ambiguous resource binding")
                    return m.group(1)+inner+m.group(3)
                material,count = pattern.subn(replace_texture,material)
                if count != 1:
                    raise ValueError("The dye mask parameter is missing or repeated")
            edits.append((match.start(2)+wrapper.start,match.start(2)+wrapper.end,material))
            seen.add(entry.target_submesh)
            dyed.add(entry.target_submesh)
    if seen != set(selected):
        raise ValueError("Every dye assignment must name an exact target material submesh")
    for name in sorted(seen - dyed):
        if selected[name].source_submesh not in undyed:
            raise ValueError(f"{selected[name].source_submesh} has no dye material that fits {name}. Choose another source part.")
    for start,end,text in sorted(edits,reverse=True):
        target_text = target_text[:start]+text+target_text[end:]
    result = encode_pac_xml_text(target_text, target_format)
    material_dye_bindings(result)
    return result
