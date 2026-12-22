"""Live textured preview rendering and disk cache for Blender Bridge browsing.

Reuses CDMW Full's own preview-package preparation (`cdmw-preview-core` /
`parsed_mesh_to_preview_model` + `build_or_lookup_rust_preview_package`) and
Rust `wgpu`/D3D12 offscreen renderer (`package_capture_v1` in a running GUI
window, or `cdmw_mesh_lab --capture-cdmw-preview-session` when headless).
All work runs off the UI thread and stays strictly read-only on game archives.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping

from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_bytes, atomic_write_json
from cdmw.models import RunCancelled

MAX_CACHE_FILES = 256
MAX_CACHE_BYTES = 64 * 1024 * 1024
DEFAULT_PREVIEW_SIZE = 512
DEFAULT_PREVIEW_BACKGROUND = "#6E727A"
CAPTURE_TIMEOUT_SECONDS = 30.0
_KEY_CLEAN = re.compile(r"[^0-9a-f]")
_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _normalize_hex_color(value: object) -> str:
    match = _HEX_COLOR_RE.match(str(value or "").strip())
    return f"#{match.group(1).upper()}" if match else ""


def _parse_hex_rgb(value: str) -> tuple[int, int, int] | None:
    norm = _normalize_hex_color(value)
    if not norm:
        return None
    return (int(norm[1:3], 16), int(norm[3:5], 16), int(norm[5:7], 16))


def _composite_fallback_background(image: Any, bmp_path: Path, target_hex: str) -> Any:
    """Replace an older renderer's near-black backdrop using the sibling part-id matte."""

    from collections import Counter
    from PIL import Image, ImageChops

    target_rgb = _parse_hex_rgb(target_hex)
    if target_rgb is None:
        return image
    w, h = image.size
    if w <= 0 or h <= 0:
        return image
    sample = image if image.mode in {"RGB", "RGBA"} else image.convert("RGBA")
    corners = [sample.getpixel(pt)[:3] for pt in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    if all(
        abs(c[0] - target_rgb[0]) <= 4 and abs(c[1] - target_rgb[1]) <= 4 and abs(c[2] - target_rgb[2]) <= 4
        for c in corners
    ):
        return image
    if not all(c[0] <= 16 and c[1] <= 18 and c[2] <= 22 for c in corners):
        return image
    part_id_path = bmp_path.with_name(f"{bmp_path.stem}-part-id.bmp")
    if not part_id_path.is_file():
        return image
    rgba = sample if sample.mode == "RGBA" else sample.convert("RGBA")
    with Image.open(part_id_path) as pid_raw:
        pid_rgb = pid_raw.convert("RGB")
        if pid_rgb.size != rgba.size:
            return rgba
        pid_corners = [
            pid_rgb.getpixel(pt) for pt in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))
        ]
        pid_bg = Counter(pid_corners).most_common(1)[0][0]
        diff = ImageChops.difference(pid_rgb, Image.new("RGB", pid_rgb.size, pid_bg)).convert("L")
        mask = diff.point(lambda p: 255 if p == 0 else 0)
        bg_layer = Image.new("RGBA", rgba.size, (*target_rgb, 255))
        return Image.composite(bg_layer, rgba, mask)


def _norm_path(path: object) -> str:
    return str(path or "").replace("\\", "/").strip("/").lower()


def _entry_fingerprint(entry: Any) -> str:
    if entry is None:
        return ""
    size = int(getattr(entry, "size", 0) or 0)
    offset = int(getattr(entry, "data_offset", 0) or 0)
    sha = str(getattr(entry, "prepared_sha256", "") or "")
    pamt = str(getattr(entry, "pamt_path", "") or "")
    return f"{size}:{offset}:{sha}:{pamt}"


def _format_summary(parts_count: int, tri_count: int, textured: bool, note: str = "") -> str:
    parts = [f"{parts_count} part(s)", f"{tri_count:,} tris", "textured" if textured else "geometry"]
    if note:
        parts.append(note)
    return " · ".join(parts)


class BlenderBridgePreviewRenderer:
    """Thread-safe, read-only offscreen preview renderer with bounded disk LRU cache."""

    def __init__(
        self,
        bodies: Any,
        catalog: Any,
        cache_root: Path | str,
        *,
        game_root: str = "",
        background_color: str = DEFAULT_PREVIEW_BACKGROUND,
        capture_fn: Callable[..., None] | None = None,
        package_builder: Callable[..., Any] | None = None,
    ) -> None:
        self.bodies = bodies
        self.catalog = catalog
        self.cache_root = Path(cache_root)
        self.game_root = str(game_root or "")
        self.background_color = _normalize_hex_color(background_color)
        self._capture_fn = capture_fn
        self._package_builder = package_builder
        self._cache_lock = threading.Lock()
        self.cache_root.mkdir(parents=True, exist_ok=True)

    def cache_key(
        self,
        kind: str,
        path: str,
        entry: Any = None,
        *,
        size: int = DEFAULT_PREVIEW_SIZE,
        yaw_degrees: float | None = None,
        pitch_degrees: float | None = None,
    ) -> str:
        payload = {
            "v": 2,
            "kind": str(kind or "mesh"),
            "path": _norm_path(path),
            "fp": _entry_fingerprint(entry),
            "size": int(size),
            "yaw": None if yaw_degrees is None else round(float(yaw_degrees), 2),
            "pitch": None if pitch_degrees is None else round(float(pitch_degrees), 2),
            "bg": self.background_color,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:24]

    def _cache_paths(self, key: str) -> tuple[Path, Path]:
        safe = _KEY_CLEAN.sub("", str(key).lower())[:32] or "preview"
        return self.cache_root / f"{safe}.png", self.cache_root / f"{safe}.json"

    def lookup_cached(
        self,
        kind: str,
        path: str,
        *,
        size: int = DEFAULT_PREVIEW_SIZE,
        yaw_degrees: float | None = None,
        pitch_degrees: float | None = None,
    ) -> dict[str, Any] | None:
        if kind == "animation":
            return None
        norm = _norm_path(path)
        entry = self.bodies.entry(norm) if self.bodies is not None else None
        key = self.cache_key(
            kind,
            norm,
            entry,
            size=int(size),
            yaw_degrees=yaw_degrees,
            pitch_degrees=pitch_degrees,
        )
        png_path, meta_path = self._cache_paths(key)
        with self._cache_lock:
            if not png_path.is_file() or not meta_path.is_file():
                return None
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                now = time.time()
                os.utime(png_path, (now, now))
                os.utime(meta_path, (now, now))
            except (OSError, ValueError):
                return None
            return {
                "ok": True,
                "key": key,
                "png_path": png_path,
                "summary": str(meta.get("summary") or ""),
                "backend": str(meta.get("backend") or "rust_wgpu"),
                "cached": True,
            }

    def _store_cache(self, key: str, png_bytes: bytes, meta: Mapping[str, Any]) -> Path:
        png_path, meta_path = self._cache_paths(key)
        with self._cache_lock:
            self.cache_root.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(png_path, png_bytes)
            atomic_write_json(meta_path, dict(meta))
            self._prune_cache_locked()
        return png_path

    def _prune_cache_locked(self) -> None:
        entries: list[tuple[float, int, Path, Path]] = []
        total_bytes = 0
        for png in self.cache_root.glob("*.png"):
            try:
                st = png.stat()
            except OSError:
                continue
            meta = png.with_suffix(".json")
            size = int(st.st_size) + (meta.stat().st_size if meta.is_file() else 0)
            total_bytes += size
            entries.append((float(st.st_mtime), size, png, meta))
        if len(entries) <= MAX_CACHE_FILES and total_bytes <= MAX_CACHE_BYTES:
            return
        entries.sort(key=lambda row: row[0])
        count = len(entries)
        for _mtime, size, png, meta in entries:
            if count <= MAX_CACHE_FILES and total_bytes <= MAX_CACHE_BYTES:
                break
            png.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            count -= 1
            total_bytes -= size

    def _check_stop(self, stop_event: Any) -> None:
        if stop_event is not None and getattr(stop_event, "is_set", lambda: False)():
            raise RunCancelled("Blender Bridge preview cancelled.")

    def _collect_mesh_dependencies(self, entry: Any) -> list[Any]:
        from cdmw.modding.pac_xml_profiles import parse_pac_xml_profile

        deps: list[Any] = []
        seen: set[str] = set()

        def _add(cand: Any) -> None:
            if cand is None:
                return
            norm = _norm_path(getattr(cand, "path", ""))
            if not norm or norm in seen:
                return
            seen.add(norm)
            deps.append(cand)

        _add(entry)
        norm = _norm_path(getattr(entry, "path", ""))
        sidecar_suffix = ".pami" if norm.endswith((".pam", ".pamlod")) else ".pac_xml"
        xml_candidates = []
        if "/model/" in norm:
            prop = norm.replace("/model/", "/modelproperty/", 1)
            xml_candidates.append(str(PurePosixPath(prop).with_suffix(sidecar_suffix)))
            if sidecar_suffix == ".pami":
                xml_candidates.append(str(PurePosixPath(prop).with_suffix(".pac_xml")))
        xml_candidates.append(str(PurePosixPath(norm).with_suffix(sidecar_suffix)))
        if sidecar_suffix == ".pami":
            xml_candidates.append(str(PurePosixPath(norm).with_suffix(".pac_xml")))

        xml_entry = None
        for cand_path in xml_candidates:
            found = self.bodies.entry(cand_path)
            if found is not None:
                xml_entry = found
                _add(found)
                break
        if xml_entry is not None:
            try:
                xml_text = self.bodies.read(xml_entry).decode("utf-8", errors="replace")
                report = parse_pac_xml_profile(xml_text, str(xml_entry.path))
                for wrapper in getattr(report, "wrappers", ()) or ():
                    for ref in getattr(wrapper, "texture_refs", ()) or ():
                        tex_path = _norm_path(getattr(ref, "texture_path", ""))
                        if not tex_path:
                            continue
                        tex_entry = self.bodies.entry(tex_path)
                        if tex_entry is None and tex_path.startswith("texture/"):
                            tex_entry = self.bodies.entry(tex_path[len("texture/"):])
                        _add(tex_entry)
            except Exception:  # noqa: BLE001 - preview core handles missing sidecar details gracefully
                pass
        return deps

    def _package_via_native_core(
        self,
        kind: str,
        primary_entry: Any,
        extra_entries: list[Any],
        *,
        stop_event: Any,
    ) -> tuple[Any, str] | None:
        from cdmw.domain.character_context import NativePreviewContextComponent
        from cdmw.models import ArchiveEntry, ModelPreviewRenderSettings
        from cdmw.rendering.dotnet_preview_package_cache import dotnet_preview_package_cache_budget
        from cdmw.rendering.native_preview_core import (
            find_native_preview_core_binary,
            run_native_preview_core_preview_job,
        )
        from cdmw.services.mesh_preview_material_source import _item_set_piece_package_root
        from cdmw.services.mesh_rust_preview_cache import build_or_lookup_rust_preview_package
        from cdmw.workers.archive_preview_native import native_preview_model_property_indices

        if not isinstance(primary_entry, ArchiveEntry) or find_native_preview_core_binary() is None:
            return None
        pamt_path = getattr(primary_entry, "pamt_path", None)
        if not pamt_path or not Path(str(pamt_path)).is_file():
            return None

        deps = self._collect_mesh_dependencies(primary_entry)
        components: list[NativePreviewContextComponent] = []
        for idx, extra in enumerate(extra_entries):
            if not isinstance(extra, ArchiveEntry):
                continue
            extra_deps = self._collect_mesh_dependencies(extra)
            deps.extend(d for d in extra_deps if d not in deps)
            components.append(
                NativePreviewContextComponent(
                    extra,
                    f"piece{idx + 1}",
                    Path(str(extra.path)).stem,
                    "authored",
                    1.0,
                    "",
                    tuple(extra_deps),
                    False,
                )
            )

        pkg_root = Path(self.game_root) if self.game_root and Path(self.game_root).is_dir() else _item_set_piece_package_root(primary_entry, None)
        settings = ModelPreviewRenderSettings(use_textures_by_default=True)
        model_paths = tuple(str(e.path) for e in (primary_entry, *extra_entries) if getattr(e, "path", ""))
        model_indices = native_preview_model_property_indices(deps, stop_event, model_paths=model_paths)
        native_cache = self.cache_root / "native_core"
        native_cache.mkdir(parents=True, exist_ok=True)
        from cdmw.core.helper_progress import (
            HELPER_INACTIVITY_TIMEOUT_SECONDS,
            HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
        )
        attempt = run_native_preview_core_preview_job(
            primary_entry,
            cache_root=native_cache,
            render_settings=settings,
            dependency_entries=tuple(deps),
            dependency_entries_complete=False,
            preview_context_components=tuple(components),
            model_property_indices=model_indices,
            package_root=pkg_root,
            timeout_seconds=25.0,
            stop_event=stop_event,
            use_service=True,
            inactivity_timeout_seconds=HELPER_INACTIVITY_TIMEOUT_SECONDS,
            max_total_timeout_seconds=HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
        )
        if not attempt.succeeded:
            return None
        max_b, tgt_b = dotnet_preview_package_cache_budget("balanced")
        rust_pkg_cache = self.cache_root / "rust_packages"
        rust_pkg_cache.mkdir(parents=True, exist_ok=True)
        pkg = build_or_lookup_rust_preview_package(
            attempt.package_path,
            cache_root=rust_pkg_cache,
            archive_identity=f"bb-preview:{kind}:{_norm_path(primary_entry.path)}",
            cache_mode="balanced",
            max_bytes=max_b,
            target_bytes=tgt_b,
            cancelled=(stop_event.is_set if stop_event is not None else None),
            metadata={"entry_path": str(primary_entry.path), "surface": "blender_bridge_preview"},
        )
        return pkg, ""

    def _package_via_python_model(
        self,
        kind: str,
        entries: list[Any],
        *,
        stop_event: Any,
    ) -> tuple[Any, str]:
        from cdmw.core.archive_mesh_import_scene_preview import parsed_mesh_to_preview_model
        from cdmw.modding.mesh_parser import ParsedMesh
        from cdmw.models import ModelPreviewRenderSettings
        from cdmw.rendering.dotnet_preview_package_cache import dotnet_preview_package_cache_budget
        from cdmw.rendering.model_preview_prepare import prepare_model_preview
        from cdmw.services.mesh_dotnet_material_state import set_dotnet_preview_texture_flip_vertical
        from cdmw.services.mesh_rust_preview_cache import build_or_lookup_rust_preview_package_from_model
        from cdmw.services.mesh_service import MeshService

        index = self.bodies.index()
        tex_dir = self.cache_root / "tex_cache"
        service = MeshService()
        combined_submeshes = []
        has_textures = False
        first_path = str(getattr(entries[0], "path", "") or "preview.pac")
        first_format = ""
        for entry in entries:
            self._check_stop(stop_event)
            raw = self.bodies.read(entry)
            if not raw:
                continue
            mesh = service.load_mesh_bytes(raw, str(entry.path), run_roundtrip=False)
            if not first_format:
                first_format = str(getattr(mesh, "format", "") or "")
            if self.catalog is not None and index is not None:
                self.catalog._attach_pac_xml_textures(entry, mesh, index, tex_dir)
            for sub in getattr(mesh, "submeshes", ()) or ():
                slots = dict(getattr(sub, "texture_slots", ()) or ())
                if slots:
                    has_textures = True
                    if "base" in slots and not getattr(sub, "preview_texture_path", ""):
                        sub.preview_texture_path = slots["base"]
                        sub.texture = slots["base"]
                    if "normal" in slots and not getattr(sub, "preview_normal_texture_path", ""):
                        sub.preview_normal_texture_path = slots["normal"]
                    if "material" in slots and not getattr(sub, "preview_material_texture_path", ""):
                        sub.preview_material_texture_path = slots["material"]
                    if "emissive" in slots and not getattr(sub, "preview_emissive_texture_path", ""):
                        sub.preview_emissive_texture_path = slots["emissive"]
                combined_submeshes.append(sub)
        if not combined_submeshes:
            raise ValueError(f"Could not decode preview geometry for {first_path}.")

        merged = ParsedMesh(
            path=first_path,
            format=first_format or ("pac" if first_path.lower().endswith(".pac") else "pam"),
            submeshes=combined_submeshes,
            total_vertices=sum(len(s.vertices or ()) for s in combined_submeshes),
            total_faces=sum(len(s.faces or ()) for s in combined_submeshes),
            has_uvs=any(bool(getattr(s, "uvs", None)) for s in combined_submeshes),
        )
        preview_model = parsed_mesh_to_preview_model(merged)
        for pmesh, sub in zip(getattr(preview_model, "meshes", ()) or (), combined_submeshes):
            for attr in (
                "preview_texture_path",
                "preview_normal_texture_path",
                "preview_material_texture_path",
                "preview_emissive_texture_path",
            ):
                val = str(getattr(sub, attr, "") or "")
                if val:
                    setattr(pmesh, attr, val)
        set_dotnet_preview_texture_flip_vertical(preview_model, False)
        settings = ModelPreviewRenderSettings(use_textures_by_default=True)
        prepared_model, _ = prepare_model_preview(
            preview_model,
            render_settings=settings,
            enable_material_combiner=False,
        )
        max_b, tgt_b = dotnet_preview_package_cache_budget("balanced")
        rust_pkg_cache = self.cache_root / "rust_packages"
        rust_pkg_cache.mkdir(parents=True, exist_ok=True)
        pkg = build_or_lookup_rust_preview_package_from_model(
            prepared_model,
            cache_root=rust_pkg_cache,
            archive_identity=f"bb-py-preview:{kind}:{_norm_path(first_path)}:{_entry_fingerprint(entries[0])}",
            cache_mode="balanced",
            max_bytes=max_b,
            target_bytes=tgt_b,
            cancelled=(stop_event.is_set if stop_event is not None else None),
            material_quality="direct",
            metadata={"entry_path": first_path, "surface": "blender_bridge_preview"},
        )
        summary = _format_summary(len(combined_submeshes), int(merged.total_faces), has_textures)
        return pkg, summary

    def _capture_package_bmp(
        self,
        manifest_path: Path,
        bmp_path: Path,
        report_path: Path,
        *,
        size: int,
        yaw_degrees: float | None,
        pitch_degrees: float | None,
        stop_event: Any,
    ) -> str:
        if self._capture_fn is not None:
            self._capture_fn(
                manifest_path,
                bmp_path,
                report_path,
                size=size,
                yaw_degrees=yaw_degrees,
                pitch_degrees=pitch_degrees,
                background_color=self.background_color,
                stop=stop_event,
            )
            return "custom"

        from cdmw.core.common import run_process_with_cancellation
        from cdmw.services.engine_capture import CaptureUnavailable, capture_in_engine
        from cdmw.services.mesh_rust_contract import resolve_rust_mesh_editor, validate_rust_mesh_editor_package

        try:
            capture_in_engine(
                manifest_path,
                bmp_path,
                report_path,
                size=int(size),
                yaw_degrees=yaw_degrees,
                pitch_degrees=pitch_degrees,
                background_color=self.background_color or None,
                stop=(stop_event.is_set if stop_event is not None else None),
                timeout=CAPTURE_TIMEOUT_SECONDS,
            )
            if bmp_path.is_file():
                return "resident_wgpu"
        except CaptureUnavailable:
            pass

        resolution = resolve_rust_mesh_editor()
        problem = validate_rust_mesh_editor_package(resolution)
        if problem:
            raise RuntimeError(f"Rust preview helper unavailable: {problem}.")
        args = [
            str(resolution.resolved_path),
            "--capture-cdmw-preview-session",
            str(manifest_path),
            "--capture-output",
            str(bmp_path),
            "--capture-report-json",
            str(report_path),
            "--capture-size",
            str(int(size)),
        ]
        if yaw_degrees is not None:
            args.extend(["--capture-yaw-degrees", f"{float(yaw_degrees):.2f}"])
        if pitch_degrees is not None:
            args.extend(["--capture-pitch-degrees", f"{float(pitch_degrees):.2f}"])
        if self.background_color:
            args.extend(["--capture-background", self.background_color])
        returncode, stdout, stderr = run_process_with_cancellation(
            args,
            timeout_seconds=CAPTURE_TIMEOUT_SECONDS,
            stop_event=stop_event,
        )
        if returncode != 0 or not bmp_path.is_file():
            tail = (stderr or stdout or "").strip()[-1000:]
            raise RuntimeError(tail or f"Offscreen preview capture exited with code {returncode}.")
        return "subprocess_wgpu"

    def _animation_summary(self, norm: str) -> dict[str, Any]:
        from tools.paa_motion import parse_paa

        entry = self.bodies.entry(norm)
        if entry is None:
            raise ValueError(f"{norm} was not found in the loaded archives.")
        raw = self.bodies.read(entry)
        if not raw:
            raise ValueError(f"{entry.path} is empty.")
        clip = parse_paa(raw, name=PurePosixPath(norm).stem)
        frames = max(1, int(getattr(clip, "frame_count", 1) or 1))
        duration = float(getattr(clip, "duration", 0.0) or 0.0)
        tracks = len(getattr(clip, "tracks", ()) or ())
        summary = f"Animation clip · {frames} frames ({duration:.2f}s) · {tracks} bone track(s)"
        return {
            "ok": True,
            "key": "",
            "png_path": None,
            "summary": summary,
            "backend": "animation_meta",
            "cached": False,
        }

    def render_preview(
        self,
        kind: str,
        path: str,
        *,
        size: int = DEFAULT_PREVIEW_SIZE,
        yaw_degrees: float | None = None,
        pitch_degrees: float | None = None,
        stop_event: Any = None,
    ) -> dict[str, Any]:
        from PIL import Image

        self._check_stop(stop_event)
        norm = _norm_path(path)
        if not norm:
            raise ValueError("Missing asset path for preview.")
        if kind == "animation":
            return self._animation_summary(norm)

        index = self.bodies.index() if self.bodies is not None else None
        if index is None:
            raise ValueError("Load the game archives in CDMW first.")
        if kind == "outfit":
            _name, rows = self.catalog.outfit_pieces(path)
            outfit = [entry for entry in (self.bodies.entry(row["path"]) for row in rows) if entry is not None]
            entry = outfit[0] if outfit else None
        else:
            entry = self.bodies.entry(norm)
        if entry is None:
            raise ValueError(f"{path} was not found in the loaded archives.")

        cached = self.lookup_cached(
            kind,
            norm,
            size=size,
            yaw_degrees=yaw_degrees,
            pitch_degrees=pitch_degrees,
        )
        if cached is not None:
            return cached

        self._check_stop(stop_event)
        if kind == "character":
            xml_bytes = self.bodies.read(entry)
            if not xml_bytes:
                raise ValueError(f"{entry.path} is empty.")
            xml_text = xml_bytes.decode("utf-8", errors="replace")
            entries = self.catalog._resolve_character_pac_entries(entry, index, xml_text)
            if not entries:
                raise ValueError(f"No character mesh components were resolved in {entry.path}.")
        else:
            entries = outfit if kind == "outfit" else [entry]

        key = self.cache_key(
            kind,
            norm,
            entry,
            size=int(size),
            yaw_degrees=yaw_degrees,
            pitch_degrees=pitch_degrees,
        )
        pkg = None
        summary = ""
        if self._package_builder is not None:
            pkg, summary = self._package_builder(kind, entries, stop_event=stop_event)
        else:
            native_res = self._package_via_native_core(
                kind,
                entries[0],
                entries[1:],
                stop_event=stop_event,
            )
            if native_res is not None:
                pkg, summary = native_res
            else:
                pkg, summary = self._package_via_python_model(kind, entries, stop_event=stop_event)

        self._check_stop(stop_event)
        capture_root = self.cache_root / "captures"
        capture_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="bb-cap-", dir=capture_root) as tmp_dir:
            tmp = Path(tmp_dir)
            bmp_path = tmp / "preview.bmp"
            report_path = tmp / "report.json"
            backend = self._capture_package_bmp(
                Path(pkg.manifest_path),
                bmp_path,
                report_path,
                size=int(size),
                yaw_degrees=yaw_degrees,
                pitch_degrees=pitch_degrees,
                stop_event=stop_event,
            )
            self._check_stop(stop_event)
            if not summary and report_path.is_file():
                try:
                    rep = json.loads(report_path.read_text(encoding="utf-8"))
                    part_count = int(
                        rep.get("material_ranges_rendered")
                        or len(rep.get("owner_coverage") or ())
                        or len(entries)
                    )
                    tri_count = int(rep.get("drawn_triangles") or rep.get("triangle_count") or 0)
                    textured = (
                        int(rep.get("texture_bound_materials") or rep.get("dds_textures_uploaded") or 0) > 0
                    )
                    if tri_count > 0:
                        summary = _format_summary(part_count, tri_count, textured)
                    else:
                        summary = f"{part_count} part(s) · {'textured' if textured else 'geometry'}"
                except (OSError, ValueError, TypeError):
                    summary = ""
            if not summary:
                summary = f"{len(entries)} part(s)"
            png_buf = io.BytesIO()
            with Image.open(bmp_path) as image:
                composited = _composite_fallback_background(image, bmp_path, self.background_color)
                if composited.mode not in {"RGB", "RGBA"}:
                    composited = composited.convert("RGBA")
                composited.save(png_buf, format="PNG", compress_level=1)
            png_bytes = png_buf.getvalue()

        cached_png = self._store_cache(
            key,
            png_bytes,
            {"path": norm, "kind": kind, "summary": summary, "backend": backend},
        )
        return {
            "ok": True,
            "key": key,
            "png_path": cached_png,
            "summary": summary,
            "backend": backend,
            "cached": False,
        }


__all__ = ["BlenderBridgePreviewRenderer", "DEFAULT_PREVIEW_BACKGROUND", "DEFAULT_PREVIEW_SIZE"]
