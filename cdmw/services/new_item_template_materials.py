"""Bake selected template surfaces for texture-driven glass, surface colour or glow."""

from dataclasses import fields
from collections import Counter, OrderedDict
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import hashlib
import re
import threading

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.new_item_planning import NewItemPlanError


_SKIN_SHADERS = frozenset({"SkinnedMeshSkin", "SkinnedMeshSkin_Ver2"})
_BAKE_CACHE_MAX_BYTES = 64 * 1024 * 1024
_BAKE_CACHE_MAX_ENTRIES = 16
_BAKE_CACHE = OrderedDict()
_BAKE_CACHE_LOCK = threading.Lock()


def bake_equipment_glass(text, choices, model_path, read_texture, *, on_log=None, stop_event=None):
    """Flatten supported layered equipment before the strict glass XML writer."""
    from cdmw.core.material_shader_controls import (BAKED_CONVERSION_SHADERS, equipment_glass_needs_bake, _parameter_rows,
                                                    validate_source, material_variant_blocks)
    from cdmw.core.pac_xml_standard_material import find_material_wrappers, wrapper_key
    from cdmw.domain.mesh.shader_controls import preview_factors

    variants = material_variant_blocks(text)
    if variants:
        textures = {}
        for match in reversed(variants):
            block = match.group()
            start, end = block.find('>') + 1, -len('</ModelProperty>')
            edited, baked = bake_equipment_glass(block[start:end], choices, model_path, read_texture,
                                                on_log=on_log, stop_event=stop_event)
            textures.update(baked)
            text = text[:match.start()] + block[:start] + edited + block[end:] + text[match.end():]
        return text, textures
    settings = {wrapper_key(name): controls for name, controls in choices}
    selected, absorption = [], {}
    wrappers = find_material_wrappers(text)
    counts = Counter(wrapper_key(row.submesh_name) for row in wrappers)
    for row in wrappers:
        name = wrapper_key(row.submesh_name)
        controls = settings.get(name)
        if controls is None:
            continue
        parameters = _parameter_rows(text[row.start:row.end])
        validate_source(row.shader, controls, parameters, allow_bake=True)
        if (controls.shader not in BAKED_CONVERSION_SHADERS or controls.force
                or not equipment_glass_needs_bake(row.shader, parameters)):
            continue
        if counts[name] > 1:
            raise ValueError(f"Ambiguous layered material binding: {row.submesh_name}")
        selected.append(row)
        authored = {key: element.get("_value", "") for key, element in parameters.items()}
        # Equipment glass is written by the baker itself; the layered glass and
        # net veil shaders take the baked plain material and are written after.
        absorption[name] = (tuple(preview_factors(controls, authored)[4:6])
                            if controls.shader == "SkinnedMeshTranslucent" else None)
    if not selected:
        return text, {}
    payloads = {}
    def payload(path):
        if path not in payloads:
            raise_if_cancelled(stop_event)
            payloads[path] = read_texture(path)
        return payloads[path]
    snapshot = SimpleNamespace(has_entry=lambda path: payload(path) is not None, payload=payload)
    model_path = model_path.replace("\\", "/").replace("/modelproperty/", "/model/", 1)
    if model_path.endswith(".pac_xml"):
        model_path = model_path[:-4]
    text, textures, _ = _bake_template_materials(snapshot, text, model_path, selected, absorption,
        purpose="translucency", on_log=on_log, on_progress=None, stop_event=stop_event)
    return text, textures


def _parts_by_colour(text, model_path):
    """Per material variant, the folded names of the parts with and without a colour texture."""
    from cdmw.core.archive_model_references import _parse_archive_model_sidecar_texture_bindings
    from cdmw.core.archive_model_texture_semantics import _is_placeholder_model_texture
    from cdmw.core.material_shader_controls import material_variant_fragments
    from cdmw.core.pac_xml_standard_material import find_material_wrappers, wrapper_key
    from cdmw.rendering.crimson_shader_registry import decode_crimson_texture_binding
    from cdmw.services.new_item_variants import xml_path

    for fragment in material_variant_fragments(text):
        names = {wrapper_key(row.submesh_name) for row in find_material_wrappers(fragment)}
        coloured = names & {
            wrapper_key(binding.submesh_name)
            for binding in _parse_archive_model_sidecar_texture_bindings(fragment, sidecar_path=xml_path(model_path))
            if not _is_placeholder_model_texture(binding.texture_path)
            and str(decode_crimson_texture_binding(
                shader_family=binding.shader_family, parameter_name=binding.parameter_name,
                source_path=binding.texture_path, sidecar_kind=binding.sidecar_kind,
                parameter_declared_by=binding.parameter_declared_by)["slot"]) == "base"}
        yield coloured, names - coloured


def parts_without_colour(text, model_path) -> frozenset:
    """Folded names of the parts that draw no colour texture in any material variant.

    Baking starts from the colour texture, so glass, surface colour and a glow the
    material does not have itself cannot be prepared for them."""

    coloured, bare = set(), set()
    for with_colour, without in _parts_by_colour(text, model_path):
        coloured |= with_colour
        bare |= without
    return frozenset(bare - coloured)


_SET_ASIDE = "#cdmw-as-shipped"


def set_aside_blank_variants(text, model_path, edited, glowing):
    """Keep the variants that leave an edited part blank out of the edits.

    A model file often repeats a part under an empty material in its other variants. Such
    a wrapper has no colour to bake from, and must not refuse the ones that have. It gets
    a name of its own until :func:`restore_blank_variants`; ``glowing`` parts are left in
    where the blank material can glow by itself."""
    from cdmw.core.material_shader_controls import edit_material_variants
    from cdmw.core.pac_xml_emission import can_glow
    from cdmw.core.pac_xml_standard_material import rename_wrappers, wrapper_key

    variants = tuple(_parts_by_colour(text, model_path))
    coloured = set().union(*(with_colour for with_colour, _ in variants))
    remaining = [without & coloured for _, without in variants]
    aside = []

    def edit(fragment):
        blank = remaining.pop()  # variants are edited last to first

        def rename(row):
            name = wrapper_key(row.submesh_name)
            if name not in blank or not (name in edited or (name in glowing and not can_glow(row))):
                return None
            aside.append(row.submesh_name)
            return row.submesh_name + _SET_ASIDE

        return rename_wrappers(fragment, rename), None

    text, _ = edit_material_variants(text, edit)
    return text, tuple(f"{name}: a material variant without a colour texture keeps the look the game gives it."
                       for name in dict.fromkeys(reversed(aside)))


def restore_blank_variants(text):
    return text.replace(_SET_ASIDE, "")


def bake_template_translucency(snapshot, text, model_path, settings, *, skip_absent=False, on_log=None, on_progress=None, stop_event=None):
    from cdmw.core.archive_model_texture_semantics import _is_placeholder_model_texture
    from cdmw.core.material_shader_controls import edit_material_variants
    from cdmw.core.pac_xml_standard_material import find_material_wrappers, wrapper_key

    settings = {wrapper_key(name): value for name, value in settings.items()}

    def bake(fragment):
        selected = [row for row in find_material_wrappers(fragment)
                    if wrapper_key(row.submesh_name) in settings and (
                        not row.textures.get("_baseColorTexture")
                        or _is_placeholder_model_texture(row.textures["_baseColorTexture"]))]
        counts = Counter(wrapper_key(row.submesh_name) for row in selected)
        for row in selected:
            if counts[wrapper_key(row.submesh_name)] > 1:
                raise NewItemPlanError(f"Ambiguous layered material binding: {row.submesh_name}")
        fragment, textures, notes = _bake_template_materials(snapshot, fragment, model_path, selected, settings,
            purpose="translucency", skip_absent=skip_absent, on_log=on_log, on_progress=on_progress, stop_event=stop_event)
        return fragment, (textures, notes)

    # Each variant bakes from its own bindings; one name must not take another variant's maps.
    text, results = edit_material_variants(text, bake)
    textures = {path: data for files, _ in results for path, data in files.items()}
    return text, textures, tuple(dict.fromkeys(note for _, notes in results for note in notes))


def bake_template_surface(snapshot, text, model_path, part_names, *, on_log=None, on_progress=None, stop_event=None):
    """Flatten layered template parts to Plain PBR before applying surface colour/reflection edits."""
    from cdmw.core.archive_model_texture_semantics import _is_placeholder_model_texture
    from cdmw.core.material_shader_controls import edit_material_variants
    from cdmw.core.pac_xml_standard_material import find_material_wrappers, wrapper_key

    wanted = {wrapper_key(name) for name in part_names}

    def bake(fragment):
        selected = [row for row in find_material_wrappers(fragment)
                    if wrapper_key(row.submesh_name) in wanted and (
                        row.shader not in {"SkinnedMeshStandard", "SkinnedMeshEmissive", "SkinnedMeshTranslucent"}
                        or not row.textures.get("_baseColorTexture")
                        or _is_placeholder_model_texture(row.textures["_baseColorTexture"]))]
        counts = Counter(wrapper_key(row.submesh_name) for row in selected)
        for row in selected:
            if counts[wrapper_key(row.submesh_name)] > 1:
                raise NewItemPlanError(f"Ambiguous layered material binding: {row.submesh_name}")
        fragment, textures, notes = _bake_template_materials(snapshot, fragment, model_path, selected, {},
            purpose="surface", skip_absent=True, on_log=on_log, on_progress=on_progress, stop_event=stop_event)
        return fragment, (textures, notes)

    text, results = edit_material_variants(text, bake)
    textures = {path: data for files, _ in results for path, data in files.items()}
    return text, textures, tuple(dict.fromkeys(note for _, notes in results for note in notes))


def bake_template_skin_glow(snapshot, text, model_path, settings, *, on_log=None, on_progress=None, stop_event=None):
    """Convert skin's diffuse/normal/surface inputs before using equipment emission."""

    return _bake_for_glow(snapshot, text, model_path, settings,
                          lambda row: row.shader in _SKIN_SHADERS, on_log=on_log, on_progress=on_progress, stop_event=stop_event)


def bake_template_glow(snapshot, text, model_path, settings, *, on_log=None, on_progress=None, stop_event=None):
    """Convert skin, cloth, hair and any other material that has no emission of its own."""
    from cdmw.core.pac_xml_emission import can_glow

    return _bake_for_glow(snapshot, text, model_path, settings, lambda row: not can_glow(row), skip_absent=True,
                          on_log=on_log, on_progress=on_progress, stop_event=stop_event)


def _bake_for_glow(snapshot, text, model_path, settings, wanted, *, skip_absent=False, on_log=None, on_progress=None, stop_event=None):
    from cdmw.core.material_shader_controls import edit_material_variants
    from cdmw.core.pac_xml_standard_material import find_material_wrappers, wrapper_key

    settings = {wrapper_key(name): value for name, value in settings.items()}

    def bake(fragment):
        selected = [row for row in find_material_wrappers(fragment)
                    if wrapper_key(row.submesh_name) in settings and wanted(row)]
        fragment, textures, notes = _bake_template_materials(snapshot, fragment, model_path, selected, {}, purpose="glow",
            skip_absent=skip_absent, on_log=on_log, on_progress=on_progress, stop_event=stop_event)
        return fragment, (textures, notes)

    text, results = edit_material_variants(text, bake)
    textures = {path: data for files, _ in results for path, data in files.items()}
    return text, textures, tuple(dict.fromkeys(note for _, notes in results for note in notes))


def _bake_template_materials(snapshot, text, model_path, selected, settings, *, purpose, skip_absent=False,
                              on_log=None, on_progress=None, stop_event=None):
    from cdmw.core.archive_model_references import _parse_archive_model_sidecar_texture_bindings
    from cdmw.core.archive_model_texture_semantics import _is_placeholder_model_texture
    from cdmw.core.pac_xml_standard_material import PlainMaterial, rewrite_materials, wrapper_key
    from cdmw.core.texture_native import native_texture_backend_identity
    from cdmw.services.new_item_variants import xml_path

    if not selected:
        return text, {}, ()
    # Resolve the source shader's declared colour and surface inputs before
    # writing texture-driven material parameters, including skin's nonmetal maps.
    bindings = _parse_archive_model_sidecar_texture_bindings(text, sidecar_path=xml_path(model_path))
    replacements, side, notes = {}, {}, []
    source_hash = hashlib.sha256(text.encode("utf-8")).digest()
    backend = native_texture_backend_identity()
    payloads = {}
    suffix = "glass" if purpose == "translucency" else "surface" if purpose == "surface" else "glow"
    with TemporaryDirectory(prefix=f"cdmw_template_{suffix}_") as temp:
        root = Path(temp)
        for index, row in enumerate(selected):
            raise_if_cancelled(stop_event)
            def report(message):
                detail = f"Material {index + 1}/{len(selected)}: {row.submesh_name}. {message}"
                if on_log is not None:
                    on_log(detail)
                if on_progress is not None:
                    on_progress(index, len(selected), detail)

            report("Reading source textures...")
            material_bindings = tuple(binding for binding in bindings
                if wrapper_key(binding.submesh_name) == wrapper_key(row.submesh_name)
                and not _is_placeholder_model_texture(binding.texture_path))
            if skip_absent:
                # Some shipped materials name a texture the game does not have, and it draws without it.
                absent = tuple(dict.fromkeys(binding.texture_path for binding in material_bindings
                                             if not snapshot.has_entry(binding.texture_path)))
                material_bindings = tuple(binding for binding in material_bindings if binding.texture_path not in absent)
                notes.extend(f"{row.submesh_name}: the game does not have {path}; the {purpose} was prepared without it."
                             for path in absent)
            fingerprints = []
            for path in dict.fromkeys(binding.texture_path for binding in material_bindings):
                raise_if_cancelled(stop_event)
                if path not in payloads:
                    if not snapshot.has_entry(path):
                        raise NewItemPlanError(f"{row.submesh_name}: cannot prepare {purpose}; missing texture {path}.")
                    # Read even on cache hits so the snapshot tracks current provenance.
                    payloads[path] = bytes(snapshot.payload(path))
                fingerprints.append((path, hashlib.sha256(payloads[path]).digest()))
            # Absorption values affect XML, not the baked pixels. Keep them out
            # of the key; all authored XML, DDS bytes and the encoder are included.
            key = (model_path, row.submesh_name, source_hash, tuple(fingerprints), backend)
            report("Checking prepared textures...")
            while not _BAKE_CACHE_LOCK.acquire(timeout=0.05):
                raise_if_cancelled(stop_event)
            try:
                raise_if_cancelled(stop_event)
                if key in _BAKE_CACHE:
                    maps = _BAKE_CACHE[key]
                    _BAKE_CACHE.move_to_end(key)
                    report("Reusing prepared textures.")
                else:
                    maps = _bake_material_maps(row, material_bindings, payloads, model_path,
                        root / str(index), index, report, stop_event)
                    raise_if_cancelled(stop_event)
                    size = sum(map(len, maps.values()))
                    if size <= _BAKE_CACHE_MAX_BYTES:
                        while _BAKE_CACHE and (len(_BAKE_CACHE) >= _BAKE_CACHE_MAX_ENTRIES
                                or sum(len(data) for entry in _BAKE_CACHE.values() for data in entry.values()) + size > _BAKE_CACHE_MAX_BYTES):
                            _BAKE_CACHE.popitem(last=False)
                        _BAKE_CACHE[key] = maps
            finally:
                _BAKE_CACHE_LOCK.release()
            raise_if_cancelled(stop_event)
            identity = hashlib.sha256(wrapper_key(row.submesh_name).encode() + source_hash).hexdigest()[:12]
            normalized_model = re.sub(
                r"/modelproperty/|/model/",
                "/texture/",
                model_path.replace("\\", "/"),
                count=1,
                flags=re.IGNORECASE,
            )
            stem = str(PurePosixPath(normalized_model).with_suffix(""))
            paths = {}
            for role, data in maps.items():
                path = f"{stem}_cdmw_{suffix}_{identity}_{role}.dds"
                side[path] = data
                paths[role] = path
            replacements[row.submesh_name] = PlainMaterial(**paths,
                emissive_texture=(row.textures.get("_emissiveIntensityTexture", "")
                    or (row.textures.get("_emissiveProgressTexture", "") if purpose == "glow" else "")),
                emissive_color=row.value("_emissiveColor") or "#FFFFFFFF",
                emissive_intensity=float(row.value("_emissiveIntensity") or 1.0),
                render_flag=int(row.value("_renderSettingFlag")) if row.value("_renderSettingFlag") else None,
                translucency=settings.get(wrapper_key(row.submesh_name)))
            notes.append(f"{row.submesh_name}: layered template colours and surface maps baked for {purpose} (up to 2048px); dye colours are fixed in the baked textures.")
            if purpose == "glow" and row.shader not in _SKIN_SHADERS:
                notes.append(f"{row.submesh_name}: glow uses an Emissive material; what only the original {row.shader} "
                             "material does, such as cloth sheen or fur, is not retained.")
            elif purpose == "glow":
                notes.append(f"{row.submesh_name}: skin glow uses an Emissive material; skin-specific subsurface lighting and dynamic skin effects are not retained.")
            detail = f"Prepared materials: {index + 1}/{len(selected)}."
            if on_log is not None:
                on_log(detail)
            if on_progress is not None:
                on_progress(index + 1, len(selected), detail)
    return rewrite_materials(text, replacements).text, side, tuple(notes)


def _bake_material_maps(row, bindings, payloads, model_path, output, index, report, stop_event):
    from cdmw.core.texture_native import ensure_directxtex_dds_preview_pngs
    from cdmw.models import PreviewMaterialTextureInput
    from cdmw.rendering.crimson_shader_registry import decode_crimson_texture_binding
    from cdmw.rendering.material_combiner import MaterialPreviewCombinerSettings, combine_preview_material

    output.mkdir()
    sources, jobs, inputs = {}, {}, []
    input_fields = {field.name for field in fields(PreviewMaterialTextureInput)}
    for binding in bindings:
        raise_if_cancelled(stop_event)
        path = binding.texture_path
        decode = decode_crimson_texture_binding(shader_family=binding.shader_family,
            parameter_name=binding.parameter_name, source_path=path,
            sidecar_kind=binding.sidecar_kind, parameter_declared_by=binding.parameter_declared_by)
        slot = str(decode["slot"])
        if path not in sources:
            source = output / f"source_{len(sources)}.dds"
            source.write_bytes(payloads[path])
            sources[path] = source
        source = sources[path]
        jobs[str(source)] = {"dds_path": str(source), "max_dimension": 2048,
            "normal_space": "directx",
            "slot_kind": slot if slot in {"base", "normal", "height", "emissive"} else "material"}
        values = {name: getattr(binding, name) for name in input_fields if hasattr(binding, name)}
        inputs.append(PreviewMaterialTextureInput(**values, slot_kind=slot,
            source_texture_path=path, source_dds_path=str(source), texture_name=PurePosixPath(path).name,
            semantic_type=slot, semantic_subtype=str(decode.get("semantic_subtype", "")), visualized=True))
    report("Decoding source textures...")
    decoded = ensure_directxtex_dds_preview_pngs(tuple(jobs.values()), on_log=report, stop_event=stop_event)
    for item in inputs:
        preview = decoded.get(item.source_dds_path)
        if preview is None:
            raise NewItemPlanError(f"{row.submesh_name}: cannot decode material texture {item.source_texture_path}.")
        item.preview_texture_path = str(preview)
    report("Combining material layers...")
    combined = combine_preview_material(SimpleNamespace(material_name=row.submesh_name,
        source_path=model_path, material_texture_inputs=tuple(inputs), tangents_usable=True,
        texture_flip_vertical=False, alpha_mode="blend"), output, index,
        settings=MaterialPreviewCombinerSettings(support_map_max_dimension=2048,
            preserve_texture_orientation=True,
            bake_layered_base=row.shader in {"SkinnedMeshStandard_Ver2", "SkinnedMeshEmissive_Ver2"},
            requested_output_channels=frozenset({"base", "normal", "roughness", "metalness", "legacy_material"})),
        cancelled=stop_event.is_set if stop_event is not None else None)
    if not combined.base_source:
        raise NewItemPlanError(f"{row.submesh_name}: this part has no colour texture of its own, so its look cannot be changed. "
                               "Leave this part as it is, or import a model.")
    maps = {}
    if any(item.binding_disposition == "layer_material_response" for item in inputs) and not combined.legacy_material_source:
        if any(note.startswith("material layer mask unreadable") for note in combined.notes):
            raise NewItemPlanError(f"{row.submesh_name}: the layered surface maps could not be prepared; check the material's detail masks.")
        # Every layer's mask is blank on this part, so no layer says how rough it is.
        from cdmw.rendering.crimson_shader_registry import PREVIEW_DEFAULT_METALNESS, PREVIEW_DEFAULT_ROUGHNESS
        from cdmw.services.new_item_materials import encode_sp_from_factors
        maps["material"] = encode_sp_from_factors(PREVIEW_DEFAULT_ROUGHNESS, PREVIEW_DEFAULT_METALNESS, on_log=report)
    for role, source in (("base", combined.base_source), ("normal", combined.normal_source),
                         ("material", combined.legacy_material_source)):
        if source:
            if role == "base":
                report("Compressing colour texture...")
            elif role == "normal":
                report("Compressing normal map...")
            else:
                report("Compressing surface map...")
            maps[role] = _encode_baked_map(source, output / f"{role}.png", role,
                material=row.submesh_name, on_log=report, stop_event=stop_event)
    return maps


def _encode_baked_map(source, png, role, *, material, stop_event, on_log=None):
    from PIL import Image, ImageOps
    from PySide6.QtCore import QUrl
    from cdmw.core.texture_native import encode_dds_with_directxtex
    from cdmw.domain.textures.output import material_dds_size, max_mips_for_size

    raise_if_cancelled(stop_event)
    with Image.open(QUrl(source).toLocalFile() or source) as image:
        pixels = image.convert("RGBA" if role == "base" else "RGB")
    if role == "normal":
        # The preview combiner emits OpenGL normals; the game consumes DirectX.
        red, green, blue = pixels.split()
        pixels = Image.merge("RGB", (red, ImageOps.invert(green), blue))
    elif role == "material":
        _, green, blue = pixels.split()
        pixels = Image.merge("RGB", (Image.new("L", pixels.size, 255), green, blue))
    pixels.save(png)
    dds = png.with_suffix(".dds")
    dds_format = {"base": "BC7_UNORM", "normal": "BC5_UNORM", "material": "BC1_UNORM"}[role]
    width, height = material_dds_size(*pixels.size, dds_format)
    report = encode_dds_with_directxtex(png, dds, dds_format=dds_format,
        width=width, height=height, mip_count=max_mips_for_size(width, height),
        source_color_policy="ignore_srgb_metadata", on_log=on_log, stop_event=stop_event)
    raise_if_cancelled(stop_event)
    if not report or not dds.is_file() or not dds.stat().st_size:
        raise NewItemPlanError(f"{material}: could not encode the {role} texture.")
    return dds.read_bytes()
