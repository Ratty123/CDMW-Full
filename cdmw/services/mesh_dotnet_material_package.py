"""Package-time material translation for the resident .NET Mesh Editor."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import asdict, is_dataclass, replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from PySide6.QtCore import QUrl
from PySide6.QtGui import QImage

from cdmw.core.atomic_file import atomic_write_text
from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.model_preview_materials import PreviewMaterialTextureInput
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.rendering.material_combiner import (
    MaterialPreviewCombinerSettings,
    combine_preview_material,
    synthesize_material_texture_inputs,
)
from cdmw.rendering.material_combiner_rules import _mask_inputs_for_albedo
from cdmw.rendering.native_preview_material_contract import (
    _combiner_generated_authoritative_albedo,
)
from cdmw.services.mesh_dotnet_material_bindings import (
    _canonical_dotnet_material_source,
    _dotnet_material_slot_index,
)
from cdmw.services.mesh_dotnet_material_channels import (
    _dotnet_initial_material_parameters,
    _dotnet_material_channel_components,
    _dotnet_material_normal_y_policy,
    _dotnet_resolved_texture_channels,
)
from cdmw.services.mesh_dotnet_material_payload import (
    _dotnet_manifest_resource_bindings,
)
from cdmw.services.mesh_dotnet_material_raw_channels import (
    _decode_synthesis_input_previews,
    _has_native_support_map,
    _input_value,
    _local_synthesis_dds_path,
    _native_support_map_channel,
    _relabel_deferred_raw_channel_notes,
)
from cdmw.services.mesh_dotnet_material_semantics import (
    _dotnet_material_semantic_contract,
    _source_file_stat_key,
)


# ``material_synthesis["skipped"]`` for a material its caller's budget refused.
MATERIAL_SYNTHESIS_BUDGET_SKIPPED = "output_budget"
_GENERATED_COLOR_CHANNELS = ("base", "albedo", "diffuse")
_GENERATED_LINEAR_CHANNELS = {
    "height",
    "metallic",
    "normal",
    "occlusion",
    "roughness",
    "specular",
}
_GENERATED_SUPPORT_CHANNELS = _GENERATED_LINEAR_CHANNELS - {"normal"}
_DOMINANT_EQUIPMENT_METAL_Q50_MIN = 0.35
_DOMINANT_EQUIPMENT_METAL_Q90_MIN = 0.40
_DOMINANT_EQUIPMENT_METAL_COVERAGE_MIN = 0.50
# Overriding an inferred leather handle requires substantially stronger evidence
# than promoting a generic equipment part.  These thresholds are below the
# conserved two-handed handle measurements while remaining far above the real
# one-handed leather handle response.
_DOMINANT_HANDLE_METAL_MEAN_MIN = 0.70
_DOMINANT_HANDLE_METAL_Q50_MIN = 0.70
_DOMINANT_HANDLE_METAL_Q90_MIN = 0.80
_DOMINANT_HANDLE_METAL_COVERAGE_MIN = 0.90
# A decoded metal channel this low across the whole submesh is positive evidence
# of a dielectric rather than an absence of evidence.
_DECODED_DIELECTRIC_Q90_MAX = 0.10
_DECODED_DIELECTRIC_COVERAGE_MAX = 0.04
_EQUIPMENT_FAMILY_METAL_REASONS = {
    "metal:armor_family_material_response",
    "metal:equipment_family_material_response",
    "metal:weapon_family_material_response",
}
_PACKED_SUBTYPE_CHANNELS = {
    "arm": {"metallic", "occlusion", "roughness"},
    "gltfmetallicroughness": {"metallic", "roughness"},
    "gltfspecularglossiness": {"roughness", "specular"},
    "metallicroughness": {"metallic", "roughness"},
    "mra": {"metallic", "occlusion", "roughness"},
    "orm": {"metallic", "occlusion", "roughness"},
    "rma": {"metallic", "occlusion", "roughness"},
    "specularglossiness": {"roughness", "specular"},
}
_SYNTHESIS_INPUT_SEMANTICS = {
    "detail_mask",
    "glossiness",
    "layer_mask",
    "mask",
    "material",
    "material_mask",
}

# The compositor remains authoritative for complete PAC material output.  These
# rows are only a lossless escape hatch for an exact owner-bound source map when
# the compositor produced no corresponding renderer-ready output.  Keep the
# allow-list deliberately narrower than the general preview resolver: layer
# masks, grime maps, and detail maps are ingredients, not standalone surfaces.
_DIRECT_FALLBACK_CHANNELS = {
    "base_color": ("base", "albedo", "diffuse"),
    "normal": ("normal",),
    "material": ("material",),
    "height": ("height",),
}
_DIRECT_FALLBACK_PARAMETER_KEYS = {
    "base_color": frozenset({"basecolortexture", "overlaycolortexture"}),
    "normal": frozenset({"normalmap", "normaltexture"}),
    "material": frozenset({"materialtexture"}),
    "height": frozenset({"displacementtexture", "heighttexture"}),
}
_DIRECT_FALLBACK_SEMANTICS = {
    "base_color": frozenset({"albedo", "base", "base_color", "color", "diffuse", "material"}),
    "normal": frozenset({"material", "normal"}),
    "material": frozenset(
        {"material", "material_response", "packed_material", "specular", "surface"}
    ),
    "height": frozenset({"displacement", "height", "material"}),
}
_DIRECT_FALLBACK_DISPOSITIONS = frozenset(
    {"", "direct", "layer_material_response", "promoted", "recorded"}
)


def _safe_int(value: object, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def _normalized_material_token(value: object) -> str:
    return "".join(
        character
        for character in str(value or "").strip().casefold()
        if character.isalnum()
    )


def _normalized_material_texture_path(value: object) -> str:
    return str(value or "").replace("\\", "/").strip().casefold()


def _material_texture_reference_matches(reference: object, resolved: object) -> bool:
    """Match an exact PAC name to its extracted, optionally hash-prefixed DDS."""

    reference_path = _normalized_material_texture_path(reference)
    resolved_path = _normalized_material_texture_path(resolved)
    if not reference_path or not resolved_path:
        return False
    if reference_path == resolved_path:
        return True
    reference_name = PurePosixPath(reference_path).name
    resolved_name = PurePosixPath(resolved_path).name
    return bool(reference_name) and (
        reference_name == resolved_name
        or resolved_name.endswith("_" + reference_name)
    )


def _exact_owner_direct_fallback_channels(
    raw_channels: Mapping[str, object],
    raw_contract: Mapping[str, object],
) -> dict[str, dict[str, object]]:
    """Describe exact direct DDS maps without flattening a PAC layer graph.

    The returned metadata is intentionally not part of ``resolved_channels``:
    consumers may use a row only to fill a missing compositor role.  Explicit
    PAC ownership, exact binding authority, a visible semantic, and the exact
    raw channel path all have to agree first.
    """

    source_contract = raw_contract.get("source_contract", {})
    if not isinstance(source_contract, Mapping):
        return {}
    bindings_value = source_contract.get("bindings", ())
    if not isinstance(bindings_value, (list, tuple)):
        return {}
    bindings = tuple(row for row in bindings_value if isinstance(row, Mapping))
    if not bindings:
        return {}

    channel_paths: dict[str, tuple[str, str]] = {}
    for role, candidates in _DIRECT_FALLBACK_CHANNELS.items():
        for channel in candidates:
            path = str(raw_channels.get(channel, "") or "").strip()
            if not path:
                continue
            candidate = Path(path)
            if candidate.suffix.casefold() != ".dds" or not candidate.is_file():
                continue
            channel_paths[role] = (channel, str(candidate))
            break
    if not channel_paths:
        return {}

    qualifying: dict[str, list[Mapping[str, object]]] = {}
    attributed_owners: set[int] = set()
    for role, (_channel, path) in channel_paths.items():
        for binding in bindings:
            parameter_key = _normalized_material_token(
                binding.get("parameter_key") or binding.get("parameter_name")
            )
            if parameter_key not in _DIRECT_FALLBACK_PARAMETER_KEYS[role]:
                continue
            authority = str(
                binding.get("binding_authority", "") or ""
            ).strip().casefold()
            if authority not in {"authoritative", "exact"}:
                continue
            disposition = str(
                binding.get("binding_disposition", "") or ""
            ).strip().casefold()
            if disposition not in _DIRECT_FALLBACK_DISPOSITIONS:
                continue
            semantic = str(binding.get("semantic", "") or "").strip().casefold()
            if semantic not in _DIRECT_FALLBACK_SEMANTICS[role]:
                continue
            if not any(
                _material_texture_reference_matches(reference, path)
                for reference in (
                    binding.get("source_reference", ""),
                    binding.get("transport_reference", ""),
                )
            ):
                continue
            owner = _safe_int(binding.get("owner_slot_index", -1), -1)
            if owner < 0:
                continue
            qualifying.setdefault(role, []).append(binding)
            attributed_owners.add(owner)

    declared_owner = _safe_int(source_contract.get("source_submesh_index", -1), -1)
    if declared_owner < 0:
        if len(attributed_owners) != 1:
            return {}
        effective_owner = next(iter(attributed_owners))
        owner_attribution = "unique_exact_binding_owner"
    else:
        effective_owner = declared_owner
        owner_attribution = "source_submesh_index"

    direct: dict[str, dict[str, object]] = {}
    for role, rows in qualifying.items():
        owned_rows = [
            row
            for row in rows
            if _safe_int(row.get("owner_slot_index", -1), -1) == effective_owner
        ]
        if not owned_rows:
            continue
        channel, path = channel_paths[role]
        binding = owned_rows[0]
        direct[role] = {
            "path": path,
            "source_channel": channel,
            "owner_slot_index": effective_owner,
            "owner_attribution": owner_attribution,
            "parameter_name": str(binding.get("parameter_name", "") or ""),
            "binding_authority": str(
                binding.get("binding_authority", "") or ""
            ),
            "binding_disposition": str(
                binding.get("binding_disposition", "") or ""
            ),
            "semantic": str(binding.get("semantic", "") or ""),
            "source_reference": str(
                binding.get("source_reference", "") or ""
            ),
        }
    return direct


def _source_contract_owned_wrapper_has_token(
    source_contract: object,
    token: str,
) -> bool:
    """Match an identity token only on the source submesh's PAC wrapper."""

    if not isinstance(source_contract, Mapping):
        return False
    source_submesh_index = _safe_int(
        source_contract.get("source_submesh_index", -1),
        -1,
    )
    if source_submesh_index < 0:
        return False
    normalized_token = str(token or "").strip().casefold()
    if not normalized_token:
        return False
    for wrapper in tuple(source_contract.get("wrappers", ()) or ()):
        if not isinstance(wrapper, Mapping) or _safe_int(
            wrapper.get("owner_slot_index", -1),
            -1,
        ) != source_submesh_index:
            continue
        for field in ("material_name", "part_name"):
            identity_tokens = "".join(
                character if character.isalnum() else " "
                for character in str(wrapper.get(field, "") or "").casefold()
            ).split()
            if normalized_token in identity_tokens:
                return True
    return False


def _texture_reference_with_suffix(texture: str, suffix: str) -> str:
    normalized = str(texture or "").replace("\\", "/").strip()
    if not normalized:
        return ""
    return normalized if Path(normalized).suffix else f"{normalized}{suffix}"


def _texture_reference_variant(texture: str, suffix: str) -> str:
    normalized = str(texture or "").replace("\\", "/").strip()
    if not normalized:
        return ""
    base = Path(normalized).stem if Path(normalized).suffix else normalized
    extension = Path(normalized).suffix or ".dds"
    return f"{base}{suffix}{extension}"


def _dotnet_texture_channels(texture: str) -> dict[str, object]:
    base = _texture_reference_with_suffix(texture, ".dds")
    return {
        "base": base,
        "albedo": base,
        "diffuse": base,
        "normal": _texture_reference_variant(texture, "_n"),
        "specular": _texture_reference_variant(texture, "_s"),
        "roughness": _texture_reference_variant(texture, "_r"),
        "metallic": _texture_reference_variant(texture, "_m"),
        "emissive": _texture_reference_variant(texture, "_e"),
        "height": _texture_reference_variant(texture, "_h"),
        "material": _texture_reference_variant(texture, "_mat"),
    }


def _link_or_copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _copy_dotnet_texture_channel_resources(
    channels: Mapping[str, str],
    package_dir: Path,
    copy_cache: dict[str, str],
) -> dict[str, str]:
    textures_dir = package_dir / "textures"
    result: dict[str, str] = {}
    for channel, value in channels.items():
        source = Path(str(value or "")).expanduser()
        if not source.is_file():
            continue
        cache_key = _source_file_stat_key(source)
        cached = copy_cache.get(cache_key)
        if cached:
            result[channel] = cached
            continue
        digest = hashlib.sha1(cache_key.encode("utf-8", errors="ignore")).hexdigest()[:10]
        target = textures_dir / f"{channel}_{digest}_{source.name}"
        if not target.is_file():
            _link_or_copy_file(source, target)
        relative = target.relative_to(package_dir).as_posix()
        copy_cache[cache_key] = relative
        result[channel] = relative
    return result


def _dotnet_material_slot_payload(slot: object, fallback_index: int) -> dict[str, object]:
    slot_map = slot if isinstance(slot, Mapping) else {}
    index = _safe_int(slot_map.get("index"), fallback_index)
    name = str(slot_map.get("name", "") or "").strip()
    texture = str(slot_map.get("texture", "") or "").strip()
    return {
        "index": index,
        "name": name,
        "texture": texture,
        "channels": _dotnet_texture_channels(texture),
    }


def _package_synthesis_inputs(
    source: object | None,
    raw_contract: Mapping[str, object],
) -> tuple[object, ...]:
    if source is None:
        return ()
    inputs = tuple(synthesize_material_texture_inputs(source))
    if not inputs:
        return ()
    # Rust's bounded preview snapshot keeps the authoritative PAC parameter
    # table once on the owning submesh and removes only exact copies from each
    # texture input.  The image combiner consumes input-local parameters, so
    # reattach that shared table ephemerally for synthesis.  A non-empty input
    # table is owner-specific and must remain authoritative.
    source_parameters = tuple(
        getattr(source, "preview_material_parameters", ()) or ()
    )
    if source_parameters:
        inputs = tuple(
            replace(item, material_parameters=source_parameters)
            if isinstance(item, PreviewMaterialTextureInput)
            and not tuple(getattr(item, "material_parameters", ()) or ())
            else item
            for item in inputs
        )
    if tuple(raw_contract.get("layer_bindings", ()) or ()):
        return inputs
    for item in inputs:
        semantic = str(
            _input_value(item, "semantic_type")
            or _input_value(item, "slot_kind")
            or ""
        ).strip().casefold()
        packed = tuple(_input_value(item, "packed_channels", ()) or ())
        layer_role = str(_input_value(item, "layer_role") or "").strip()
        layer_channel = str(_input_value(item, "layer_channel") or "").strip()
        binding_disposition = str(
            _input_value(item, "binding_disposition") or ""
        ).strip().casefold()
        direct_dispositions = {
            "diagnostic_only",
            "fallback_black",
            "fallback_flat_normal",
            "promoted",
            "recorded",
            "scalar_hint",
        }
        is_layer_input = bool(
            layer_channel
            or binding_disposition
            in {"layer_direction", "layer_flow", "layer_material_response", "layer_only"}
            or (layer_role and binding_disposition not in direct_dispositions)
        )
        if (
            semantic in _SYNTHESIS_INPUT_SEMANTICS
            or packed
            or is_layer_input
        ):
            return inputs
    return ()


def _decoded_base_alpha_summary(
    inputs: tuple[object, ...],
    *,
    cutoff: float,
) -> dict[str, object]:
    """Summarize a decoded color texture only for conservative alpha policy."""

    from cdmw.rendering.material_combiner_rules import _is_visible_color_input

    for item in inputs:
        if not isinstance(item, PreviewMaterialTextureInput) or not _is_visible_color_input(item):
            continue
        source = str(getattr(item, "preview_texture_path", "") or "").strip()
        if not source:
            continue
        local_path = QUrl(source).toLocalFile() or source
        image = QImage(local_path)
        if image.isNull() or not image.hasAlphaChannel():
            continue
        image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        width = int(image.width())
        height = int(image.height())
        if width <= 0 or height <= 0:
            continue
        step = 1
        while ((width + step - 1) // step) * ((height + step - 1) // step) > 65_536:
            step += 1
        samples = [
            image.pixelColor(x, y).alphaF()
            for y in range(0, height, step)
            for x in range(0, width, step)
        ]
        if not samples:
            continue
        samples.sort()
        q90 = samples[min(len(samples) - 1, int((len(samples) - 1) * 0.90))]
        resolved_cutoff = max(0.0, min(1.0, float(cutoff)))
        coverage = sum(value >= resolved_cutoff for value in samples) / len(samples)
        return {
            "source_texture_name": Path(local_path).name,
            "sample_count": len(samples),
            "alpha_q90": round(float(q90), 6),
            "coverage_at_cutoff": round(float(coverage), 6),
            "cutoff": round(resolved_cutoff, 6),
        }
    return {}


def _decoded_linear_channel_summary(source: object) -> dict[str, object]:
    """Summarize a decoded scalar map without retaining its pixel payload."""

    reference = str(source or "").strip()
    if not reference:
        return {}
    local_path = QUrl(reference).toLocalFile() or reference
    image = QImage(local_path)
    if image.isNull():
        return {}
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    width = int(image.width())
    height = int(image.height())
    if width <= 0 or height <= 0:
        return {}
    step = 1
    while ((width + step - 1) // step) * ((height + step - 1) // step) > 65_536:
        step += 1
    samples = [
        image.pixelColor(x, y).redF()
        for y in range(0, height, step)
        for x in range(0, width, step)
    ]
    if not samples:
        return {}
    samples.sort()
    q50 = samples[min(len(samples) - 1, int((len(samples) - 1) * 0.50))]
    q90 = samples[min(len(samples) - 1, int((len(samples) - 1) * 0.90))]
    coverage = sum(value > 0.25 for value in samples) / len(samples)
    return {
        "source_texture_name": Path(local_path).name,
        "sample_count": len(samples),
        "mean": round(float(sum(samples) / len(samples)), 6),
        "q50": round(float(q50), 6),
        "q90": round(float(q90), 6),
        "coverage_above_0_25": round(float(coverage), 6),
    }


def _refine_decoded_material_response(refined, metallic_summary, generated, synthesis):
    if not str(refined.get("material_category_reason", "") or "").strip():
        # A blank reason left every generic classification unauditable: there was
        # no way to tell a part the decoded maps confirm is a dielectric from one
        # nothing is known about.  The synthesized metal channel answers that
        # directly, so record what it showed.
        if isinstance(metallic_summary, Mapping) and "metallic" in generated:
            coverage = float(metallic_summary.get("coverage_above_0_25", 0.0) or 0.0)
            q90 = float(metallic_summary.get("q90", 0.0) or 0.0)
            if q90 <= _DECODED_DIELECTRIC_Q90_MAX and coverage <= _DECODED_DIELECTRIC_COVERAGE_MAX:
                refined["material_category_reason"] = (
                    "generic:decoded_metal_channel_confirms_dielectric"
                )
                # Data-backed, so it should outrank a bare naming guess.
                refined["material_category_confidence"] = max(
                    float(refined.get("material_category_confidence", 0.0) or 0.0),
                    0.70,
                )
            else:
                refined["material_category_reason"] = (
                    "generic:decoded_metal_channel_is_mixed"
                )
        elif generated & _GENERATED_SUPPORT_CHANNELS:
            # Synthesis ran and emitted support maps but dropped metalness, which
            # it only does when the metal peak is essentially zero.  That absence
            # is itself a dielectric reading, not a gap in knowledge.
            refined["material_category_reason"] = (
                "generic:decoded_metal_channel_absent_confirms_dielectric"
            )
            refined["material_category_confidence"] = max(
                float(refined.get("material_category_confidence", 0.0) or 0.0),
                0.70,
            )
        else:
            refined["material_category_reason"] = "generic:no_decoded_material_maps"

    alpha_summary = synthesis.get("base_alpha_summary")
    if (
        isinstance(alpha_summary, Mapping)
        and str(refined.get("alpha_mode", "") or "").strip().casefold() == "cutout"
        and str(refined.get("alpha_authority", "") or "").strip().casefold() == "inferred"
    ):
        cutoff = float(refined.get("alpha_cutoff", 0.5) or 0.5)
        q90 = float(alpha_summary.get("alpha_q90", 1.0) or 0.0)
        coverage = float(alpha_summary.get("coverage_at_cutoff", 1.0) or 0.0)
        if q90 <= cutoff and coverage <= 0.10:
            refined["alpha_mode"] = "opaque"
            refined["alpha_cutoff"] = 0.5
            refined["alpha_authority"] = "inferred_fallback"
            refined["alpha_reason"] = (
                "inferred hair cutout would discard at least 90% of the decoded color texture; "
                "opaque card fallback retained"
            )


def _refine_synthesized_material_contract(
    semantic_contract: Mapping[str, object],
    synthesis: Mapping[str, object],
    *,
    source_asset_path: str = "",
) -> dict[str, object]:
    """Apply evidence available only after shared material-map synthesis."""

    refined = dict(semantic_contract)
    generated = {
        str(value or "").strip().casefold()
        for value in tuple(synthesis.get("generated_channels", ()) or ())
    }
    metallic_summary = synthesis.get("metallic_summary")
    dominant_metal = (
        "metallic" in generated
        and isinstance(metallic_summary, Mapping)
        and float(metallic_summary.get("q50", 0.0) or 0.0)
        >= _DOMINANT_EQUIPMENT_METAL_Q50_MIN
        and float(metallic_summary.get("q90", 0.0) or 0.0)
        >= _DOMINANT_EQUIPMENT_METAL_Q90_MIN
        and float(metallic_summary.get("coverage_above_0_25", 0.0) or 0.0)
        >= _DOMINANT_EQUIPMENT_METAL_COVERAGE_MIN
    )
    dominant_handle_metal = (
        dominant_metal
        and isinstance(metallic_summary, Mapping)
        and float(metallic_summary.get("mean", 0.0) or 0.0)
        >= _DOMINANT_HANDLE_METAL_MEAN_MIN
        and float(metallic_summary.get("q50", 0.0) or 0.0)
        >= _DOMINANT_HANDLE_METAL_Q50_MIN
        and float(metallic_summary.get("q90", 0.0) or 0.0)
        >= _DOMINANT_HANDLE_METAL_Q90_MIN
        and float(metallic_summary.get("coverage_above_0_25", 0.0) or 0.0)
        >= _DOMINANT_HANDLE_METAL_COVERAGE_MIN
    )
    source_category = str(
        refined.get("material_category", "") or ""
    ).strip().casefold()
    source_reason = str(
        refined.get("material_category_reason", "") or ""
    ).strip()
    normalized_source_path = str(source_asset_path or "").replace("\\", "/").casefold()
    source_contract = refined.get("source_contract")
    source_conservation = (
        source_contract.get("binding_conservation", {})
        if isinstance(source_contract, Mapping)
        else {}
    )
    authoritative_pac_graph = (
        isinstance(source_contract, Mapping)
        and str(source_contract.get("source_kind", "") or "").strip().casefold()
        == "pac_xml"
        and isinstance(source_conservation, Mapping)
        and source_conservation.get("conserved") is True
    )
    equipment_path = any(
        family_token in normalized_source_path
        for family_token in ("/armor/", "/equipment/", "/weapon/")
    )
    if (
        str(refined.get("shader_family", "") or "").strip().casefold()
        in {"standard", "standard_v2", "emissive_v2"}
        and source_category == "metal"
        and source_reason.casefold()
        in _EQUIPMENT_FAMILY_METAL_REASONS
    ):
        refined["material_category_pre_synthesis_reason"] = source_reason
        if dominant_metal:
            refined["material_category_confidence"] = 0.88
            refined["material_category_reason"] = (
                "metal:dominant_decoded_equipment_metal_channel"
            )
            refined["material_response_promoted"] = True
        else:
            refined["material_category"] = "generic"
            refined["material_category_confidence"] = 0.72 if "metallic" in generated else 0.68
            if "metallic" in generated:
                # Mixed leather/cloth and metal armor still keeps its decoded
                # per-pixel map; it must not receive a whole-submesh metal
                # fallback merely because the PAC lives in an armor slot.
                refined["material_category_reason"] = (
                    "generic:equipment_material_response_without_dominant_decoded_metal_channel"
                )
            else:
                refined["material_category_reason"] = (
                    "generic:equipment_material_response_without_decoded_metal_channel"
                )
            refined["material_response_promoted"] = False
    elif (
        str(refined.get("shader_family", "") or "").strip().casefold()
        in {"standard", "standard_v2", "emissive_v2"}
        and source_category == "leather"
        and source_reason.casefold() == "nonmetal:leather_token"
        and equipment_path
        and authoritative_pac_graph
        and _source_contract_owned_wrapper_has_token(source_contract, "handle")
        and dominant_handle_metal
    ):
        # ``handle`` normally denotes a leather grip and remains authoritative
        # for sparse/dielectric responses.  A conserved PAC wrapper plus a
        # uniformly dense decoded metal channel is stronger evidence for the
        # exceptional all-metal handle used by some equipment assets.
        refined["material_category_pre_synthesis_reason"] = source_reason
        refined["material_category"] = "metal"
        refined["material_category_confidence"] = 0.88
        refined["material_category_reason"] = (
            "metal:dominant_decoded_equipment_metal_channel"
        )
        refined["material_response_promoted"] = True
    elif (
        str(refined.get("shader_family", "") or "").strip().casefold()
        in {"standard", "standard_v2", "emissive_v2"}
        and source_category == "generic"
        and source_reason.casefold() in {"", "generic:no_strong_material_token"}
        and (equipment_path or authoritative_pac_graph)
        and dominant_metal
    ):
        # A generic part name such as ``...Sword_0036`` deliberately carries
        # no lexical metal promise.  An owning equipment path or a conserved
        # PAC material graph plus a dense synthesized metal map is stronger
        # post-synthesis evidence and does not affect named cloth/leather/
        # handle categories or sparse mixed-material maps.
        refined["material_category_pre_synthesis_reason"] = source_reason
        refined["material_category"] = "metal"
        refined["material_category_confidence"] = 0.88
        refined["material_category_reason"] = (
            "metal:dominant_decoded_pac_metal_channel"
            if authoritative_pac_graph and not equipment_path
            else "metal:dominant_decoded_equipment_metal_channel"
        )
        refined["material_response_promoted"] = True

    _refine_decoded_material_response(refined, metallic_summary, generated, synthesis)
    return refined


def _source_base_comes_from_layers(source: object | None) -> bool:
    """Whether Preview Core found no base and builds the visible color from layers."""

    overrides = getattr(source, "preview_native_material_overrides", None)
    quality = overrides.get("native_base_quality") if isinstance(overrides, Mapping) else None
    return bool(
        isinstance(quality, Mapping)
        and quality.get("missing") is True
        and quality.get("visible_layer_albedo_used") is True
    )


def _source_has_usable_tangents(source: object | None) -> bool:
    if source is None:
        return False
    explicit = getattr(source, "preview_tangents_usable", None)
    if explicit is not None:
        return bool(explicit)
    vertices = tuple(
        getattr(source, "vertices", ()) or getattr(source, "positions", ()) or ()
    )
    uvs = tuple(
        getattr(source, "uvs", ())
        or getattr(source, "texture_coordinates", ())
        or ()
    )
    return bool(vertices and len(vertices) == len(uvs))


def _local_combiner_path(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.casefold().startswith("file:"):
        return QUrl(text).toLocalFile()
    return text


def _normalized_support_channel(value: object) -> str:
    text = str(value or "").strip().casefold()
    if "=" in text:
        prefix, _, remainder = text.partition("=")
        if prefix.strip() in {"r", "g", "b", "a"} and remainder.strip():
            text = remainder.strip()
    normalized = text.replace("metalness", "metallic")
    normalized = {"ao": "occlusion", "glossiness": "roughness"}.get(
        normalized, normalized
    )
    return normalized if normalized in _GENERATED_SUPPORT_CHANNELS else ""


def _decoded_support_replacement_channels(
    inputs: tuple[object, ...],
    raw_contract: Mapping[str, object],
    combined: object,
) -> set[str]:
    decoded: set[str] = set()
    for item in inputs:
        decoded.update(
            channel
            for channel in (
                _normalized_support_channel(value)
                for value in tuple(_input_value(item, "packed_channels", ()) or ())
            )
            if channel
        )
        subtype_key = "".join(
            character
            for character in str(_input_value(item, "semantic_subtype") or "").casefold()
            if character.isalnum()
        )
        decoded.update(_PACKED_SUBTYPE_CHANNELS.get(subtype_key, ()))
        if _input_value(item, "layer_role") or _input_value(item, "layer_channel"):
            channel = _normalized_support_channel(
                _input_value(item, "semantic_type") or _input_value(item, "slot_kind")
            )
            if channel:
                decoded.add(channel)
    for binding in tuple(raw_contract.get("layer_bindings", ()) or ()):
        if not isinstance(binding, Mapping):
            continue
        channel = _normalized_support_channel(binding.get("slot"))
        if channel:
            decoded.add(channel)
    notes = tuple(
        str(note or "").strip().casefold()
        for note in tuple(getattr(combined, "notes", ()) or ())
    )
    if any(
        note.startswith(("material layer mask applied:", "material slots blended:"))
        for note in notes
    ):
        decoded.update(
            channel
            for channel in (
                _normalized_support_channel(value)
                for value in tuple(getattr(combined, "outputs", ()) or ())
            )
            if channel
        )
    return decoded


def _generated_channels(
    combined: object,
    raw_channels: Mapping[str, str],
    inputs: tuple[object, ...],
    raw_contract: Mapping[str, object],
) -> dict[str, str]:
    generated: dict[str, str] = {}
    synthesis_notes = tuple(
        str(note or "").strip().casefold()
        for note in tuple(getattr(combined, "notes", ()) or ())
    )
    layered_normal_is_authoritative = any(
        note.startswith("normal layers synthesized:")
        for note in synthesis_notes
    )
    base = _local_combiner_path(getattr(combined, "base_source", ""))
    raw_color_available = any(
        str(raw_channels.get(channel, "") or "").strip()
        for channel in _GENERATED_COLOR_CHANNELS
    )
    generated_albedo_is_authoritative = _combiner_generated_authoritative_albedo(
        {
            "notes": tuple(getattr(combined, "notes", ()) or ()),
            "outputs": tuple(getattr(combined, "outputs", ()) or ()),
        }
    )
    if base and (generated_albedo_is_authoritative or not raw_color_available):
        generated.update({channel: base for channel in _GENERATED_COLOR_CHANNELS})
    decoded_support_channels = _decoded_support_replacement_channels(
        inputs, raw_contract, combined
    )
    for source_field, channel in (
        ("normal_source", "normal"),
        ("roughness_source", "roughness"),
        ("metalness_source", "metallic"),
        ("specular_source", "specular"),
        ("height_source", "height"),
        ("occlusion_source", "occlusion"),
    ):
        path = _local_combiner_path(getattr(combined, source_field, ""))
        raw_channel_available = bool(str(raw_channels.get(channel, "") or "").strip())
        if not path:
            continue
        if (
            channel == "normal"
            and raw_channel_available
            and not layered_normal_is_authoritative
        ):
            continue
        if channel == "height" and _local_synthesis_dds_path(
            {"source_dds_path": raw_channels.get(channel, "")}
        ) is not None:
            continue
        if (
            channel in _GENERATED_SUPPORT_CHANNELS
            and raw_channel_available
            and channel not in decoded_support_channels
        ):
            continue
        generated[channel] = path
    return generated


def _synthesis_input_identity(item: object) -> str:
    for field in ("source_texture_path", "source_dds_path", "preview_texture_path"):
        value = str(_input_value(item, field) or "").replace("\\", "/").strip().casefold()
        if value:
            return value
    return ""


def _synthesis_input_channel(item: object) -> str:
    semantic = str(
        _input_value(item, "semantic_type") or _input_value(item, "slot_kind") or ""
    ).strip().casefold()
    if semantic in {"albedo", "base", "color", "diffuse"}:
        return "base"
    if semantic in {"detail", "detail_mask", "layer_mask", "mask", "material_mask"}:
        return "control"
    return semantic


def _material_synthesis_cache_key(
    source: object | None,
    raw_channels: Mapping[str, str],
    raw_contract: Mapping[str, object],
) -> str:
    """Identity for one combiner request, excluding submesh ownership metadata."""

    inputs = _package_synthesis_inputs(source, raw_contract)
    input_rows: list[object] = []
    for item in inputs:
        if is_dataclass(item):
            row = asdict(item)
        elif isinstance(item, Mapping):
            row = dict(item)
        else:
            row = {
                name: getattr(item, name)
                for name in getattr(PreviewMaterialTextureInput, "__dataclass_fields__", {})
                if hasattr(item, name)
            }
        if isinstance(row, dict):
            # These fields identify the owning row, not the decode/composition work.
            for metadata in ("material_name", "part_name", "owner_slot_index", "owner_wrapper_item_id"):
                row.pop(metadata, None)
        input_rows.append(row)
    payload = {
        "material": str(getattr(source, "material", "") or getattr(source, "name", "") or ""),
        "texture": str(getattr(source, "texture", "") or ""),
        "texture_flip_vertical": bool(getattr(source, "preview_texture_flip_vertical", False)),
        "alpha_mode": str(getattr(source, "preview_alpha_mode", "") or ""),
        "tangents_usable": _source_has_usable_tangents(source),
        "layered_base_only": _source_base_comes_from_layers(source),
        "normal_texture_strength": max(
            0.0,
            float(getattr(source, "preview_normal_texture_strength", 0.0) or 0.0),
        ),
        "raw_channels": sorted((str(key), str(value or "")) for key, value in raw_channels.items()),
        "alpha_cutoff": float(raw_contract.get("alpha_cutoff", 0.5) or 0.5),
        "alpha_authority": str(raw_contract.get("alpha_authority", "") or ""),
        "layer_bindings": tuple(raw_contract.get("layer_bindings", ()) or ()),
        "inputs": input_rows,
    }
    encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _layer_graph_is_source_identity(inputs: tuple[object, ...]) -> bool:
    """Return true only when every layer source reuses its owning base source."""

    baseline_sources: dict[str, set[str]] = {}
    for item in inputs:
        disposition = str(_input_value(item, "binding_disposition") or "").strip().casefold()
        channel = _synthesis_input_channel(item)
        identity = _synthesis_input_identity(item)
        parameter_key = "".join(
            character
            for character in str(_input_value(item, "parameter_name") or "").casefold()
            if character.isalnum()
        )
        is_baseline = disposition == "promoted" or (
            channel == "material"
            and parameter_key == "materialtexture"
            and disposition == "layer_material_response"
        )
        if is_baseline and channel and identity:
            baseline_sources.setdefault(channel, set()).add(identity)

    found_layer_source = False
    for item in inputs:
        disposition = str(_input_value(item, "binding_disposition") or "").strip().casefold()
        if disposition not in {"layer_material_response", "layer_only"}:
            continue
        channel = _synthesis_input_channel(item)
        if channel == "control":
            continue
        found_layer_source = True
        identity = _synthesis_input_identity(item)
        if not identity or identity not in baseline_sources.get(channel, set()):
            return False
    return found_layer_source


def _combiner_outputs_have_raw_channels(
    combined: object,
    raw_channels: Mapping[str, str],
) -> bool:
    outputs = {
        str(value or "").strip().casefold().replace("metalness", "metallic")
        for value in tuple(getattr(combined, "outputs", ()) or ())
        if str(value or "").strip()
    }
    if not outputs:
        return False
    for output in outputs:
        if output == "legacy_material":
            continue
        if output == "albedo":
            if not any(
                str(raw_channels.get(channel, "") or "").strip()
                for channel in _GENERATED_COLOR_CHANNELS
            ):
                return False
            continue
        if not str(raw_channels.get(output, "") or "").strip():
            return False
    return True


def _material_synthesis_result(
    combined, raw_channels, inputs, raw_contract, output_dir, deferred_raw_channel_labels,
    decoded_preview_input_count, decode_diagnostics, base_alpha_summary,
):
    generated = _generated_channels(combined, raw_channels, inputs, raw_contract)
    identity_noop = bool(
        not generated
        and tuple(raw_contract.get("layer_bindings", ()) or ())
        and _layer_graph_is_source_identity(inputs)
        and _combiner_outputs_have_raw_channels(combined, raw_channels)
    )
    if not generated:
        shutil.rmtree(output_dir, ignore_errors=True)
    channels = dict(raw_channels)
    decode_modes = {
        str(mode or "").strip().casefold()
        for mode in tuple(getattr(combined, "decode_modes", ()) or ())
        if str(mode or "").strip()
    }
    packed_material_path = str(
        raw_channels.get("material", "") or raw_channels.get("specular", "") or ""
    ).strip()
    if packed_material_path and decode_modes:
        if decode_modes & {"skin_material", "hair_material"} and "metallic" not in generated:
            if channels.get("metallic", "") == packed_material_path:
                channels.pop("metallic", None)
        if (
            decode_modes
            & {
                "hair_material",
                "standard_v2_material",
                "standard_v2_specular",
                "material_response",
                "static_multitextured_material",
            }
            and "occlusion" not in generated
        ):
            if channels.get("occlusion", "") == packed_material_path:
                channels.pop("occlusion", None)
    channels.update(generated)
    synthesis_notes = _relabel_deferred_raw_channel_notes(
        tuple(getattr(combined, "notes", ()) or ()),
        deferred_raw_channel_labels,
    )
    if identity_noop:
        synthesis_notes.append("material graph resolved as source-identity no-op")
    metadata: dict[str, object] = {
        "attempted": True,
        "succeeded": bool(generated) or identity_noop,
        "identity_noop": identity_noop,
        "outputs": list(tuple(getattr(combined, "outputs", ()) or ())),
        "generated_channels": sorted(generated),
        "decode_modes": list(tuple(getattr(combined, "decode_modes", ()) or ())),
        "notes": synthesis_notes,
        "texture_flip_vertical": bool(getattr(combined, "texture_flip_vertical", False)),
        "decoded_preview_input_count": int(decoded_preview_input_count),
        "decode_diagnostics": decode_diagnostics,
    }
    if base_alpha_summary:
        metadata["base_alpha_summary"] = base_alpha_summary
    metallic_summary = _decoded_linear_channel_summary(generated.get("metallic", ""))
    if metallic_summary:
        metadata["metallic_summary"] = metallic_summary
    if getattr(combined, "base_note", ""):
        metadata["base_note"] = str(combined.base_note)
    if generated.get("normal"):
        metadata["normal_strength"] = float(getattr(combined, "normal_strength", 0.0) or 0.0)
    if generated.get("height"):
        metadata["height_amount"] = float(getattr(combined, "height_amount", 0.0) or 0.0)
    return channels, metadata, tuple(sorted(generated))


def _synthesize_dotnet_material_channels(
    source: object | None,
    raw_channels: Mapping[str, str],
    raw_contract: Mapping[str, object],
    *,
    output_dir: Path,
    batch_index: int,
    cancelled: Callable[[], bool] | None,
    support_map_max_dimension: int = 256,
    requested_output_channels: frozenset[str] | None = None,
    bake_layers_at_canvas: bool = False,
) -> tuple[dict[str, str], dict[str, object], tuple[str, ...]]:
    inputs = _package_synthesis_inputs(source, raw_contract)
    normalized_requested_outputs = (
        None
        if requested_output_channels is None
        else frozenset(
            "metalness"
            if str(channel or "").strip().casefold() == "metallic"
            else str(channel or "").strip().casefold()
            for channel in requested_output_channels
            if str(channel or "").strip()
        )
    )
    base_output_requested = bool(
        normalized_requested_outputs is None
        or normalized_requested_outputs & {"base", "albedo", "diffuse"}
    )
    if not base_output_requested:
        # A native compositor may have already produced the exact base layer.
        # Its color inputs cannot contribute to normal or scalar support maps,
        # so avoid decoding them again for a result this caller will discard.
        required_mask_ids = {
            id(item) for item in _mask_inputs_for_albedo(inputs).values()
        }
        inputs = tuple(
            item
            for item in inputs
            if _synthesis_input_channel(item) != "base"
            or id(item) in required_mask_ids
        )
    inputs = tuple(
        item
        for item in inputs
        if not (
            _synthesis_input_channel(item) == "height"
            and (
                str(_input_value(item, "layer_role") or "").strip().casefold()
                in {"damage", "detail", "grime", "layer"}
                or any(
                    token
                    in str(_input_value(item, "parameter_name") or "")
                    .strip()
                    .casefold()
                    for token in ("detail", "damage", "grime")
                )
            )
        )
    )
    # A resident raw height DDS is already the renderer's authoritative height
    # resource. When a normal is resident too, the combiner cannot derive any
    # additional channel from that height input: it only writes a PNG that
    # _generated_channels intentionally discards again. Avoid decoding and
    # scanning that full map on the cold editor-open path.
    if (
        _local_synthesis_dds_path({"source_dds_path": raw_channels.get("height", "")})
        is not None
        and str(raw_channels.get("normal", "") or "").strip()
    ):
        inputs = tuple(item for item in inputs if _synthesis_input_channel(item) != "height")
    if not inputs:
        return dict(raw_channels), {"attempted": False, "succeeded": False}, ()
    if cancelled is not None and cancelled():
        return dict(raw_channels), {
            "attempted": False,
            "succeeded": False,
            "skipped": "cancelled",
        }, ()
    try:
        decode_diagnostics: dict[str, object] = {}
        (
            inputs,
            decoded_preview_input_count,
            deferred_raw_channel_labels,
            decode_diagnostics,
        ) = _decode_synthesis_input_previews(
            inputs,
            raw_channels,
            cancelled=cancelled,
            support_map_max_dimension=support_map_max_dimension,
        )
        base_alpha_summary = (
            _decoded_base_alpha_summary(
                inputs,
                cutoff=float(raw_contract.get("alpha_cutoff", 0.5) or 0.5),
            )
            if str(raw_contract.get("alpha_mode", "") or "").strip().casefold() == "cutout"
            and str(raw_contract.get("alpha_authority", "") or "").strip().casefold()
            == "inferred"
            else {}
        )
        combined = combine_preview_material(
            SimpleNamespace(
                material_name=str(getattr(source, "material", "") or getattr(source, "name", "") or ""),
                texture_name=str(getattr(source, "texture", "") or ""),
                texture_flip_vertical=bool(getattr(source, "preview_texture_flip_vertical", False)),
                material_texture_inputs=inputs,
                alpha_mode=str(getattr(source, "preview_alpha_mode", "") or ""),
                tangents_usable=_source_has_usable_tangents(source),
                normal_texture_strength=max(
                    0.0, float(getattr(source, "preview_normal_texture_strength", 0.0) or 0.0)
                ),
            ),
            output_dir,
            batch_index,
            settings=MaterialPreviewCombinerSettings(
                normal_strength_floor=0.5,
                normal_strength_cap=1.0,
                height_amount=0.04,
                support_map_max_dimension=support_map_max_dimension,
                preserve_texture_orientation=True,
                requested_output_channels=normalized_requested_outputs,
                base_output_available=not base_output_requested,
                layered_base_only=_source_base_comes_from_layers(source),
                bake_layers_at_canvas=bake_layers_at_canvas,
            ),
            cancelled=cancelled,
        )
    except RunCancelled:
        shutil.rmtree(output_dir, ignore_errors=True)
        return dict(raw_channels), {
            "attempted": True,
            "succeeded": False,
            "skipped": "cancelled_during_synthesis",
        }, ()
    except Exception as exc:
        shutil.rmtree(output_dir, ignore_errors=True)
        return dict(raw_channels), {
            "attempted": True,
            "succeeded": False,
            "failure": f"{type(exc).__name__}: {exc}",
            "decode_diagnostics": decode_diagnostics,
        }, ()
    if cancelled is not None and cancelled():
        shutil.rmtree(output_dir, ignore_errors=True)
        return dict(raw_channels), {
            "attempted": True,
            "succeeded": False,
            "skipped": "cancelled_after_synthesis",
        }, ()
    return _material_synthesis_result(combined, raw_channels, inputs, raw_contract, output_dir, deferred_raw_channel_labels, decoded_preview_input_count, decode_diagnostics, base_alpha_summary)


def _resolved_synthesis_features(
    generated_channels: tuple[str, ...],
    raw_contract: Mapping[str, object],
    synthesis: Mapping[str, object],
) -> list[str]:
    features: list[str] = []
    if bool(synthesis.get("identity_noop", False)):
        features.append("preview_material_graph_identity")
    if tuple(raw_contract.get("layer_bindings", ()) or ()) and "base" in generated_channels:
        features.append("preview_material_graph_baked")
    if any(channel in _GENERATED_LINEAR_CHANNELS for channel in generated_channels):
        features.append("preview_support_maps_baked")
    return features


def _apply_dark_neutral_pac_readability(
    parameters: dict[str, object],
    raw_contract: Mapping[str, object],
    generated_channels: tuple[str, ...],
) -> int:
    """Keep conserved dark-neutral PAC materials readable on the workbench."""

    if "base" not in generated_channels:
        return 0
    source_contract_value = raw_contract.get("source_contract")
    source_contract = (
        source_contract_value
        if isinstance(source_contract_value, Mapping)
        else {}
    )
    conservation_value = source_contract.get("binding_conservation")
    conservation = (
        conservation_value
        if isinstance(conservation_value, Mapping)
        else {}
    )
    if (
        str(source_contract.get("source_kind", "") or "").strip().casefold()
        != "pac_xml"
        or conservation.get("conserved") is not True
    ):
        return 0

    def color3(value: object) -> tuple[float, float, float]:
        if not isinstance(value, (list, tuple)) or len(value) < 3:
            return ()
        try:
            return tuple(max(0.0, min(2.0, float(component))) for component in value[:3])
        except (TypeError, ValueError, OverflowError):
            return ()

    base_tint = color3(parameters.get("base_tint_color"))
    texture_tint = color3(parameters.get("texture_tint"))
    if not base_tint or not texture_tint:
        return 0
    if max(abs(base_tint[index] - texture_tint[index]) for index in range(3)) > 0.015:
        return 0
    tint_luma = (
        (base_tint[0] * 0.299)
        + (base_tint[1] * 0.587)
        + (base_tint[2] * 0.114)
    )
    tint_chroma = max(base_tint) - min(base_tint)
    if tint_luma >= 0.44 or tint_chroma > 0.045:
        return 0
    try:
        tint_strength = float(parameters.get("base_tint_strength", 0.0) or 0.0)
    except (TypeError, ValueError, OverflowError):
        tint_strength = 0.0
    if tint_strength <= 0.001:
        return 0
    severity = max(0.0, min(1.0, (0.44 - tint_luma) / 0.20))
    shadow_lift = max(0, min(65, int(round(severity * 65.0))))
    if shadow_lift < 8:
        return 0
    parameters.setdefault("shadow_lift", shadow_lift)
    return int(parameters.get("shadow_lift", 0) or 0)


def _record_material_synthesis_evidence(raw_contract, semantic_contract, synthesis, resolved_features, generated, include_resources):
    remaining_unsupported = list(raw_contract["unsupported_features"])
    if (
        "shader_family_layer_graph" in remaining_unsupported
        and bool(synthesis.get("succeeded", False))
        and resolved_features
    ):
        remaining_unsupported.remove("shader_family_layer_graph")
    semantic_contract["unsupported_features"] = remaining_unsupported
    semantic_contract["resolved_features"] = resolved_features
    semantic_contract["synthesis_evidence"] = {
        "compiler": "canonical_mesh_dotnet_material_compiler",
        "generated_channels": list(generated),
        "resolved_features": list(resolved_features),
        "required_graph_compiled": bool(
            include_resources and "shader_family_layer_graph" not in remaining_unsupported
        ),
    }
    for channel in generated:
        semantic_contract["channel_authorities"][channel] = "synthesized_shared_combiner"
        semantic_contract["channel_color_spaces"][channel] = (
            "srgb" if channel in _GENERATED_COLOR_CHANNELS else "linear"
        )


def _discard_unresolved_synthesis_outputs(output_dir: Path, channels: Mapping[str, str]) -> None:
    """Free a material's per-layer combiner maps once its resolved maps exist."""

    if not output_dir.is_dir():
        return
    kept = set()
    for value in channels.values():
        try:
            kept.add(Path(str(value or "")).resolve())
        except (OSError, RuntimeError, ValueError):
            continue
    for path in [item for item in output_dir.rglob("*") if item.is_file() and not item.is_symlink()]:
        if path.resolve() not in kept:
            path.unlink(missing_ok=True)


def _dotnet_submesh_material_payload(
    submesh: object,
    fallback_index: int,
    *,
    source_submesh: object | None,
    source_asset_path: str,
    package_dir: Path,
    texture_copy_cache: dict[str, str],
    resource_payloads: dict[str, dict[str, object]],
    synthesis_cache: dict[str, tuple[dict[str, str], dict[str, object], tuple[str, ...]]],
    role: str,
    include_resources: bool,
    cancelled: Callable[[], bool] | None,
    support_map_max_dimension: int = 256,
    requested_output_channels: frozenset[str] | None = None,
    synthesis_admission: Callable[[int, object], bool] | None = None,
    bake_layers_at_canvas: bool = False,
    resolved_outputs_only: bool = False,
) -> dict[str, object]:
    submesh_map = submesh if isinstance(submesh, Mapping) else {}
    texture = str(submesh_map.get("texture", "") or "").strip()
    raw_channels = _dotnet_resolved_texture_channels(source_submesh)
    raw_contract = _dotnet_material_semantic_contract(
        source_submesh,
        raw_channels,
        source_asset_path=source_asset_path,
    )
    direct_fallback_channels = _exact_owner_direct_fallback_channels(
        raw_channels,
        raw_contract,
    )
    if include_resources:
        synthesis_key = _material_synthesis_cache_key(
            source_submesh,
            raw_channels,
            raw_contract,
        )
        if requested_output_channels is not None:
            synthesis_key += "|requested=" + ",".join(
                sorted(str(channel or "").strip().casefold() for channel in requested_output_channels)
            )
        cached_synthesis = synthesis_cache.get(synthesis_key)
        if cached_synthesis is None:
            if synthesis_admission is not None and not synthesis_admission(
                fallback_index, source_submesh
            ):
                # The caller's output budget is spent: keep the raw bindings.
                # Caching the refusal keeps repeated materials consistent.
                resolved_channels, synthesis, generated = (
                    dict(raw_channels),
                    {
                        "attempted": False,
                        "succeeded": False,
                        "skipped": MATERIAL_SYNTHESIS_BUDGET_SKIPPED,
                    },
                    (),
                )
            else:
                output_dir = package_dir / "material_synthesis" / f"submesh_{fallback_index:03d}"
                resolved_channels, synthesis, generated = _synthesize_dotnet_material_channels(
                    source_submesh,
                    raw_channels,
                    raw_contract,
                    output_dir=output_dir,
                    batch_index=fallback_index,
                    cancelled=cancelled,
                    support_map_max_dimension=support_map_max_dimension,
                    requested_output_channels=requested_output_channels,
                    bake_layers_at_canvas=bake_layers_at_canvas,
                )
                if resolved_outputs_only:
                    _discard_unresolved_synthesis_outputs(output_dir, resolved_channels)
            synthesis_cache[synthesis_key] = (
                copy.deepcopy(resolved_channels),
                copy.deepcopy(synthesis),
                tuple(generated),
            )
        else:
            resolved_channels, synthesis, generated = copy.deepcopy(cached_synthesis)
        if cancelled is not None and cancelled():
            raise RunCancelled("Mesh .NET material package synthesis cancelled.")
        semantic_contract = _dotnet_material_semantic_contract(
            source_submesh,
            resolved_channels,
            source_asset_path=source_asset_path,
        )
        semantic_contract = _refine_synthesized_material_contract(
            semantic_contract,
            synthesis,
            source_asset_path=source_asset_path,
        )
        resolved_features = _resolved_synthesis_features(generated, raw_contract, synthesis)
    else:
        resolved_channels = {}
        synthesis = {
            "attempted": False,
            "succeeded": False,
            "reason": "textures_on_demand",
        }
        generated = ()
        semantic_contract = _dotnet_material_semantic_contract(
            source_submesh,
            resolved_channels,
            source_asset_path=source_asset_path,
        )
        resolved_features = ()
    _record_material_synthesis_evidence(raw_contract, semantic_contract, synthesis, resolved_features, generated, include_resources)
    submesh_index = _safe_int(submesh_map.get("submesh_index"), fallback_index)
    if include_resources and not resolved_outputs_only:
        packaged_channels = _copy_dotnet_texture_channel_resources(
            resolved_channels, package_dir, texture_copy_cache
        )
        concrete_channels = {
            channel: resolved_channels[channel]
            for channel in packaged_channels
            if channel in resolved_channels
        }
        resource_channels, resources = _dotnet_manifest_resource_bindings(
            concrete_channels,
            packaged_channels,
            source=source_submesh,
            source_asset_path=source_asset_path,
            submesh_index=submesh_index,
            role=role,
        )
        generated_paths = {resolved_channels[channel] for channel in generated}
        for resource in resources.values():
            if str(resource.get("source_reference", "") or "") in generated_paths:
                resource["semantic_authority"] = "synthesized_shared_combiner"
        for resource_id, resource in resources.items():
            resource_payloads.setdefault(resource_id, resource)
    else:
        packaged_channels = {}
        resource_channels = {}
    components = {
        channel: component
        for channel, component in _dotnet_material_channel_components(source_submesh).items()
        if channel in resolved_channels
        or (channel == "layer_mask" and ("layer_mask" in resolved_channels or "mask" in resolved_channels))
    }
    for channel in generated:
        if channel in _GENERATED_LINEAR_CHANNELS and channel != "normal":
            components[channel] = "r"
    parameters = _dotnet_initial_material_parameters(source_submesh, resolved_channels)
    dark_neutral_shadow_lift = _apply_dark_neutral_pac_readability(
        parameters,
        raw_contract,
        generated,
    )
    if dark_neutral_shadow_lift > 0:
        synthesis.setdefault("notes", []).append(
            f"pac dark-neutral readability:shadow_lift={dark_neutral_shadow_lift}"
        )
    if "base_tint_metallic" in parameters:
        parameters["base_tint_metallic"] = (
            str(semantic_contract.get("material_category", "") or "").strip().casefold()
            == "metal"
        )
    return {
        "submesh_index": submesh_index,
        "name": str(submesh_map.get("name", "") or "").strip(),
        "material_slot_index": _safe_int(submesh_map.get("material_slot_index"), fallback_index),
        "material": str(submesh_map.get("material", "") or "").strip(),
        "texture": texture,
        "channels": _dotnet_texture_channels(texture),
        "raw_resolved_channels": raw_channels,
        "direct_fallback_channels": direct_fallback_channels,
        "resolved_channels": resolved_channels,
        "packaged_channels": packaged_channels,
        "resource_channels": resource_channels,
        "texture_flip_vertical": (
            bool(synthesis.get("texture_flip_vertical", False))
            if generated
            else bool(getattr(source_submesh, "preview_texture_flip_vertical", False))
        ),
        "normal_y_policy": (
            "preserve" if "normal" in generated else _dotnet_material_normal_y_policy(source_submesh)
        ),
        "channel_components": components,
        **semantic_contract,
        "raw_material_contract": raw_contract,
        "material_synthesis": synthesis,
        "parameters": parameters,
        "resolved_texture_count": len([value for value in resolved_channels.values() if value]),
        "packaged_texture_count": len(packaged_channels),
    }


def _material_manifest_inputs(
    mesh: ParsedMesh,
    sidecar_payload: Mapping[str, object],
) -> tuple[list[object], list[object], tuple[object, ...]]:
    source_submeshes = tuple(
        _canonical_dotnet_material_source(submesh, index)
        for index, submesh in enumerate(tuple(getattr(mesh, "submeshes", ()) or ()))
    )
    raw_slots = sidecar_payload.get("material_slots", [])
    slots = list(raw_slots) if isinstance(raw_slots, list) else []
    if not slots:
        slots = [
            {
                "index": index,
                "name": str(submesh.material or submesh.name or ""),
                "texture": str(submesh.texture or ""),
            }
            for index, submesh in enumerate(source_submeshes)
        ]
    raw_lods = sidecar_payload.get("lods", [])
    lods = list(raw_lods) if isinstance(raw_lods, list) else []
    first_lod = lods[0] if lods and isinstance(lods[0], Mapping) else {}
    raw_submeshes = first_lod.get("submeshes", []) if isinstance(first_lod, Mapping) else []
    submeshes = list(raw_submeshes) if isinstance(raw_submeshes, list) else []
    if not submeshes:
        submeshes = [
            {
                "submesh_index": _safe_int(
                    getattr(
                        submesh,
                        "submesh_index",
                        getattr(submesh, "source_submesh_index", index),
                    ),
                    index,
                ),
                "name": str(submesh.name or ""),
                "material_slot_index": _dotnet_material_slot_index(
                    submesh,
                    source_submeshes,
                    index,
                ),
                "material": str(submesh.material or ""),
                "texture": str(submesh.texture or ""),
            }
            for index, submesh in enumerate(source_submeshes)
        ]
    return slots, submeshes, source_submeshes


def _write_dotnet_material_manifest(
    path: Path,
    *,
    mesh: ParsedMesh,
    sidecar_payload: Mapping[str, object],
    material_signature: str,
    editable_submesh_count: int | None = None,
    include_resources: bool = True,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    payload = compile_mesh_dotnet_material_manifest(
        mesh,
        sidecar_payload=sidecar_payload,
        package_dir=path.parent,
        material_signature=material_signature,
        editable_submesh_count=editable_submesh_count,
        include_resources=include_resources,
        cancelled=cancelled,
    )
    atomic_write_text(path, json.dumps(payload, indent=2))


def compile_mesh_dotnet_material_manifest(
    mesh: ParsedMesh | object,
    *,
    sidecar_payload: Mapping[str, object] | None = None,
    package_dir: Path,
    material_signature: str,
    editable_submesh_count: int | None = None,
    role: str | None = None,
    submesh_index_offset: int = 0,
    absolute_resource_paths: bool = False,
    include_resources: bool = True,
    cancelled: Callable[[], bool] | None = None,
    support_map_max_dimension: int = 256,
    requested_synthesis_channels_by_submesh: Mapping[
        int, frozenset[str]
    ] | None = None,
    synthesis_admission: Callable[[int, object], bool] | None = None,
    resolved_outputs_only: bool = False,
    bake_layers_at_canvas: bool = False,
) -> dict[str, object]:
    """Compile the canonical initial/resident .NET material manifest.

    ``synthesis_admission`` is asked before each new material is synthesized;
    a refusal keeps that material's raw bindings and marks its row as skipped
    with ``MATERIAL_SYNTHESIS_BUDGET_SKIPPED``.

    ``resolved_outputs_only`` is for callers that read each row's
    ``resolved_channels`` directly: per-layer combiner maps are freed as soon as
    a material is resolved, and no packaged resource copies are written.
    """

    sidecar_payload = dict(sidecar_payload or {})
    slots, submeshes, source_submeshes = _material_manifest_inputs(mesh, sidecar_payload)
    texture_copy_cache: dict[str, str] = {}
    resource_payloads: dict[str, dict[str, object]] = {}
    synthesis_cache: dict[
        str,
        tuple[dict[str, str], dict[str, object], tuple[str, ...]],
    ] = {}
    source_asset_path = str(getattr(mesh, "path", "") or "").strip()
    submesh_payloads = []
    for index, submesh in enumerate(submeshes):
        requested_output_channels = None
        if requested_synthesis_channels_by_submesh is not None:
            requested = requested_synthesis_channels_by_submesh.get(index)
            if requested is not None:
                requested_output_channels = frozenset(
                    str(channel or "").strip().casefold()
                    for channel in requested
                    if str(channel or "").strip()
                )
        submesh_row = dict(submesh) if isinstance(submesh, Mapping) else submesh
        if isinstance(submesh_row, dict) and (
            str(role or "replacement") != "replacement" or submesh_index_offset
        ):
            submesh_row["submesh_index"] = max(0, int(submesh_index_offset)) + index
        effective_role = (
            str(role or "")
            if role is not None
            else (
                "original_reference"
                if editable_submesh_count is not None and index >= int(editable_submesh_count)
                else "replacement"
            )
        )
        submesh_payloads.append(
            _dotnet_submesh_material_payload(
                submesh_row,
                index,
                source_submesh=(source_submeshes[index] if index < len(source_submeshes) else None),
                source_asset_path=source_asset_path,
                package_dir=package_dir,
                texture_copy_cache=texture_copy_cache,
                resource_payloads=resource_payloads,
                synthesis_cache=synthesis_cache,
                role=effective_role,
                include_resources=include_resources,
                cancelled=cancelled,
                support_map_max_dimension=support_map_max_dimension,
                requested_output_channels=requested_output_channels,
                bake_layers_at_canvas=bake_layers_at_canvas,
                synthesis_admission=synthesis_admission,
                resolved_outputs_only=resolved_outputs_only,
            )
        )
    if absolute_resource_paths:
        for resource in resource_payloads.values():
            resource_path = Path(str(resource.get("path", "") or ""))
            if resource_path and not resource_path.is_absolute():
                resource["path"] = str((package_dir / resource_path).resolve())
    return {
        "format": "cdmw_mesh_dotnet_materials_v1",
        "renderer_authority": "dotnet_mesh_editor",
        "source": "mesh.cdmeta.json",
        "texture_channels": [
            "base",
            "normal",
            "specular",
            "roughness",
            "metallic",
            "emissive",
            "height",
            "material",
            "occlusion",
        ],
        "material_slots": [
            _dotnet_material_slot_payload(slot, index) for index, slot in enumerate(slots)
        ],
        "resources": [resource_payloads[key] for key in sorted(resource_payloads)],
        "submeshes": submesh_payloads,
        "fallbacks": {"base": "neutral_checker", "normal": "flat_normal", "emissive": "black"},
        "source_mesh": str(getattr(mesh, "path", "") or ""),
        "material_signature": str(material_signature or ""),
    }


__all__ = [
    "MATERIAL_SYNTHESIS_BUDGET_SKIPPED",
    "_copy_dotnet_texture_channel_resources",
    "_dotnet_texture_channels",
    "_write_dotnet_material_manifest",
    "compile_mesh_dotnet_material_manifest",
]
