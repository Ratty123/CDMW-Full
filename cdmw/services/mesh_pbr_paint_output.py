"""Convert 3D-painted layered materials into Plain PBR `.pac_xml` + custom DDS mod outputs."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import threading
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
from PIL import Image

from cdmw.core.atomic_file import atomic_write_text
from cdmw.core.pac_xml_standard_material import (
    MaterialWrapper,
    PacXmlMaterialError,
    PlainMaterial,
    find_material_wrappers,
    rewrite_materials,
)
from cdmw.domain.archives.filters import active_archive_entry_for_virtual_path, archive_entry_game_root
from cdmw.domain.archives.mutation import ArchiveAddRequest, ArchivePatchRequest
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.textures.output import max_mips_for_size
from cdmw.models import ArchiveEntry
from cdmw.services.new_item_variants import xml_path as sidecar_xml_path_for_model

PBR_OVERRIDES_DIRNAME = "pbr_paint_overrides"
_MANIFEST_FILENAME = "overrides.json"


def _normalized(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().lower()


def _load_rgba_array(path: Path) -> np.ndarray:
    with Image.open(path) as img:
        return np.asarray(img.convert("RGBA"), dtype=np.uint8).copy()


def _save_rgba_png(path: Path, rgba: np.ndarray, *, rgb_only: bool = False) -> None:
    arr = np.asarray(rgba, dtype=np.uint8)
    image = Image.fromarray(arr[:, :, :3] if rgb_only else arr, mode="RGB" if rgb_only else "RGBA")
    image.save(path, format="PNG")


@dataclass(frozen=True, slots=True)
class BakedPbrMaterialOverride:
    """Self-contained baked PBR textures for one submesh material slot."""

    part_index: int
    part_name: str
    material_name: str
    resolution: int
    base_color_rgba: np.ndarray
    material_rgba: np.ndarray
    normal_rgba: np.ndarray | None = None
    emissive_rgba: np.ndarray | None = None
    has_cutout_alpha: bool = False
    normal_y_inverted: bool = False


@dataclass(frozen=True, slots=True)
class BakedPbrMaterialOutput:
    """Planned custom DDS outputs and `.pac_xml` wrapper rewrite for one submesh."""

    part_index: int
    wrapper_submesh_name: str
    base_path: str
    material_path: str
    normal_path: str
    emissive_path: str
    base_format: str
    mip_count: int
    override: BakedPbrMaterialOverride

    @property
    def plan_line(self) -> str:
        extras = []
        if self.normal_path:
            extras.append("normal")
        if self.emissive_path:
            extras.append("emissive")
        suffix = f" + {', '.join(extras)}" if extras else ""
        return (
            f"{self.wrapper_submesh_name}: Plain PBR ({self.override.resolution}px, "
            f"{self.base_format}, {self.mip_count} mips{suffix}) -> {self.base_path}"
        )


@dataclass(frozen=True, slots=True)
class BakedPbrMaterialPlan:
    """Validated plan for rewriting a model's `.pac_xml` and emitting custom DDS maps."""

    xml_entry: ArchiveEntry | None
    xml_path: str
    rewritten_xml_text: str
    outputs: tuple[BakedPbrMaterialOutput, ...]
    blocked: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def plan_lines(self) -> tuple[str, ...]:
        return tuple(output.plan_line for output in self.outputs) + tuple(
            f"Blocked: {reason}" for reason in self.blocked
        )


def _match_wrapper(
    override: BakedPbrMaterialOverride,
    wrappers: Sequence[MaterialWrapper],
    claimed: set[int],
) -> tuple[int, MaterialWrapper] | None:
    candidates = [
        override.part_name.strip(),
        override.material_name.strip(),
    ]
    for candidate in candidates:
        if not candidate:
            continue
        folded = candidate.casefold()
        for idx, wrapper in enumerate(wrappers):
            if idx not in claimed and wrapper.submesh_name.strip().casefold() == folded:
                return idx, wrapper
    # Fallback by normalized stem (stripping trailing _N dedupe suffix if any)
    for candidate in candidates:
        if not candidate:
            continue
        stem = re.sub(r"_\d+$", "", candidate.strip().casefold())
        for idx, wrapper in enumerate(wrappers):
            w_stem = re.sub(r"_\d+$", "", wrapper.submesh_name.strip().casefold())
            if idx not in claimed and stem and w_stem == stem:
                return idx, wrapper
    if 0 <= int(override.part_index) < len(wrappers) and int(override.part_index) not in claimed:
        idx = int(override.part_index)
        return idx, wrappers[idx]
    return None


def _custom_texture_prefix(mesh_path: str, part_index: int) -> str:
    norm_mesh = str(mesh_path or "").replace("\\", "/").strip("/")
    tex_base = (
        norm_mesh.replace("character/model/", "character/texture/")
        if norm_mesh.startswith("character/model/")
        else str(PurePosixPath(norm_mesh).parent / "pbr_paint" / PurePosixPath(norm_mesh).stem)
    )
    stem = str(PurePosixPath(tex_base).with_suffix("")).strip("/")
    return f"{stem}_cdmw_pbr_p{int(part_index)}"


def _resolve_xml_entry(
    mesh_entry: ArchiveEntry,
    expected_xml_path: str,
    entries_by_normalized_path: Mapping[str, Sequence[ArchiveEntry]] | None,
) -> ArchiveEntry | None:
    key = _normalized(expected_xml_path)
    if entries_by_normalized_path:
        pool = [item for item in entries_by_normalized_path.get(key, ()) if isinstance(item, ArchiveEntry)]
        found = active_archive_entry_for_virtual_path(pool)
        if found is not None:
            return found
    pamt_path = getattr(mesh_entry, "pamt_path", None)
    if pamt_path:
        try:
            from cdmw.services.mesh_layer_visibility import mounted_entries

            game_root = archive_entry_game_root(mesh_entry)
            found_map = mounted_entries(game_root, lambda path: _normalized(path) == key)
            entry = found_map.get(key)
            if isinstance(entry, ArchiveEntry):
                return entry
        except (OSError, ValueError):
            pass
    return None


def _read_xml_bytes(
    xml_entry: ArchiveEntry,
    read_entry: Callable[[ArchiveEntry], bytes] | None,
) -> bytes:
    if read_entry is not None:
        return bytes(read_entry(xml_entry))
    from cdmw.services.archive_read_service import read_archive_entry_data

    payload = read_archive_entry_data(xml_entry)
    return bytes(payload[0] if isinstance(payload, tuple) else payload)


def plan_baked_pbr_material_outputs(
    mesh_entry: ArchiveEntry,
    overrides: Sequence[BakedPbrMaterialOverride] | Mapping[int, BakedPbrMaterialOverride],
    entries_by_normalized_path: Mapping[str, Sequence[ArchiveEntry]] | None = None,
    *,
    read_entry: Callable[[ArchiveEntry], bytes] | None = None,
    parts_in_build: Iterable[str] | None = None,
) -> BakedPbrMaterialPlan:
    """Build a `.pac_xml` conversion plan and custom DDS destinations for baked PBR parts."""

    items = (
        list(overrides.values())
        if isinstance(overrides, Mapping)
        else list(overrides)
    )
    items.sort(key=lambda item: int(item.part_index))
    expected_xml = sidecar_xml_path_for_model(str(getattr(mesh_entry, "path", "") or "").replace("\\", "/"))
    if not items:
        return BakedPbrMaterialPlan(xml_entry=None, xml_path=expected_xml, rewritten_xml_text="", outputs=())

    kept = (
        {str(name).strip().casefold() for name in parts_in_build}
        if parts_in_build is not None
        else None
    )
    xml_entry = _resolve_xml_entry(mesh_entry, expected_xml, entries_by_normalized_path)
    if xml_entry is None:
        return BakedPbrMaterialPlan(
            xml_entry=None,
            xml_path=expected_xml,
            rewritten_xml_text="",
            outputs=(),
            blocked=(f"Material sidecar {expected_xml} was not found in the active archives.",),
        )

    try:
        xml_bytes = _read_xml_bytes(xml_entry, read_entry)
        xml_text = xml_bytes.decode("utf-8")
        wrappers = find_material_wrappers(xml_text)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return BakedPbrMaterialPlan(
            xml_entry=xml_entry,
            xml_path=expected_xml,
            rewritten_xml_text="",
            outputs=(),
            blocked=(f"Could not read {expected_xml}: {exc}",),
        )

    if not wrappers:
        return BakedPbrMaterialPlan(
            xml_entry=xml_entry,
            xml_path=expected_xml,
            rewritten_xml_text="",
            outputs=(),
            blocked=(f"No material wrappers found inside {expected_xml}.",),
        )

    claimed: set[int] = set()
    outputs: list[BakedPbrMaterialOutput] = []
    blocked: list[str] = []
    replacements: dict[str, PlainMaterial] = {}
    notes: list[str] = []

    for override in items:
        if kept is not None and override.part_name.strip():
            pname = override.part_name.strip().casefold()
            if pname not in kept and not any(k.startswith(f"{pname} (") for k in kept):
                continue
        matched = _match_wrapper(override, wrappers, claimed)
        if matched is None:
            label = override.part_name or override.material_name or f"Part {override.part_index + 1}"
            blocked.append(f"{label}: could not match a material wrapper inside {expected_xml}.")
            continue
        idx, wrapper = matched
        claimed.add(idx)

        h, w = int(override.base_color_rgba.shape[0]), int(override.base_color_rgba.shape[1])
        prefix = _custom_texture_prefix(str(mesh_entry.path), override.part_index)
        base_path = f"{prefix}_base.dds"
        mat_path = f"{prefix}_mat.dds"
        norm_path = f"{prefix}_norm.dds" if override.normal_rgba is not None else ""
        emissive_path = f"{prefix}_emissive.dds" if override.emissive_rgba is not None else ""

        raw_flag = wrapper.value("_renderSettingFlag")
        render_flag = (
            int(raw_flag)
            if raw_flag is not None and raw_flag.strip().lstrip("-").isdigit()
            else None
        )
        if override.has_cutout_alpha:
            render_flag = (render_flag or 0) | 1

        replacements[wrapper.submesh_name] = PlainMaterial(
            base=base_path,
            normal=norm_path,
            material=mat_path,
            emissive_texture=emissive_path,
            render_flag=render_flag,
        )
        outputs.append(
            BakedPbrMaterialOutput(
                part_index=override.part_index,
                wrapper_submesh_name=wrapper.submesh_name,
                base_path=base_path,
                material_path=mat_path,
                normal_path=norm_path,
                emissive_path=emissive_path,
                base_format="BC7_UNORM_SRGB" if override.has_cutout_alpha else "BC1_UNORM_SRGB",
                mip_count=max_mips_for_size(w, h),
                override=override,
            )
        )
        notes.append(
            f"{wrapper.submesh_name}: converted layered shader to Plain PBR ({w}x{h}) for 3D Paint."
        )

    if not outputs:
        return BakedPbrMaterialPlan(
            xml_entry=xml_entry,
            xml_path=expected_xml,
            rewritten_xml_text="",
            outputs=(),
            blocked=tuple(blocked),
        )

    try:
        rewritten = rewrite_materials(xml_text, replacements)
    except PacXmlMaterialError as exc:
        return BakedPbrMaterialPlan(
            xml_entry=xml_entry,
            xml_path=expected_xml,
            rewritten_xml_text="",
            outputs=(),
            blocked=(f"Failed rewriting {expected_xml}: {exc}",),
        )
    if rewritten.missing:
        blocked.append(
            f"Missing material wrapper(s) in {expected_xml}: {', '.join(rewritten.missing)}"
        )

    rewritten_xml = rewritten.text
    rgb_settings = _rgb_emission_settings(outputs)
    if rgb_settings:
        from cdmw.core.pac_xml_emission import rewrite_rgb_emission

        rewritten_xml = rewrite_rgb_emission(rewritten_xml, rgb_settings)

    return BakedPbrMaterialPlan(
        xml_entry=xml_entry,
        xml_path=expected_xml,
        rewritten_xml_text=rewritten_xml,
        outputs=tuple(outputs),
        blocked=tuple(blocked),
        notes=tuple(notes),
    )


def _rgb_emission_settings(outputs: Sequence[BakedPbrMaterialOutput]) -> dict[str, tuple[Any, str]]:
    from cdmw.domain.mesh.emission import RgbGlow

    return {
        item.wrapper_submesh_name: (
            RgbGlow(intensity=1.0, reveal=1.0, softness=0.1, inverse=False),
            "#FFFFFFFF",
        )
        for item in outputs
        if item.emissive_path
    }


def apply_baked_pbr_xml_patch(xml_text: str, plan: BakedPbrMaterialPlan) -> bytes:
    """Apply baked PBR PlainMaterial wrapper rewrites onto ``xml_text``, preserving prior edits."""

    if not plan.outputs:
        return xml_text.encode("utf-8")
    wrappers = find_material_wrappers(xml_text)
    replacements: dict[str, PlainMaterial] = {}
    for item in plan.outputs:
        wrapper = next((w for w in wrappers if w.submesh_name == item.wrapper_submesh_name), None)
        render_flag: int | None = None
        if wrapper is not None:
            raw_flag = wrapper.value("_renderSettingFlag")
            if raw_flag is not None and raw_flag.strip().lstrip("-").isdigit():
                render_flag = int(raw_flag)
        if item.override.has_cutout_alpha:
            render_flag = (render_flag or 0) | 1
        replacements[item.wrapper_submesh_name] = PlainMaterial(
            base=item.base_path,
            normal=item.normal_path,
            material=item.material_path,
            emissive_texture=item.emissive_path,
            render_flag=render_flag,
        )
    rewritten_xml = rewrite_materials(xml_text, replacements).text
    rgb_settings = _rgb_emission_settings(plan.outputs)
    if rgb_settings:
        from cdmw.core.pac_xml_emission import rewrite_rgb_emission

        rewritten_xml = rewrite_rgb_emission(rewritten_xml, rgb_settings)
    return rewritten_xml.encode("utf-8")


def _encode_single_dds(
    png_path: Path,
    dds_path: Path,
    rgba: np.ndarray,
    *,
    dds_format: str,
    mip_count: int,
    rgb_only: bool = False,
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
) -> bytes:
    from cdmw.core.texture_native import default_png_source_color_policy, encode_dds_with_directxtex

    raise_if_cancelled(stop_event, "Baked PBR texture encode cancelled.")
    h, w = int(rgba.shape[0]), int(rgba.shape[1])
    _save_rgba_png(png_path, rgba, rgb_only=rgb_only)
    report = encode_dds_with_directxtex(
        png_path,
        dds_path,
        dds_format=dds_format,
        width=w,
        height=h,
        mip_count=mip_count,
        source_color_policy=default_png_source_color_policy(dds_format),
        on_log=on_log,
        stop_event=stop_event,
    )
    raise_if_cancelled(stop_event, "Baked PBR texture encode cancelled.")
    if not report or not dds_path.is_file() or not dds_path.stat().st_size:
        raise RuntimeError(f"Failed encoding baked PBR DDS map {dds_path.name} ({dds_format}).")
    return dds_path.read_bytes()


def encode_baked_pbr_material_outputs(
    plan: BakedPbrMaterialPlan,
    work_root: Path,
    *,
    stop_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    encoder: Callable[..., bytes] | None = None,
) -> tuple[tuple[ArchivePatchRequest, ...], tuple[ArchiveAddRequest, ...]]:
    """Encode baked PBR maps into custom DDS `ArchiveAddRequest` entries + `.pac_xml` patch."""

    if not plan.outputs:
        return (), ()
    if plan.blocked:
        raise ValueError("; ".join(plan.blocked))
    if plan.xml_entry is None or not plan.rewritten_xml_text:
        raise ValueError("Baked PBR plan has no target .pac_xml sidecar.")

    from cdmw.core.pathc_format import PathcError, with_stored_mip_sizes
    from cdmw.services.dmm_send import _PLAIN_DDS_FLAGS

    encode_fn = encoder or _encode_single_dds
    Path(work_root).mkdir(parents=True, exist_ok=True)
    encode_dir = Path(tempfile.mkdtemp(prefix="baked_pbr_encode_", dir=str(work_root)))
    xml_pamt = Path(plan.xml_entry.pamt_path)

    def _dds_addition(target_path: str, dds_bytes: bytes) -> ArchiveAddRequest:
        try:
            normalized = with_stored_mip_sizes(dds_bytes)
        except PathcError:
            normalized = bytes(dds_bytes)
        return ArchiveAddRequest(xml_pamt, target_path, normalized, _PLAIN_DDS_FLAGS)

    additions: list[ArchiveAddRequest] = []
    try:
        for index, item in enumerate(plan.outputs):
            raise_if_cancelled(stop_event, "Baked PBR output cancelled.")
            ov = item.override
            base_bytes = encode_fn(
                encode_dir / f"p{index}_base.png",
                encode_dir / f"p{index}_base.dds",
                ov.base_color_rgba,
                dds_format=item.base_format,
                mip_count=item.mip_count,
                rgb_only=False,
                stop_event=stop_event,
                on_log=on_log,
            )
            additions.append(_dds_addition(item.base_path, base_bytes))

            mat_bytes = encode_fn(
                encode_dir / f"p{index}_mat.png",
                encode_dir / f"p{index}_mat.dds",
                ov.material_rgba,
                dds_format="BC7_UNORM",
                mip_count=item.mip_count,
                rgb_only=False,
                stop_event=stop_event,
                on_log=on_log,
            )
            additions.append(_dds_addition(item.material_path, mat_bytes))

            if item.normal_path and ov.normal_rgba is not None:
                norm_rgba = np.asarray(ov.normal_rgba, dtype=np.uint8)
                if ov.normal_y_inverted:
                    norm_rgba = norm_rgba.copy()
                    norm_rgba[:, :, 1] = 255 - norm_rgba[:, :, 1]
                norm_bytes = encode_fn(
                    encode_dir / f"p{index}_norm.png",
                    encode_dir / f"p{index}_norm.dds",
                    norm_rgba,
                    dds_format="BC5_UNORM",
                    mip_count=item.mip_count,
                    rgb_only=True,
                    stop_event=stop_event,
                    on_log=on_log,
                )
                additions.append(_dds_addition(item.normal_path, norm_bytes))

            if item.emissive_path and ov.emissive_rgba is not None:
                # Set reveal alpha/max-RGB compatibility while encoding lossless sRGB color via BC7_UNORM_SRGB.
                em_bytes = encode_fn(
                    encode_dir / f"p{index}_emissive.png",
                    encode_dir / f"p{index}_emissive.dds",
                    ov.emissive_rgba,
                    dds_format="BC7_UNORM_SRGB",
                    mip_count=item.mip_count,
                    rgb_only=True,
                    stop_event=stop_event,
                    on_log=on_log,
                )
                additions.append(_dds_addition(item.emissive_path, em_bytes))
    finally:
        if encode_dir.exists():
            shutil.rmtree(encode_dir, ignore_errors=True)

    patches = (ArchivePatchRequest(plan.xml_entry, plan.rewritten_xml_text.encode("utf-8")),)
    return patches, tuple(additions)


def save_baked_pbr_overrides(
    draft_root: Path,
    overrides: Mapping[int, BakedPbrMaterialOverride],
) -> Path | None:
    """Persist baked PBR overrides inside a document draft directory."""

    folder = Path(draft_root) / PBR_OVERRIDES_DIRNAME
    if not overrides:
        clear_baked_pbr_overrides(draft_root)
        return None
    folder.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for part_index, ov in sorted(overrides.items()):
        prefix = f"part_{int(part_index)}"
        base_file = f"{prefix}_base.png"
        mat_file = f"{prefix}_mat.png"
        _save_rgba_png(folder / base_file, ov.base_color_rgba)
        _save_rgba_png(folder / mat_file, ov.material_rgba)
        norm_file = ""
        if ov.normal_rgba is not None:
            norm_file = f"{prefix}_norm.png"
            _save_rgba_png(folder / norm_file, ov.normal_rgba)
        em_file = ""
        if ov.emissive_rgba is not None:
            em_file = f"{prefix}_emissive.png"
            _save_rgba_png(folder / em_file, ov.emissive_rgba)
        records.append({
            "part_index": int(ov.part_index),
            "part_name": ov.part_name,
            "material_name": ov.material_name,
            "resolution": int(ov.resolution),
            "base_file": base_file,
            "material_file": mat_file,
            "normal_file": norm_file,
            "emissive_file": em_file,
            "has_cutout_alpha": bool(ov.has_cutout_alpha),
            "normal_y_inverted": bool(ov.normal_y_inverted),
        })
    manifest = folder / _MANIFEST_FILENAME
    atomic_write_text(manifest, json.dumps({"version": 1, "overrides": records}, indent=2) + "\n")
    return manifest


def restore_baked_pbr_overrides(draft_root: Path) -> dict[int, BakedPbrMaterialOverride]:
    """Restore saved baked PBR overrides from a draft folder, if present."""

    folder = Path(draft_root) / PBR_OVERRIDES_DIRNAME
    manifest = folder / _MANIFEST_FILENAME
    if not manifest.is_file():
        return {}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    restored: dict[int, BakedPbrMaterialOverride] = {}
    for row in data.get("overrides", ()):
        try:
            part_index = int(row["part_index"])
            base = _load_rgba_array(folder / str(row["base_file"]))
            mat = _load_rgba_array(folder / str(row["material_file"]))
            norm = _load_rgba_array(folder / str(row["normal_file"])) if row.get("normal_file") else None
            em = _load_rgba_array(folder / str(row["emissive_file"])) if row.get("emissive_file") else None
            restored[part_index] = BakedPbrMaterialOverride(
                part_index=part_index,
                part_name=str(row.get("part_name", "") or ""),
                material_name=str(row.get("material_name", "") or ""),
                resolution=int(row.get("resolution", base.shape[1])),
                base_color_rgba=base,
                material_rgba=mat,
                normal_rgba=norm,
                emissive_rgba=em,
                has_cutout_alpha=bool(row.get("has_cutout_alpha", False)),
                normal_y_inverted=bool(row.get("normal_y_inverted", False)),
            )
        except (KeyError, OSError, TypeError, ValueError):
            continue
    return restored


def clear_baked_pbr_overrides(draft_root: Path | None) -> None:
    if draft_root is None:
        return
    folder = Path(draft_root) / PBR_OVERRIDES_DIRNAME
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)


__all__ = [
    "BakedPbrMaterialOutput",
    "BakedPbrMaterialOverride",
    "BakedPbrMaterialPlan",
    "PBR_OVERRIDES_DIRNAME",
    "clear_baked_pbr_overrides",
    "encode_baked_pbr_material_outputs",
    "plan_baked_pbr_material_outputs",
    "restore_baked_pbr_overrides",
    "save_baked_pbr_overrides",
]
