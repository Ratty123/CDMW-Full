"""Preview and native material binding bridges for the .NET renderer."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import PurePosixPath, PureWindowsPath

from cdmw.models import PreviewMaterialParameterInput, PreviewMaterialTextureInput
from cdmw.rendering.crimson_shader_registry import decode_crimson_texture_binding
from cdmw.services.mesh_dotnet_material_channels import _color3


_DOTNET_PREVIEW_MATERIAL_ATTRS = (
    "preview_color",
    "preview_texture_path",
    "preview_texture_dds_path",
    "preview_normal_texture_path",
    "preview_normal_texture_dds_path",
    "preview_normal_texture_name",
    "preview_normal_texture_strength",
    "preview_normal_texture_space",
    "preview_normal_y_policy",
    "preview_material_texture_path",
    "preview_material_texture_dds_path",
    "preview_material_texture_name",
    "preview_material_texture_type",
    "preview_material_texture_subtype",
    "preview_material_texture_packed_channels",
    "preview_height_texture_path",
    "preview_height_texture_dds_path",
    "preview_height_texture_name",
    "preview_emissive_texture_path",
    "preview_emissive_texture_dds_path",
    "preview_emissive_texture_name",
    "preview_base_texture_default_path",
    "preview_base_texture_default_name",
    "preview_normal_texture_default_path",
    "preview_normal_texture_default_name",
    "preview_normal_texture_default_strength",
    "preview_material_texture_default_path",
    "preview_material_texture_default_name",
    "preview_material_texture_default_type",
    "preview_material_texture_default_subtype",
    "preview_material_texture_default_packed_channels",
    "preview_height_texture_default_path",
    "preview_height_texture_default_name",
    "preview_emissive_texture_default_path",
    "preview_emissive_texture_default_name",
    "preview_texture_flip_vertical",
    "preview_base_texture_source",
    "preview_base_texture_quality",
    "preview_sidecar_material_primitive",
    "preview_sidecar_shader_family",
    "preview_texture_brightness",
    "preview_texture_contrast",
    "preview_texture_saturation",
    "preview_texture_gamma",
    "preview_texture_tint",
    "preview_texture_uv_scale",
    "preview_material_texture_inputs",
    "preview_material_parameters",
    "preview_native_material_overrides",
    "preview_alpha_mode",
    "preview_double_sided",
    "preview_vertex_color_mean",
    "preview_vertex_alpha_mean",
    "preview_vertex_alpha_min",
    "preview_vertex_color_count",
    "preview_role",
    "preview_source_asset_path",
    "preview_pac_material_owner_slot_index",
    "texture_wrap_repeat",
    "cdmw_material_authority_profile",
    "material_authority_profile",
    "complete_swap_material_profile",
)

_DOTNET_NATIVE_MATERIAL_OVERRIDE_KEYS = frozenset(
    {
        "base_tint_only_fallback",
        "base_tint_strength",
        "emissive_color",
        "emissive_color_authoritative",
        "glow_surface_color",
        "emissive_intensity",
        "emissive_scalar_mask",
        "height_amount",
        "height_scale",
        "material_category",
        "material_category_confidence",
        "material_category_reason",
        "material_layers",
        "material_response_disposition",
        "material_response_promoted",
        "metalness",
        "native_base_quality",
        "native_material_hints",
        "normal_strength",
        "opacity",
        "translucency",
        "translucency_surface",
        "emission_animation",
        "emission_reveal", "shader_controls",
        "primary_material_layer",
        "roughness",
        "roughness_hint_present",
        "specular",
        "specular_hint_present",
        "metalness_hint_present",
        "surface_profile",
    }
)

_DOTNET_LAYER_ONLY_MATERIAL_ROLES = frozenset(
    {"damage", "decal", "detail", "dye", "grime", "layer", "overlay"}
)


def _safe_int(value: object, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def _dotnet_material_sources(source: object) -> tuple[object, ...]:
    submeshes = tuple(getattr(source, "submeshes", ()) or ())
    if submeshes:
        return submeshes
    return tuple(getattr(source, "meshes", ()) or ())


def _dotnet_material_name(source: object) -> str:
    return str(
        getattr(source, "material", "")
        or getattr(source, "material_name", "")
        or ""
    )


def _dotnet_texture_name(source: object) -> str:
    return str(
        getattr(source, "texture", "")
        or getattr(source, "texture_name", "")
        or ""
    )


def _dotnet_material_slot_index(
    source: object,
    sources: Sequence[object],
    fallback_index: int,
) -> int:
    """Match the exporter-owned first material/texture slot deterministically."""

    scene_slot = getattr(source, "preview_dotnet_scene_material_slot_index", None)
    if scene_slot is not None:
        scene_slot_index = _safe_int(scene_slot, -1)
        if scene_slot_index >= 0:
            return scene_slot_index
    explicit = getattr(source, "material_slot_index", None)
    if explicit is not None:
        explicit_index = _safe_int(explicit, -1)
        if explicit_index >= 0:
            return explicit_index
    names = {
        value
        for value in (
            _dotnet_material_name(source).strip(),
            str(getattr(source, "name", "") or "").strip(),
        )
        if value
    }
    for index, candidate in enumerate(sources):
        slot_name = (
            _dotnet_material_name(candidate).strip()
            or str(getattr(candidate, "name", "") or "").strip()
        )
        slot_texture = _dotnet_texture_name(candidate).strip()
        if slot_name in names or slot_texture in names:
            return index
    return fallback_index


def _dotnet_pac_material_owner_slot_index(source: object, fallback_index: int) -> int:
    """Keep PAC wrapper ownership distinct from a deduplicated scene slot."""

    explicit_owner = getattr(source, "preview_pac_material_owner_slot_index", None)
    if explicit_owner is not None:
        owner_index = _safe_int(explicit_owner, -1)
        if owner_index >= 0:
            return owner_index
    explicit_material_slot = getattr(source, "material_slot_index", None)
    if explicit_material_slot is not None:
        slot_index = _safe_int(explicit_material_slot, -1)
        if slot_index >= 0:
            return slot_index
    binding_owners = {
        _safe_int(getattr(item, "owner_slot_index", -1), -1)
        for item in tuple(getattr(source, "preview_material_texture_inputs", ()) or ())
        if _safe_int(getattr(item, "owner_slot_index", -1), -1) >= 0
    }
    if len(binding_owners) == 1:
        return next(iter(binding_owners))
    fallback_owner = _safe_int(
        getattr(
            source,
            "source_submesh_index",
            getattr(source, "submesh_index", fallback_index),
        ),
        fallback_index,
    )
    return fallback_owner if fallback_owner >= 0 else fallback_index


class _CanonicalDotNetMaterialSource:
    """Read-only view that replaces importer ``-1`` identity sentinels."""

    __slots__ = (
        "_source",
        "submesh_index",
        "source_submesh_index",
        "preview_pac_material_owner_slot_index",
    )

    def __init__(
        self,
        source: object,
        *,
        source_submesh_index: int,
        owner_slot_index: int,
    ) -> None:
        self._source = source
        self.submesh_index = source_submesh_index
        self.source_submesh_index = source_submesh_index
        self.preview_pac_material_owner_slot_index = owner_slot_index

    def __getattr__(self, name: str) -> object:
        return getattr(self._source, name)


def _canonical_dotnet_material_source(source: object, fallback_index: int) -> object:
    """Give initial and resident compilation one deterministic source identity."""

    source_index = _safe_int(getattr(source, "submesh_index", -1), -1)
    if source_index < 0:
        source_index = _safe_int(getattr(source, "source_submesh_index", -1), -1)
    if source_index < 0:
        source_index = max(0, int(fallback_index))
    owner_index = _dotnet_pac_material_owner_slot_index(source, source_index)
    if owner_index < 0:
        owner_index = source_index
    if (
        _safe_int(getattr(source, "submesh_index", -1), -1) == source_index
        and _safe_int(getattr(source, "source_submesh_index", source_index), source_index)
        == source_index
        and _safe_int(
            getattr(source, "preview_pac_material_owner_slot_index", owner_index),
            owner_index,
        )
        == owner_index
    ):
        return source
    return _CanonicalDotNetMaterialSource(
        source,
        source_submesh_index=source_index,
        owner_slot_index=owner_index,
    )


def _normalized_dotnet_material_name(source: object) -> str:
    return _dotnet_material_name(source).strip().casefold()


def _unique_dotnet_material_target(
    submeshes: Sequence[object],
    preview_mesh: object,
    *,
    excluded: set[int],
) -> int:
    """Resolve an unindexed preview part only when its material is unambiguous."""

    material_name = _normalized_dotnet_material_name(preview_mesh)
    if not material_name:
        return -1
    matches = [
        index
        for index, submesh in enumerate(submeshes)
        if index not in excluded
        and _normalized_dotnet_material_name(submesh) == material_name
    ]
    return matches[0] if len(matches) == 1 else -1


def _copy_dotnet_preview_material_binding(
    target: object,
    preview_mesh: object,
    *,
    source_asset_path: str,
) -> None:
    for attr in _DOTNET_PREVIEW_MATERIAL_ATTRS:
        if not hasattr(preview_mesh, attr):
            continue
        try:
            value = copy.deepcopy(getattr(preview_mesh, attr))
        except (TypeError, RuntimeError):
            value = getattr(preview_mesh, attr)
        setattr(target, attr, value)
    setattr(
        target,
        "preview_pac_material_owner_slot_index",
        _dotnet_pac_material_owner_slot_index(preview_mesh, -1),
    )
    if source_asset_path:
        setattr(target, "preview_source_asset_path", source_asset_path)


def copy_dotnet_preview_material_bindings(mesh: object, preview_model: object) -> int:
    """Copy resolved, non-image preview bindings onto a ParsedMesh-style source.

    This bridge deliberately copies material metadata only. Geometry stays owned by
    the MeshService snapshot and large QImage objects never cross worker threads.
    """

    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    preview_meshes = _dotnet_material_sources(preview_model)
    if not submeshes or not preview_meshes:
        return 0
    preview_source_asset_path = str(getattr(preview_model, "path", "") or "").strip()
    assignments: list[tuple[int, object]] = []
    unindexed: list[object] = []
    reserved: set[int] = set()
    for fallback_index, preview_mesh in enumerate(preview_meshes):
        source_index = _safe_int(
            getattr(preview_mesh, "source_submesh_index", fallback_index),
            fallback_index,
        )
        if source_index < 0 and len(preview_meshes) == len(submeshes):
            source_index = fallback_index
        if source_index < 0:
            unindexed.append(preview_mesh)
            continue
        if source_index >= len(submeshes) or source_index in reserved:
            continue
        reserved.add(source_index)
        assignments.append((source_index, preview_mesh))

    copied: set[int] = set()
    for source_index, preview_mesh in assignments:
        _copy_dotnet_preview_material_binding(
            submeshes[source_index],
            preview_mesh,
            source_asset_path=preview_source_asset_path,
        )
        copied.add(source_index)

    for preview_mesh in unindexed:
        source_index = _unique_dotnet_material_target(
            submeshes,
            preview_mesh,
            excluded=copied,
        )
        if source_index < 0 or source_index >= len(submeshes) or source_index in copied:
            continue
        _copy_dotnet_preview_material_binding(
            submeshes[source_index],
            preview_mesh,
            source_asset_path=preview_source_asset_path,
        )
        copied.add(source_index)
    return len(copied)


_DOTNET_OWN_MATERIAL_PATH_ATTRS = (
    "preview_texture_path",
    "preview_texture_dds_path",
    "preview_normal_texture_path",
    "preview_normal_texture_dds_path",
    "preview_material_texture_path",
    "preview_material_texture_dds_path",
    "preview_height_texture_path",
    "preview_height_texture_dds_path",
    "preview_emissive_texture_path",
    "preview_emissive_texture_dds_path",
)


def count_dotnet_own_material_bindings(mesh: object) -> int:
    """How many submeshes already carry a texture of their own.

    This is the question "can this model's materials be published yet?" asked of
    the model rather than of whichever resolver happens to run. An external
    import has its own textures bound at preflight and answers yes immediately;
    an exact clone answers no until the Original resolver has copied the
    resolved bindings across, which is exactly when publishing it would compile
    an empty material set and report the pane ready with nothing on it.
    """

    counted = 0
    for source in _dotnet_material_sources(mesh):
        for attr in _DOTNET_OWN_MATERIAL_PATH_ATTRS:
            if str(getattr(source, attr, "") or "").strip():
                counted += 1
                break
        else:
            if tuple(getattr(source, "preview_material_texture_inputs", ()) or ()):
                counted += 1
    return counted


_DOTNET_SYNTHESIS_INPUT_SEMANTICS = {
    "detail_mask",
    "glossiness",
    "layer_mask",
    "mask",
    "material",
    "material_mask",
}


def _dotnet_preview_input_requires_synthesis(value: object) -> bool:
    values = (
        value
        if isinstance(value, Mapping)
        else vars(value)
        if hasattr(value, "__dict__")
        else {}
    )

    def field(name: str, fallback: object = "") -> object:
        return values.get(name, fallback) or getattr(value, name, fallback)

    semantic = str(field("semantic_type") or field("slot_kind")).strip().casefold()
    return bool(
        semantic in _DOTNET_SYNTHESIS_INPUT_SEMANTICS
        or tuple(field("packed_channels", ()) or ())
        or str(field("layer_role")).strip()
        or str(field("layer_channel")).strip()
    )


def defer_dotnet_preview_material_synthesis(mesh: object) -> int:
    """Keep direct texture transport while deferring graph baking to a late update.

    This is intended for a cloned bootstrap/reference mesh when a prepared
    material model is already resolving in another worker. Direct base/normal
    inputs and source DDS paths stay authoritative; graph-only inputs arrive in
    the resident update instead of blocking initial process launch.
    """

    deferred = 0
    for submesh in tuple(getattr(mesh, "submeshes", ()) or ()):
        changed = False
        existing_inputs = tuple(
            getattr(submesh, "preview_material_texture_inputs", ()) or ()
        )
        direct_inputs = tuple(
            item
            for item in existing_inputs
            if not _dotnet_preview_input_requires_synthesis(item)
        )
        if direct_inputs != existing_inputs:
            setattr(submesh, "preview_material_texture_inputs", direct_inputs)
            changed = True
        material_path = str(
            getattr(submesh, "preview_material_texture_path", "") or ""
        ).strip()
        if material_path:
            material_dds_path = str(
                getattr(submesh, "preview_material_texture_dds_path", "") or ""
            ).strip()
            material_default_path = str(
                getattr(submesh, "preview_material_texture_default_path", "") or ""
            ).strip()
            if not material_dds_path and not material_default_path:
                setattr(
                    submesh,
                    "preview_material_texture_default_path",
                    material_path,
                )
            setattr(submesh, "preview_material_texture_path", "")
            changed = True
        if changed:
            deferred += 1
    return deferred


def _native_material_descriptor_path(descriptor: object) -> str:
    if not isinstance(descriptor, Mapping):
        return ""
    return str(
        descriptor.get("source_path", "")
        or descriptor.get("source_dds_path", "")
        or descriptor.get("source_texture_path", "")
        or ""
    ).strip()


def _native_packed_channel_semantics(value: object) -> tuple[str, ...]:
    text = str(value or "").strip().lower()
    if not text:
        return ()
    assignments: dict[str, str] = {}
    for item in text.split(","):
        channel, separator, semantic = item.strip().partition("=")
        if separator and channel in ("r", "g", "b", "a") and semantic:
            assignments[channel] = semantic.strip()
    if assignments:
        return tuple(assignments.get(channel, "") for channel in ("r", "g", "b", "a"))
    return tuple(item.strip() for item in text.split(",") if item.strip())


def _native_material_parameter_input(value: object) -> PreviewMaterialParameterInput | None:
    if isinstance(value, PreviewMaterialParameterInput):
        return copy.deepcopy(value)
    if not isinstance(value, Mapping):
        return None
    fields = PreviewMaterialParameterInput.__dataclass_fields__
    payload = {str(key): copy.deepcopy(item) for key, item in value.items() if key in fields}
    color = payload.get("color_value")
    if isinstance(color, Sequence) and not isinstance(color, (str, bytes, bytearray)):
        payload["color_value"] = tuple(color)
    return PreviewMaterialParameterInput(**payload)


def _native_archive_texture_path(value: object) -> str:
    """Return one safe package-independent archive DDS identity."""

    text = str(value or "").replace("\\", "/").strip()
    if not text or any(ord(character) < 32 for character in text):
        return ""
    posix_path = PurePosixPath(text)
    windows_path = PureWindowsPath(text)
    parts = tuple(part for part in posix_path.parts if part not in ("", "."))
    if (
        not parts
        or posix_path.is_absolute()
        or bool(windows_path.drive)
        or bool(windows_path.root)
        or any(part in {".", ".."} or ":" in part for part in parts)
        or posix_path.suffix.casefold() != ".dds"
    ):
        return ""
    return PurePosixPath(*parts).as_posix()


def _native_material_transport_path(value: object) -> str:
    if not isinstance(value, Mapping):
        return ""
    return str(
        value.get("source_path", "")
        or value.get("source_dds_path", "")
        or value.get("preview_texture_path", "")
        or ""
    ).strip()


def _native_material_paths_match(left: object, right: object) -> bool:
    return bool(left and right) and (
        str(left).replace("\\", "/").strip().casefold()
        == str(right).replace("\\", "/").strip().casefold()
    )


def _native_exact_sidecar_decode(
    value: Mapping[str, object],
    payload: Mapping[str, object],
    *,
    archive_path: str,
    primary_base_path: str,
) -> dict[str, object]:
    """Decode only a strongly owned PAC XML texture declaration."""

    sidecar_kind = str(value.get("sidecar_kind", "") or "").strip().casefold()
    if (
        not archive_path
        or sidecar_kind not in {".pac_xml", "pac_xml"}
        or str(value.get("source_authority", "") or "").strip().casefold()
        != "exact_sidecar"
        or str(value.get("relation_confidence", "") or "").strip().casefold()
        != "authoritative"
        or _safe_int(payload.get("owner_slot_index", -1), -1) < 0
    ):
        return {}

    decoded = decode_crimson_texture_binding(
        shader_family=payload.get("shader_family", ""),
        parameter_name=payload.get("parameter_name", ""),
        source_path=archive_path,
        # Re-derive the semantic labels from the PAC declaration. Native
        # transport labels are useful diagnostics but are not source authority.
        slot_name="",
        semantic_subtype="",
        packed_channels=(),
        layer_channel="",
        blend_flags=(),
        sidecar_kind="pac_xml",
        parameter_declared_by=payload.get("parameter_declared_by", ""),
    )
    if (
        not bool(decoded.get("known_slot", False))
        or str(decoded.get("authority", "") or "").strip().casefold()
        != "authoritative"
    ):
        return {}

    disposition = str(decoded.get("disposition", "") or "").strip()
    source_kind = str(decoded.get("source_kind", "") or "").strip()
    if (
        str(decoded.get("slot", "") or "").strip().casefold() == "base"
        and disposition.casefold() == "promoted"
    ):
        visible_class = str(value.get("visible_class", "") or "").strip().casefold()
        transport_path = _native_material_transport_path(value)
        primary_visible_base = (
            visible_class == "primary_visible"
            and _native_material_paths_match(transport_path, primary_base_path)
        )
        if not primary_visible_base:
            disposition = "layer_only"
            source_kind = "crimson_layer_base"

    layer_role = ""
    if source_kind == "crimson_color_blending_mask":
        layer_role = "mask"
    elif source_kind in {"crimson_detail_mask", "crimson_skin_detail_mask"}:
        layer_role = "detail_mask"

    semantic_subtype = str(decoded.get("semantic_subtype", "") or "").strip()
    result: dict[str, object] = {
        "binding_authority": str(decoded.get("authority", "") or "").strip(),
        "binding_disposition": disposition,
        "source_kind": source_kind,
        "slot_kind": str(decoded.get("slot", "") or "").strip(),
        "semantic_type": str(decoded.get("slot", "") or "").strip(),
        "layer_channel": str(decoded.get("layer_channel", "") or "").strip(),
        "sidecar_kind": "pac_xml",
        "parameter_declared_by": "pac_xml",
        "confidence": "sidecar-exact",
    }
    if semantic_subtype:
        result["semantic_subtype"] = semantic_subtype
    if layer_role:
        result["layer_role"] = layer_role
    return result


def _native_material_texture_input(
    value: object,
    *,
    primary_base_path: str = "",
) -> PreviewMaterialTextureInput | None:
    """Hydrate a native-manifest descriptor into the production graph type."""

    if isinstance(value, PreviewMaterialTextureInput):
        return copy.deepcopy(value)
    if not isinstance(value, Mapping):
        return None
    fields = PreviewMaterialTextureInput.__dataclass_fields__
    # Parameters are hydrated below into typed records, so do not
    # recursively copy the raw list only to immediately replace it.
    payload = {
        str(key): copy.deepcopy(item)
        for key, item in value.items()
        if key in fields and key != "material_parameters"
    }
    payload["slot_kind"] = str(
        payload.get("slot_kind") or value.get("slot") or "material"
    ).strip()
    payload["sidecar_kind"] = (
        str(payload.get("sidecar_kind", "") or "").strip().lstrip(".").casefold()
    )
    source_path = _native_material_transport_path(value)
    if source_path:
        for field_name in ("source_dds_path", "preview_texture_path"):
            if not str(payload.get(field_name, "") or "").strip():
                payload[field_name] = source_path
    archive_path = _native_archive_texture_path(value.get("archive_path", ""))
    if archive_path and not str(payload.get("source_texture_path", "") or "").strip():
        payload["source_texture_path"] = archive_path
    if archive_path and not str(payload.get("texture_name", "") or "").strip():
        payload["texture_name"] = PurePosixPath(archive_path).name
    for field_name in ("packed_channels", "blend_flags"):
        raw_items = payload.get(field_name, value.get(field_name, ()))
        if isinstance(raw_items, Sequence) and not isinstance(
            raw_items, (str, bytes, bytearray)
        ):
            payload[field_name] = tuple(str(item or "") for item in raw_items)
        elif isinstance(raw_items, str):
            payload[field_name] = (
                _native_packed_channel_semantics(raw_items)
                if field_name == "packed_channels"
                else tuple(
                    item.strip()
                    for item in raw_items.split(",")
                    if item.strip()
                )
            )
        else:
            payload[field_name] = ()
    decoded = _native_exact_sidecar_decode(
        value,
        payload,
        archive_path=archive_path,
        primary_base_path=primary_base_path,
    )
    # Exact PAC XML authority outranks transport-time inferred labels. This also
    # normalizes the native ".pac_xml" extension to the canonical "pac_xml"
    # token used by the material combiner's source-ownership checks.
    payload.update(decoded)
    raw_parameters = value.get("material_parameters", ())
    if isinstance(raw_parameters, Sequence) and not isinstance(
        raw_parameters, (str, bytes, bytearray)
    ):
        payload["material_parameters"] = tuple(
            parameter
            for parameter in (
                _native_material_parameter_input(item) for item in raw_parameters
            )
            if parameter is not None
        )
    return PreviewMaterialTextureInput(**payload)


def _native_color_seed_parameters(
    batch: Mapping[str, object],
) -> tuple[tuple[str, ...], tuple[PreviewMaterialParameterInput, ...]]:
    """Recover the exact PAC RGB selector palette emitted by the native core.

    Native Preview Core publishes the chosen per-channel color parameter in
    ``material_layers``.  Its DDS transport descriptors intentionally do not
    duplicate the complete PAC parameter table, so retain these three exact
    values on the selector input before the shared image combiner runs.
    """

    raw_layers = batch.get("material_layers", ())
    if not isinstance(raw_layers, Sequence) or isinstance(
        raw_layers,
        (str, bytes, bytearray),
    ):
        return (), ()
    mask_parameters: list[str] = []
    parameters_by_channel: dict[str, PreviewMaterialParameterInput] = {}
    for raw_layer in raw_layers:
        if not isinstance(raw_layer, Mapping):
            continue
        if str(raw_layer.get("layer_role", "") or "").strip().casefold() != "color_seed":
            continue
        channel = str(raw_layer.get("mask_channel", "") or "").strip().casefold()
        source_parameter = str(
            raw_layer.get("source_parameter", "") or ""
        ).strip()
        mask_parameter = str(raw_layer.get("mask_parameter", "") or "").strip()
        raw_tint = raw_layer.get("tint", ())
        if (
            channel not in {"r", "g", "b"}
            or not source_parameter
            or not isinstance(raw_tint, Sequence)
            or isinstance(raw_tint, (str, bytes, bytearray))
            or len(raw_tint) < 3
        ):
            continue
        try:
            color = tuple(
                max(0.0, min(1.0, float(component)))
                for component in raw_tint[:3]
            )
        except (TypeError, ValueError, OverflowError):
            continue
        normalized_mask_parameters = {
            value.casefold() for value in mask_parameters
        }
        if mask_parameter and mask_parameter.casefold() not in normalized_mask_parameters:
            mask_parameters.append(mask_parameter)
        parameters_by_channel[channel] = PreviewMaterialParameterInput(
            parameter_kind="color",
            parameter_name=source_parameter,
            color_value=color,
        )
    return (
        tuple(mask_parameters),
        tuple(
            parameters_by_channel[channel]
            for channel in ("r", "g", "b")
            if channel in parameters_by_channel
        ),
    )


def _attach_native_color_seed_parameters(
    material_inputs: tuple[PreviewMaterialTextureInput, ...],
    batch: Mapping[str, object],
) -> tuple[PreviewMaterialTextureInput, ...]:
    mask_parameters, seed_parameters = _native_color_seed_parameters(batch)
    if not material_inputs or not mask_parameters or not seed_parameters:
        return material_inputs
    normalized_masks = {value.casefold() for value in mask_parameters}
    changed = False
    attached: list[PreviewMaterialTextureInput] = []
    for item in material_inputs:
        if str(item.parameter_name or "").strip().casefold() not in normalized_masks:
            attached.append(item)
            continue
        existing = tuple(item.material_parameters or ())
        existing_names = {
            str(parameter.parameter_name or "").strip().casefold()
            for parameter in existing
            if str(parameter.parameter_name or "").strip()
        }
        additions = tuple(
            parameter
            for parameter in seed_parameters
            if str(parameter.parameter_name or "").strip().casefold()
            not in existing_names
        )
        normalized = replace(
            item,
            sidecar_kind="pac_xml",
            binding_authority=(
                str(item.binding_authority or "").strip()
                or "authoritative"
            ),
            binding_disposition=(
                str(item.binding_disposition or "").strip()
                or "layer_only"
            ),
            source_kind=(
                str(item.source_kind or "").strip()
                or "crimson_color_blending_mask"
            ),
            material_parameters=existing + additions,
        )
        attached.append(normalized)
        changed = changed or normalized != item
    return tuple(attached) if changed else material_inputs


def _native_material_input_identity(value: PreviewMaterialTextureInput) -> tuple[object, ...]:
    """Identify one PAC graph edge without depending on its transient path."""

    return (
        _safe_int(value.owner_slot_index, -1),
        str(value.owner_wrapper_item_id or "").strip().casefold(),
        str(value.parameter_name or "").strip().casefold(),
        str(value.material_name or "").strip().casefold(),
        str(value.shader_family or "").strip().casefold(),
        str(value.slot_kind or "").strip().casefold(),
        str(value.semantic_type or "").strip().casefold(),
        str(value.semantic_subtype or "").strip().casefold(),
        str(value.layer_role or "").strip().casefold(),
        str(value.layer_channel or "").strip().casefold(),
        str(value.binding_authority or "").strip().casefold(),
        str(value.binding_disposition or "").strip().casefold(),
        str(value.source_kind or "").strip().casefold(),
    )


def _native_material_input_identity_is_specific(identity: tuple[object, ...]) -> bool:
    owner_slot_index = _safe_int(identity[0], -1)
    owner_wrapper_item_id = str(identity[1] or "")
    parameter_name = str(identity[2] or "")
    material_name = str(identity[3] or "")
    slot_kind = str(identity[5] or "")
    semantic_type = str(identity[6] or "")
    return bool(
        owner_slot_index >= 0
        or owner_wrapper_item_id
        or parameter_name
        or (material_name and (slot_kind or semantic_type))
    )


def _rebase_prepared_material_input_paths(
    prepared_inputs: tuple[object, ...],
    transported_inputs: tuple[PreviewMaterialTextureInput, ...],
) -> tuple[object, ...]:
    """Keep prepared graph semantics while adopting durable transport paths."""

    transported_by_identity: dict[
        tuple[object, ...], list[PreviewMaterialTextureInput]
    ] = {}
    for transported in transported_inputs:
        identity = _native_material_input_identity(transported)
        if not _native_material_input_identity_is_specific(identity):
            continue
        transported_by_identity.setdefault(identity, []).append(transported)

    changed = False
    rebased: list[object] = []
    for prepared in prepared_inputs:
        if not isinstance(prepared, PreviewMaterialTextureInput):
            rebased.append(prepared)
            continue
        identity = _native_material_input_identity(prepared)
        matches = transported_by_identity.get(identity, ())
        if len(matches) != 1:
            rebased.append(prepared)
            continue
        transported = matches[0]
        path_updates = {
            field_name: str(getattr(transported, field_name, "") or "").strip()
            for field_name in (
                "source_dds_path",
                "preview_texture_path",
            )
            if str(getattr(transported, field_name, "") or "").strip()
        }
        if not path_updates or all(
            str(getattr(prepared, field_name, "") or "").strip() == path
            for field_name, path in path_updates.items()
        ):
            rebased.append(prepared)
            continue
        rebased.append(replace(prepared, **path_updates))
        changed = True
    return tuple(rebased) if changed else prepared_inputs


def _native_material_input_is_primary_base(value: object) -> bool:
    values = (
        value
        if isinstance(value, Mapping)
        else vars(value)
        if hasattr(value, "__dict__")
        else {}
    )

    def field(name: str) -> str:
        return str(values.get(name, "") or getattr(value, name, "") or "").strip()

    layer_role = field("layer_role").casefold()
    layer_channel = field("layer_channel").casefold()
    disposition = (
        field("binding_disposition").casefold()
        or field("disposition").casefold()
    )
    if (
        layer_role in _DOTNET_LAYER_ONLY_MATERIAL_ROLES
        or layer_channel
        or disposition == "layer_only"
    ):
        return False
    slot = field("slot_kind").casefold() or field("slot").casefold()
    semantic = field("semantic_type").casefold()
    if slot in {"albedo", "base", "base_color", "color", "diffuse"}:
        return True
    if semantic in {"albedo", "base", "base_color", "diffuse"}:
        return True
    parameter_name = field("parameter_name").casefold()
    return semantic == "color" and any(
        token in parameter_name for token in ("albedo", "basecolor", "base_color", "diffuse")
    )


def _native_material_input_has_primary_base_source(value: object) -> bool:
    if not _native_material_input_is_primary_base(value):
        return False
    values = (
        value
        if isinstance(value, Mapping)
        else vars(value)
        if hasattr(value, "__dict__")
        else {}
    )
    return any(
        str(values.get(name, "") or getattr(value, name, "") or "").strip()
        for name in (
            "source_path",
            "source_dds_path",
            "source_texture_path",
            "preview_texture_path",
        )
    )


def _native_batch_explicitly_omits_base_source(
    batch: Mapping[str, object],
    dds_textures: Mapping[str, object],
) -> bool:
    """Return whether a complete native batch explicitly resolved no base source."""

    raw_textures = batch.get("textures")
    if not isinstance(raw_textures, Mapping) or "base" not in raw_textures:
        return False
    if str(raw_textures.get("base", "") or "").strip():
        return False
    if _native_material_descriptor_path(dds_textures.get("base")):
        return False
    raw_inputs = dds_textures.get("material_inputs")
    if isinstance(raw_inputs, Sequence) and not isinstance(
        raw_inputs,
        (str, bytes, bytearray),
    ):
        return not any(
            _native_material_input_has_primary_base_source(item)
            for item in raw_inputs
        )
    return True


def _native_batch_base_descriptor_is_layer_only(
    dds_textures: Mapping[str, object],
) -> bool:
    """Reject a technical/layer DDS mislabeled as the batch's visible base."""

    base_path = _native_material_descriptor_path(dds_textures.get("base"))
    raw_inputs = dds_textures.get("material_inputs")
    if not base_path or not isinstance(raw_inputs, Sequence) or isinstance(
        raw_inputs,
        (str, bytes, bytearray),
    ):
        return False
    normalized_base = base_path.replace("\\", "/").strip().casefold()
    matching = [
        item
        for item in raw_inputs
        if isinstance(item, Mapping)
        and _native_material_descriptor_path(item)
        .replace("\\", "/")
        .strip()
        .casefold()
        == normalized_base
    ]
    if not matching or any(_native_material_input_is_primary_base(item) for item in matching):
        return False
    return any(
        str(item.get("binding_disposition", item.get("disposition", "")) or "")
        .strip()
        .casefold()
        == "layer_only"
        or str(item.get("layer_role", "") or "").strip().casefold()
        in (_DOTNET_LAYER_ONLY_MATERIAL_ROLES | {"mask"})
        for item in matching
    )


def _native_authoritative_hair_base_input(
    batch: Mapping[str, object],
    dds_textures: Mapping[str, object],
) -> PreviewMaterialTextureInput | None:
    """Promote only the exact visible Hair base selected by the native owner.

    Hair PAC wrappers describe their visible albedo as a layer even when the
    Native Preview Core has already selected that exact sidecar DDS as the
    owner's base. Treating every ``layer`` binding as technical removes feather
    and fur colour entirely in Rust. The exception stays deliberately narrow:
    Hair category/family, the native ``base`` descriptor, exact-sidecar
    authority, primary-visible classification, and the declared base-colour
    parameter must all agree on the same file.
    """

    category = str(batch.get("material_category", "") or "").strip().casefold()
    shader_family = str(
        batch.get("material_shader_family", "")
        or batch.get("shader_family", "")
        or ""
    ).strip().casefold()
    if category != "hair" and "hair" not in shader_family:
        return None
    base_path = _native_material_descriptor_path(dds_textures.get("base"))
    raw_inputs = dds_textures.get("material_inputs")
    if not base_path or not isinstance(raw_inputs, Sequence) or isinstance(
        raw_inputs,
        (str, bytes, bytearray),
    ):
        return None
    normalized_base = base_path.replace("\\", "/").strip().casefold()
    for raw_input in raw_inputs:
        if not isinstance(raw_input, Mapping):
            continue
        if (
            _native_material_descriptor_path(raw_input)
            .replace("\\", "/")
            .strip()
            .casefold()
            != normalized_base
        ):
            continue
        slot = str(
            raw_input.get("slot", raw_input.get("slot_kind", "")) or ""
        ).strip().casefold()
        semantic = str(raw_input.get("semantic_type", "") or "").strip().casefold()
        if slot not in {"albedo", "base", "base_color", "color", "diffuse"}:
            continue
        if semantic not in {"albedo", "base", "base_color", "color", "diffuse"}:
            continue
        if (
            str(raw_input.get("parameter_name", "") or "").strip().casefold()
            != "_basecolortexture"
        ):
            continue
        if (
            str(raw_input.get("source_authority", "") or "").strip().casefold()
            != "exact_sidecar"
        ):
            continue
        if (
            str(raw_input.get("visible_class", "") or "").strip().casefold()
            != "primary_visible"
        ):
            continue
        input_shader = str(raw_input.get("shader_family", "") or "").strip().casefold()
        if "hair" not in input_shader:
            continue
        typed = _native_material_texture_input(
            raw_input,
            primary_base_path=base_path,
        )
        if typed is None:
            continue
        return replace(
            typed,
            layer_role="",
            layer_channel="",
            binding_authority="authoritative",
            binding_disposition="promoted",
            source_kind="crimson_hair_base",
        )
    return None


def _replace_native_hair_base_input(
    material_inputs: tuple[PreviewMaterialTextureInput, ...],
    promoted: PreviewMaterialTextureInput,
) -> tuple[PreviewMaterialTextureInput, ...]:
    promoted_path = str(promoted.source_dds_path or promoted.preview_texture_path or "")
    normalized_path = promoted_path.replace("\\", "/").strip().casefold()
    replaced = False
    result: list[PreviewMaterialTextureInput] = []
    for item in material_inputs:
        item_path = str(item.source_dds_path or item.preview_texture_path or "")
        same_path = item_path.replace("\\", "/").strip().casefold() == normalized_path
        same_parameter = (
            str(item.parameter_name or "").strip().casefold()
            == str(promoted.parameter_name or "").strip().casefold()
        )
        if not replaced and same_path and same_parameter:
            result.append(promoted)
            replaced = True
        else:
            result.append(item)
    if not replaced:
        result.insert(0, promoted)
    return tuple(result)


def _clear_dotnet_primary_base_bindings(target: object) -> None:
    for attr in (
        "texture",
        "preview_texture_path",
        "preview_texture_dds_path",
        "preview_base_texture_default_path",
        "preview_base_texture_default_name",
    ):
        setattr(target, attr, "")
    existing_inputs = tuple(
        getattr(target, "preview_material_texture_inputs", ()) or ()
    )
    if existing_inputs:
        setattr(
            target,
            "preview_material_texture_inputs",
            tuple(
                item
                for item in existing_inputs
                if not _native_material_input_is_primary_base(item)
            ),
        )


def _apply_native_material_surface_properties(target, batch):
    setattr(target, "preview_alpha_mode", str(batch.get("alpha_mode", "") or ""))
    setattr(target, "preview_double_sided", bool(batch.get("two_sided", batch.get("double_sided", False))))
    setattr(target, "preview_normal_y_policy", str(batch.get("normal_y_policy", "") or ""))
    setattr(target, "preview_texture_flip_vertical", bool(batch.get("texture_flip_vertical", False)))
    base_color = _color3(batch.get("base_color"))
    if base_color is not None:
        setattr(target, "preview_color", base_color)
    texture_tint = _color3(batch.get("texture_tint"))
    if texture_tint is not None:
        setattr(target, "preview_texture_tint", texture_tint)
    try:
        setattr(target, "preview_normal_texture_strength", float(batch.get("normal_strength", 0.0) or 0.0))
    except (TypeError, ValueError, OverflowError):
        pass


def _apply_native_packed_material_descriptor(target, dds_textures):
    material_descriptor = dds_textures.get("material")
    if isinstance(material_descriptor, Mapping):
        setattr(
            target,
            "preview_material_texture_subtype",
            str(material_descriptor.get("semantic_subtype", "") or ""),
        )
        packed = _native_packed_channel_semantics(material_descriptor.get("packed_channels"))
        if packed:
            setattr(target, "preview_material_texture_packed_channels", packed)


def apply_dotnet_native_material_batch_binding(target: object, batch: object) -> bool:
    """Apply one authoritative Native Preview Core material batch to a submesh.

    This consumes the native classifier, resolved DDS evidence, and distinct base
    color/base-strength/texture-tint contract without reclassifying the material.
    """

    if target is None or not isinstance(batch, Mapping):
        return False
    raw_dds = batch.get("dds_textures")
    dds_textures = raw_dds if isinstance(raw_dds, Mapping) else {}
    primary_base_path = _native_material_descriptor_path(dds_textures.get("base"))
    layer_only_base_descriptor = _native_batch_base_descriptor_is_layer_only(
        dds_textures
    )
    authoritative_hair_base = _native_authoritative_hair_base_input(
        batch,
        dds_textures,
    )
    rejected_layer_only_base = (
        layer_only_base_descriptor and authoritative_hair_base is None
    )
    raw_material_inputs = dds_textures.get("material_inputs")
    has_primary_base_input = bool(
        isinstance(raw_material_inputs, Sequence)
        and not isinstance(raw_material_inputs, (str, bytes, bytearray))
        and any(
            _native_material_input_has_primary_base_source(item)
            for item in raw_material_inputs
        )
    )
    tint_only_base = bool(batch.get("base_tint_only_fallback", False)) or (
        _native_batch_explicitly_omits_base_source(batch, dds_textures)
    ) or (
        rejected_layer_only_base and not has_primary_base_input
    )
    slot_attrs = {
        "base": ("preview_texture_path", "preview_texture_dds_path"),
        "normal": ("preview_normal_texture_path", "preview_normal_texture_dds_path"),
        "material": ("preview_material_texture_path", "preview_material_texture_dds_path"),
        "height": ("preview_height_texture_path", "preview_height_texture_dds_path"),
        "emissive": ("preview_emissive_texture_path", "preview_emissive_texture_dds_path"),
    }
    for slot, attrs in slot_attrs.items():
        if slot == "base" and rejected_layer_only_base:
            continue
        path = _native_material_descriptor_path(dds_textures.get(slot))
        if not path:
            continue
        for attr in attrs:
            setattr(target, attr, path)

    raw_inputs = dds_textures.get("material_inputs")
    material_inputs = tuple(
        typed
        for typed in (
            _native_material_texture_input(
                item,
                primary_base_path=primary_base_path,
            )
            for item in raw_inputs
        )
        if typed is not None
    ) if isinstance(raw_inputs, Sequence) and not isinstance(raw_inputs, (str, bytes, bytearray)) else ()
    if authoritative_hair_base is not None:
        material_inputs = _replace_native_hair_base_input(
            material_inputs,
            authoritative_hair_base,
        )
    if not material_inputs:
        material_inputs = tuple(
            typed
            for slot, descriptor in dds_textures.items()
            if slot != "material_inputs" and isinstance(descriptor, Mapping)
            for typed in (
                _native_material_texture_input(
                    {
                        **copy.deepcopy(dict(descriptor)),
                        "slot": str(slot),
                        "slot_kind": str(slot),
                    },
                    primary_base_path=primary_base_path,
                ),
            )
            if typed is not None
        )
    material_inputs = _attach_native_color_seed_parameters(material_inputs, batch)
    # Prepared preview inputs own the source material graph. Native-manifest
    # descriptors are post-package transport evidence and must not replace it.
    # They can, however, point the same identity-checked graph edges at durable
    # package copies after transient archive-cache files have expired.
    existing_material_inputs = tuple(
        getattr(target, "preview_material_texture_inputs", ()) or ()
    )
    if material_inputs and existing_material_inputs:
        rebased_material_inputs = _rebase_prepared_material_input_paths(
            existing_material_inputs,
            material_inputs,
        )
        if (
            authoritative_hair_base is not None
            and not any(
                _native_material_input_has_primary_base_source(item)
                for item in rebased_material_inputs
            )
        ):
            rebased_material_inputs = (
                authoritative_hair_base,
                *rebased_material_inputs,
            )
        if rebased_material_inputs is not existing_material_inputs:
            setattr(target, "preview_material_texture_inputs", rebased_material_inputs)
    elif material_inputs:
        setattr(target, "preview_material_texture_inputs", material_inputs)

    _apply_native_packed_material_descriptor(target, dds_textures)

    shader_family = str(
        batch.get("material_shader_family", "")
        or batch.get("shader_family", "")
        or batch.get("material_category", "")
        or ""
    ).strip()
    if shader_family:
        setattr(target, "preview_sidecar_shader_family", shader_family)
    _apply_native_material_surface_properties(target, batch)

    overrides = {
        str(key): copy.deepcopy(batch.get(key))
        for key in _DOTNET_NATIVE_MATERIAL_OVERRIDE_KEYS
        if key in batch
    }
    if shader_family:
        overrides["material_shader_family"] = shader_family
    if "alpha_threshold" in batch:
        overrides["alpha_cutoff"] = copy.deepcopy(batch.get("alpha_threshold"))
    if tint_only_base:
        overrides["base_tint_only_fallback"] = True
    if overrides:
        setattr(target, "preview_native_material_overrides", overrides)

    if tint_only_base:
        _clear_dotnet_primary_base_bindings(target)
    return True


def apply_dotnet_native_material_batch_bindings(mesh: object, batches: object) -> int:
    """Apply direct native batches by authoritative local-submesh identity."""

    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    if not submeshes or not isinstance(batches, Sequence) or isinstance(batches, (str, bytes, bytearray)):
        return 0
    applied: set[int] = set()
    for fallback_index, batch in enumerate(batches):
        if not isinstance(batch, Mapping):
            continue
        identity = batch.get("editor_identity")
        identity = identity if isinstance(identity, Mapping) else {}
        if bool(identity.get("prefab_component", False)) or _safe_int(identity.get("source_component_index", 0), 0) != 0:
            continue
        local_index = _safe_int(
            identity.get("source_local_submesh_index", identity.get("source_submesh_index", fallback_index)),
            fallback_index,
        )
        if local_index < 0 or local_index >= len(submeshes) or local_index in applied:
            continue
        if apply_dotnet_native_material_batch_binding(submeshes[local_index], batch):
            applied.add(local_index)
    return len(applied)


def set_dotnet_preview_texture_flip_vertical(preview_model: object, flip_vertical: bool) -> int:
    """Apply the importer-owned V orientation to preview submeshes."""
    updated = 0
    for preview_mesh in tuple(getattr(preview_model, "meshes", ()) or ()):
        if not hasattr(preview_mesh, "preview_texture_flip_vertical"):
            continue
        preview_mesh.preview_texture_flip_vertical = bool(flip_vertical)
        updated += 1
    return updated
