from __future__ import annotations

import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from cdmw.modding.mesh_native_core import find_native_mesh_core_binary
from cdmw.services.bundled_helper_availability import bundled_helper_path


ASSET_AUTHORING_DISCOVERY_SCHEMA = "cdmw_asset_authoring_discovery_v1"
ASSET_AUTHORING_SCENE_IMPORT_SCHEMA = "cdmw_asset_authoring_scene_import_v1"
ASSET_AUTHORING_MESH_HEALTH_SCHEMA = "cdmw_asset_authoring_mesh_health_v1"
ASSET_AUTHORING_SOURCE_IMAGE_SCHEMA = "cdmw_asset_authoring_source_image_v1"
ASSET_AUTHORING_UV_REPORT_SCHEMA = "cdmw_asset_authoring_uv_report_v1"
ASSET_AUTHORING_TANGENT_REPORT_SCHEMA = "cdmw_asset_authoring_tangent_report_v1"

_OPENIMAGEIO_SOURCE_SUFFIXES = frozenset({".psd", ".tga", ".exr", ".tif", ".tiff", ".ptx", ".ptex"})
# OpenImageIO is not part of the package (P16 decision 23). What each source
# format has without the user's own oiiotool:
OPENIMAGEIO_SOURCE_FALLBACKS: Mapping[str, str] = {
    ".exr": "none: needs your own OpenImageIO",
    ".ptx": "none: needs your own OpenImageIO",
    ".ptex": "none: needs your own OpenImageIO",
    ".psd": "Pillow reads the flattened image a .psd stores; layers need your own OpenImageIO",
    ".tga": "Pillow: Texture Workflow's Add Textures and the Texture Editor open it",
    ".tif": "Pillow: Texture Workflow's Add Textures opens it",
    ".tiff": "Pillow: Texture Workflow's Add Textures opens it",
}
_EXISTING_IMAGE_WORKFLOW_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".dds"})
_CDMW_MESH_CORE_BACKEND_LABELS = {
    "xatlas": "bundled in CDMW Mesh Core",
}


@dataclass(frozen=True, slots=True)
class AssetAuthoringHelperSpec:
    key: str
    label: str
    role: str
    setting_key: str
    env_key: str
    executables: tuple[str, ...] = ()
    module: str = ""
    capabilities: tuple[str, ...] = ()
    bundled: bool = False
    package_safe: bool = False


_HELPERS = (
    AssetAuthoringHelperSpec(
        key="cdmw_mesh_core",
        label="CDMW Mesh Core",
        role="native mesh edit helper",
        setting_key="",
        env_key="CDMW_MESH_CORE_BIN",
        capabilities=(
            "transform-json",
            "uv-transform-json",
            "auto-uv-json",
            "recalculate-normals-json",
            "generate-tangents-json",
            "mikktspace-tangents",
            "cleanup-json",
            "edit-json",
        ),
        bundled=True,
        package_safe=True,
    ),
    AssetAuthoringHelperSpec(
        key="xatlas",
        label="xatlas",
        role="optional external xatlas CLI comparator; bundled backend lives in cdmw_mesh_core",
        setting_key="asset_authoring/xatlas_path",
        env_key="CDMW_XATLAS_BIN",
        executables=("xatlas", "xatlas-cli"),
        capabilities=("auto_uv", "uv_atlas_report"),
        package_safe=False,
    ),
    AssetAuthoringHelperSpec(
        key="openimageio",
        label="OpenImageIO",
        role="optional source image ingest/diff helper; the user's own OpenImageIO copy",
        setting_key="asset_authoring/oiio_path",
        env_key="CDMW_OIIO_BIN",
        executables=("oiiotool",),
        module="OpenImageIO",
        capabilities=("read_source_images", "convert_intermediate", "image_diff", "metadata"),
        bundled=False,
        package_safe=True,
    ),
)


class _SettingsValues:
    """Helper settings read on the settings object's own thread, for a worker to use."""

    __slots__ = ("_values",)

    def __init__(self, values: Mapping[str, object]) -> None:
        self._values = dict(values)

    def value(self, key: str, default: object = None) -> object:
        return self._values.get(key, default)


@dataclass(slots=True)
class AssetAuthoringService:
    settings: object | None = None

    def with_settings_snapshot(self) -> "AssetAuthoringService":
        """A copy that reads helper settings taken now instead of the live settings object.

        One QSettings object is not safe to use from two threads at once; a
        discovery that runs on a worker uses this copy, made on the GUI thread.
        """

        reader = getattr(self.settings, "value", None)
        if not callable(reader):
            return AssetAuthoringService(settings=None)
        values = {spec.setting_key: reader(spec.setting_key, "") for spec in _HELPERS if spec.setting_key}
        return AssetAuthoringService(settings=_SettingsValues(values))

    def discovery_report(
        self,
        configured_paths: Mapping[str, object] | None = None,
        *,
        include_versions: bool = False,
        version_timeout_s: float = 2.0,
    ) -> dict[str, object]:
        paths = configured_paths if isinstance(configured_paths, Mapping) else {}
        helpers = {
            spec.key: _helper_report(
                spec,
                self.settings,
                paths,
                include_version=include_versions,
                version_timeout_s=version_timeout_s,
            )
            for spec in _HELPERS
        }
        return {
            "schema": ASSET_AUTHORING_DISCOVERY_SCHEMA,
            "status": "ok",
            "policy": "Optional authoring helpers are unavailable unless detected; CDMW remains DDS/package authority.",
            "helpers": helpers,
            "fixtures": asset_authoring_fixture_manifest(),
        }

    def scene_import_report(self, source_path: Path | str) -> dict[str, object]:
        source = Path(source_path).expanduser()
        suffix = source.suffix.lower()
        try:
            from cdmw.modding.scene_importer import import_scene_mesh_with_report

            result = import_scene_mesh_with_report(source, include_external_audit=True)
        except Exception as exc:
            return {
                "schema": ASSET_AUTHORING_SCENE_IMPORT_SCHEMA,
                "status": "failed",
                "source_path": str(source),
                "source_format": suffix.lstrip(".") or "unknown",
                "backend": "cdmw_scene_importer",
                "crimson_compatibility": "unmapped",
                "error": str(exc),
                "mesh": {},
                "materials": [],
                "texture_hints": [],
                "skeleton_hints": {},
                "unsupported": [],
                "diagnostics": [str(exc)],
            }

        mesh = result.mesh
        return {
            "schema": ASSET_AUTHORING_SCENE_IMPORT_SCHEMA,
            "status": "ok",
            "source_path": str(source),
            "source_format": str(getattr(mesh, "format", "") or suffix.lstrip(".") or "unknown"),
            "backend": "cdmw_scene_importer",
            "crimson_compatibility": "unmapped",
            "mesh": _scene_mesh_summary(mesh),
            "materials": _scene_material_hints(result),
            "texture_hints": _scene_texture_hints(result),
            "skeleton_hints": _scene_skeleton_hints(result),
            "unsupported": _scene_unsupported_hints(result),
            "diagnostics": list(tuple(getattr(result, "diagnostics", ()) or ())),
            "policy": "Scene imports are source data until mapped to a known Crimson target asset.",
        }

    def mesh_health_report(
        self,
        mesh: object,
        *,
        original_mesh: object | None = None,
        duplicate_epsilon: float = 1e-6,
    ) -> dict[str, object]:
        parts = [
            _mesh_health_part(index, submesh, duplicate_epsilon)
            for index, submesh in enumerate(tuple(getattr(mesh, "submeshes", ()) or ()))
        ]
        totals = _mesh_health_totals(parts)
        topology = _mesh_topology_delta(original_mesh, mesh) if original_mesh is not None else {"available": False}
        warnings = _mesh_health_warnings(totals, topology)
        return {
            "schema": ASSET_AUTHORING_MESH_HEALTH_SCHEMA,
            "status": "issues_found" if warnings else "ok",
            "mutates": False,
            "parts": parts,
            "totals": totals,
            "topology": topology,
            "warnings": warnings,
            "policy": "Mesh health reports are preflight-only; cleanup must be applied through undoable mesh edit operations.",
        }

    def uv_authoring_report(
        self,
        mesh: object,
        *,
        original_mesh: object | None = None,
        selection: object | None = None,
        atlas_size: tuple[int, int] = (0, 0),
        include_native_unwrap: bool = False,
    ) -> dict[str, object]:
        from cdmw.domain.mesh import summarize_mesh_uvs

        summary = summarize_mesh_uvs(mesh, selection)  # type: ignore[arg-type]
        islands = [_uv_island_report(island) for island in tuple(summary.islands or ())]
        missing_parts = _uv_missing_parts(mesh)
        topology = _mesh_topology_delta(original_mesh, mesh) if original_mesh is not None else {"available": False}
        warnings = _uv_authoring_warnings(islands, missing_parts, topology)
        native_unwrap = _native_auto_uv_report(mesh, atlas_size) if include_native_unwrap else None
        return {
            "schema": ASSET_AUTHORING_UV_REPORT_SCHEMA,
            "status": "issues_found" if warnings else "ok",
            "mutates": False,
            "island_count": int(summary.island_count),
            "selected_island_count": int(summary.selected_island_count),
            "atlas_size": (int(atlas_size[0]), int(atlas_size[1])),
            "uv_bounds": _uv_bounds(islands),
            "islands": islands,
            "missing_uv_parts": missing_parts,
            "topology": topology,
            "native_unwrap": native_unwrap,
            "warnings": warnings,
            "policy": "UV authoring reports describe current editable data; xatlas unwrap reports topology deltas before any edit applies output.",
        }

    def tangent_authoring_report(
        self,
        mesh: object,
        *,
        original_mesh: object | None = None,
    ) -> dict[str, object]:
        submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
        parts = [_tangent_authoring_part(index, submesh) for index, submesh in enumerate(submeshes)]
        totals = _tangent_authoring_totals(parts)
        topology = (
            _mesh_topology_delta(original_mesh, mesh)
            if original_mesh is not None
            else {"available": False}
        )
        warnings = _tangent_authoring_warnings(totals, topology)
        return {
            "schema": ASSET_AUTHORING_TANGENT_REPORT_SCHEMA,
            "status": "issues_found" if warnings else "ok",
            "mutates": False,
            "parts": parts,
            "totals": totals,
            "topology": topology,
            "warnings": warnings,
            "policy": "Tangents are generated through undoable mesh edit commands; reports never mutate archives directly.",
        }

    def openimageio_source_report(
        self,
        source_path: Path | str,
        configured_paths: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        source = Path(source_path).expanduser()
        helper = _helper_report(_helper_spec("openimageio"), self.settings, _configured_mapping(configured_paths))
        suffix = source.suffix.lower()
        helper_ready = helper["status"] == "available" and bool(str(helper.get("path", "") or "").strip())
        existing_workflow = suffix in _EXISTING_IMAGE_WORKFLOW_SUFFIXES
        return {
            "schema": ASSET_AUTHORING_SOURCE_IMAGE_SCHEMA,
            "status": "ready" if helper_ready and source.is_file() else ("missing_source" if not source.is_file() else "helper_unavailable"),
            "source_path": str(source),
            "source_format": suffix.lstrip(".") or "unknown",
            "helper": helper,
            "openimageio_source_candidate": suffix in _OPENIMAGEIO_SOURCE_SUFFIXES,
            "without_openimageio": OPENIMAGEIO_SOURCE_FALLBACKS.get(suffix, ""),
            "existing_workflow_unaffected": existing_workflow,
            "can_read_metadata": bool(helper_ready and source.is_file()),
            "can_convert": bool(helper_ready and source.is_file()),
            "can_diff": bool(helper_ready),
            "metadata_argv": _openimageio_info_argv(helper, source) if helper_ready and source.is_file() else [],
            "policy": "OpenImageIO is optional source tooling; final DDS output remains owned by CDMW/DirectXTex.",
        }

    def openimageio_metadata_command(
        self,
        source_path: Path | str,
        configured_paths: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        helper = _helper_report(_helper_spec("openimageio"), self.settings, _configured_mapping(configured_paths))
        source = Path(source_path).expanduser()
        if helper["status"] != "available" or not str(helper.get("path", "") or "").strip():
            return {
                "status": "helper_unavailable",
                "helper": helper,
                "source_path": str(source),
                "argv": [],
                "can_run": False,
                "message": "OpenImageIO is not included with CDMW. Reading .exr, .ptx/.ptex and layered .psd sources needs your own copy: install OpenImageIO, then put oiiotool on PATH or set CDMW_OIIO_BIN to its oiiotool.exe.",
            }
        if not source.is_file():
            return {
                "status": "missing_source",
                "helper": helper,
                "source_path": str(source),
                "argv": [],
                "can_run": False,
                "message": f"Source image does not exist: {source}",
            }
        return {
            "status": "ready",
            "helper": helper,
            "source_path": str(source),
            "argv": _openimageio_info_argv(helper, source),
            "can_run": True,
        }

    def _run_openimageio_subprocess(
        self,
        argv: tuple[str, ...],
        *,
        cwd: str,
        timeout_s: float | None,
        stop_event: object = None,
    ) -> tuple[int, str, str]:
        if stop_event is None:
            completed = subprocess.run(
                argv,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            return completed.returncode, completed.stdout, completed.stderr
        from cdmw.core.common import run_process_with_cancellation

        return run_process_with_cancellation(
            argv,
            stop_event=stop_event,  # type: ignore[arg-type]
            timeout_seconds=timeout_s,
            cwd=cwd,
        )

    def run_openimageio_metadata(
        self,
        source_path: Path | str,
        configured_paths: Mapping[str, object] | None = None,
        timeout_s: float | None = 120.0,
        *,
        stop_event: object = None,
    ) -> dict[str, object]:
        from cdmw.core.common import ProcessTimeoutExpired
        from cdmw.domain.cancellation import RunCancelled

        command = self.openimageio_metadata_command(source_path, configured_paths)
        if not command.get("can_run"):
            return command
        argv = tuple(str(part) for part in command["argv"])
        cwd = str(Path(source_path).expanduser().parent)
        try:
            returncode, stdout, stderr = self._run_openimageio_subprocess(
                argv,
                cwd=cwd,
                timeout_s=timeout_s,
                stop_event=stop_event,
            )
        except RunCancelled as exc:
            return {
                **command,
                "status": "cancelled",
                "returncode": None,
                "stdout": "",
                "stderr": str(exc),
                "metadata": {},
            }
        except (OSError, subprocess.TimeoutExpired, ProcessTimeoutExpired) as exc:
            return {
                **command,
                "status": "failed",
                "returncode": None,
                "stdout": "",
                "stderr": str(exc),
                "metadata": {},
            }
        return {
            **command,
            "status": "ok" if returncode == 0 else "failed",
            "returncode": returncode,
            "stdout": stdout,
            "stderr": stderr,
            "metadata": _openimageio_metadata_from_output(stdout, stderr),
        }

    def openimageio_convert_command(
        self,
        source_path: Path | str,
        output_path: Path | str,
        configured_paths: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        helper = _helper_report(_helper_spec("openimageio"), self.settings, _configured_mapping(configured_paths))
        source = Path(source_path).expanduser()
        output = Path(output_path).expanduser()
        if helper["status"] != "available" or not str(helper.get("path", "") or "").strip():
            return {
                "status": "helper_unavailable",
                "helper": helper,
                "argv": [],
                "can_run": False,
                "message": "OpenImageIO is not included with CDMW. Reading .exr, .ptx/.ptex and layered .psd sources needs your own copy: install OpenImageIO, then put oiiotool on PATH or set CDMW_OIIO_BIN to its oiiotool.exe.",
            }
        if not source.is_file():
            return {
                "status": "missing_source",
                "helper": helper,
                "source_path": str(source),
                "output_path": str(output),
                "argv": [],
                "can_run": False,
                "message": f"Source image does not exist: {source}",
            }
        return {
            "status": "ready",
            "helper": helper,
            "source_path": str(source),
            "output_path": str(output),
            "argv": [str(helper["path"]), str(source), "-o", str(output)],
            "can_run": True,
        }

    def run_openimageio_convert(
        self,
        source_path: Path | str,
        output_path: Path | str,
        configured_paths: Mapping[str, object] | None = None,
        timeout_s: float | None = 120.0,
        *,
        stop_event: object = None,
    ) -> dict[str, object]:
        from cdmw.core.common import ProcessTimeoutExpired
        from cdmw.domain.cancellation import RunCancelled

        command = self.openimageio_convert_command(source_path, output_path, configured_paths)
        if not command.get("can_run"):
            return command
        Path(output_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        argv = tuple(str(part) for part in command["argv"])
        cwd = str(Path(output_path).expanduser().parent)
        try:
            returncode, stdout, stderr = self._run_openimageio_subprocess(
                argv,
                cwd=cwd,
                timeout_s=timeout_s,
                stop_event=stop_event,
            )
        except RunCancelled as exc:
            return {
                **command,
                "status": "cancelled",
                "returncode": None,
                "stdout": "",
                "stderr": str(exc),
            }
        except (OSError, subprocess.TimeoutExpired, ProcessTimeoutExpired) as exc:
            return {
                **command,
                "status": "failed",
                "returncode": None,
                "stdout": "",
                "stderr": str(exc),
            }
        return {
            **command,
            "status": "ok" if returncode == 0 else "failed",
            "returncode": returncode,
            "stdout": stdout,
            "stderr": stderr,
        }

    def openimageio_diff_command(
        self,
        left_path: Path | str,
        right_path: Path | str,
        configured_paths: Mapping[str, object] | None = None,
        *,
        fail_threshold: float | None = None,
        fail_percent: float | None = None,
        hard_fail_threshold: float | None = None,
        difference_output_path: Path | str | None = None,
        difference_scale: float = 1.0,
    ) -> dict[str, object]:
        helper = _helper_report(_helper_spec("openimageio"), self.settings, _configured_mapping(configured_paths))
        left = Path(left_path).expanduser()
        right = Path(right_path).expanduser()
        difference_output = Path(difference_output_path).expanduser() if difference_output_path is not None else None
        missing = [str(path) for path in (left, right) if not path.is_file()]
        if helper["status"] != "available" or not str(helper.get("path", "") or "").strip():
            return {
                "status": "helper_unavailable",
                "helper": helper,
                "argv": [],
                "can_run": False,
                "message": "OpenImageIO is not included with CDMW. Reading .exr, .ptx/.ptex and layered .psd sources needs your own copy: install OpenImageIO, then put oiiotool on PATH or set CDMW_OIIO_BIN to its oiiotool.exe.",
            }
        if missing:
            return {
                "status": "missing_source",
                "helper": helper,
                "left_path": str(left),
                "right_path": str(right),
                "missing": missing,
                "argv": [],
                "can_run": False,
            }
        thresholds = _openimageio_diff_thresholds(
            fail_threshold=fail_threshold,
            fail_percent=fail_percent,
            hard_fail_threshold=hard_fail_threshold,
        )
        argv = [str(helper["path"]), str(left), str(right)]
        if thresholds["fail_threshold"] is not None:
            argv.extend(("--fail", _openimageio_number(thresholds["fail_threshold"])))
        if thresholds["fail_percent"] is not None:
            argv.extend(("--failpercent", _openimageio_number(thresholds["fail_percent"])))
        if thresholds["hard_fail_threshold"] is not None:
            argv.extend(("--hardfail", _openimageio_number(thresholds["hard_fail_threshold"])))
        argv.append("--diff")
        if difference_output is not None:
            argv.append("--absdiff")
            if difference_scale != 1.0:
                argv.extend(("--mulc", _openimageio_number(difference_scale)))
            argv.extend(("--ch", "R,G,B"))
            argv.extend(("-o", str(difference_output)))
        return {
            "status": "ready",
            "helper": helper,
            "left_path": str(left),
            "right_path": str(right),
            "difference_output_path": str(difference_output) if difference_output is not None else "",
            "difference_scale": float(difference_scale),
            "thresholds": thresholds,
            "argv": argv,
            "can_run": True,
        }

    def run_openimageio_diff(
        self,
        left_path: Path | str,
        right_path: Path | str,
        configured_paths: Mapping[str, object] | None = None,
        timeout_s: float | None = 120.0,
        *,
        fail_threshold: float | None = None,
        fail_percent: float | None = None,
        hard_fail_threshold: float | None = None,
        difference_output_path: Path | str | None = None,
        difference_scale: float = 1.0,
        stop_event: object = None,
    ) -> dict[str, object]:
        from cdmw.core.common import ProcessTimeoutExpired
        from cdmw.domain.cancellation import RunCancelled

        command = self.openimageio_diff_command(
            left_path,
            right_path,
            configured_paths,
            fail_threshold=fail_threshold,
            fail_percent=fail_percent,
            hard_fail_threshold=hard_fail_threshold,
            difference_output_path=difference_output_path,
            difference_scale=difference_scale,
        )
        if not command.get("can_run"):
            return command
        output_text = str(command.get("difference_output_path", "") or "").strip()
        if output_text:
            Path(output_text).parent.mkdir(parents=True, exist_ok=True)
        argv = tuple(str(part) for part in command["argv"])
        cwd = str(Path(left_path).expanduser().parent)
        try:
            returncode, stdout, stderr = self._run_openimageio_subprocess(
                argv,
                cwd=cwd,
                timeout_s=timeout_s,
                stop_event=stop_event,
            )
        except RunCancelled as exc:
            return {
                **command,
                "status": "cancelled",
                "returncode": None,
                "stdout": "",
                "stderr": str(exc),
                "metrics": {},
                "difference_output_written": False,
            }
        except (OSError, subprocess.TimeoutExpired, ProcessTimeoutExpired) as exc:
            return {
                **command,
                "status": "failed",
                "returncode": None,
                "stdout": "",
                "stderr": str(exc),
                "metrics": {},
                "difference_output_written": False,
            }
        metrics = _openimageio_diff_metrics(stdout, stderr)
        metric_result = str(metrics.get("result", "") or "")
        if returncode == 0:
            status = "ok"
        elif metric_result == "warning":
            status = "ok"
        elif metric_result == "failure":
            status = "different"
        else:
            status = "failed"
        return {
            **command,
            "status": status,
            "returncode": returncode,
            "stdout": stdout,
            "stderr": stderr,
            "metrics": metrics,
            "difference_output_written": bool(output_text and Path(output_text).is_file()),
        }


def asset_authoring_fixture_manifest(root: Path | None = None) -> dict[str, object]:
    base = Path(root) if root is not None else Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "asset_authoring"
    return {
        "mesh": str(base / "triangle.obj"),
        "texture": str(base / "checker.ppm"),
        "expected": {
            "mesh_vertices": 3,
            "mesh_faces": 1,
            "texture_size": (2, 2),
        },
    }


def asset_authoring_discovery_report(
    *,
    settings: object | None = None,
    configured_paths: Mapping[str, object] | None = None,
    include_versions: bool = False,
) -> dict[str, object]:
    return AssetAuthoringService(settings=settings).discovery_report(
        configured_paths,
        include_versions=include_versions,
    )


def _helper_report(
    spec: AssetAuthoringHelperSpec,
    settings: object | None,
    configured_paths: Mapping[str, object],
    *,
    include_version: bool = False,
    version_timeout_s: float = 2.0,
) -> dict[str, object]:
    configured_path = _configured_path(spec, settings, configured_paths)
    bundled_mesh_core_path = find_native_mesh_core_binary() if spec.key in _CDMW_MESH_CORE_BACKEND_LABELS else None
    if spec.key == "cdmw_mesh_core":
        path = configured_path or find_native_mesh_core_binary()
        status = "available" if path is not None and Path(path).is_file() else "unavailable"
        source = "configured" if configured_path else "bundled_lookup"
    elif bundled_mesh_core_path is not None and Path(bundled_mesh_core_path).is_file():
        path = bundled_mesh_core_path
        status = "available"
        source = "cdmw_mesh_core"
    else:
        path, source = _external_path(spec, configured_path)
        module_available = bool(spec.module and importlib.util.find_spec(spec.module) is not None)
        if path is not None:
            status = "available"
        elif configured_path:
            status = "configured_missing"
        elif module_available:
            status = "available"
            source = "python_module"
        else:
            status = "unavailable"
    report = {
        "key": spec.key,
        "label": spec.label,
        "status": status,
        "source": source,
        "path": str(path or configured_path or ""),
        "role": spec.role,
        "capabilities": list(spec.capabilities),
        # A helper that is not part of the package still reports bundled while a
        # build carries a copy (source "bundled_lookup"), so the packaged start
        # check covers it until the copy leaves the spec.
        "bundled": bool(spec.bundled or source == "bundled_lookup"),
        "package_safe": bool(spec.package_safe and status == "available"),
        "version": "",
        "version_status": "not_checked",
        "version_argv": _helper_version_argv(path) if status == "available" and path is not None else [],
    }
    if source == "cdmw_mesh_core":
        report.update(
            {
                "provided_by": "cdmw_mesh_core",
                "version": _CDMW_MESH_CORE_BACKEND_LABELS[spec.key],
                "version_status": "bundled",
                "version_argv": [],
                "package_safe": True,
            }
        )
    elif include_version:
        report.update(_helper_version_report(spec, report, timeout_s=version_timeout_s))
    return report


def _helper_spec(key: str) -> AssetAuthoringHelperSpec:
    for spec in _HELPERS:
        if spec.key == key:
            return spec
    raise KeyError(key)


def _configured_mapping(configured_paths: Mapping[str, object] | None) -> Mapping[str, object]:
    return configured_paths if isinstance(configured_paths, Mapping) else {}


def _configured_path(
    spec: AssetAuthoringHelperSpec,
    settings: object | None,
    configured_paths: Mapping[str, object],
) -> Path | None:
    raw = configured_paths.get(spec.key, configured_paths.get(spec.setting_key, ""))
    if not raw and spec.env_key:
        raw = os.environ.get(spec.env_key, "")
    if not raw and spec.setting_key and settings is not None:
        value = getattr(settings, "value", None)
        if callable(value):
            raw = value(spec.setting_key, "")
    text = str(raw or "").strip()
    return Path(text).expanduser() if text else None


def _external_path(spec: AssetAuthoringHelperSpec, configured_path: Path | None) -> tuple[Path | None, str]:
    if configured_path is not None:
        return (configured_path if configured_path.is_file() else None), "configured"
    bundled_path = bundled_helper_path(spec.key)
    if bundled_path is not None:
        return bundled_path, "bundled_lookup"
    for name in spec.executables:
        found = shutil.which(name)
        if found:
            return Path(found), "path"
    module_executable = _module_executable_path(spec)
    if module_executable is not None:
        return module_executable, "python_module_script"
    return None, "not_detected"


def _module_executable_path(spec: AssetAuthoringHelperSpec) -> Path | None:
    if not spec.module:
        return None
    try:
        module_spec = importlib.util.find_spec(spec.module)
    except (ImportError, ModuleNotFoundError, ValueError):
        return None
    if module_spec is None:
        return None
    roots = [Path(sys.executable).resolve().parent]
    origin = str(getattr(module_spec, "origin", "") or "").strip()
    if origin:
        module_root = Path(origin).resolve().parent
        roots.extend((module_root / "bin", module_root.parent / "bin"))
    locations = tuple(getattr(module_spec, "submodule_search_locations", ()) or ())
    roots.extend(Path(location).resolve() / "bin" for location in locations if str(location or "").strip())
    for root in dict.fromkeys(roots):
        for name in spec.executables:
            for filename in (name, f"{name}.exe"):
                candidate = root / filename
                if candidate.is_file():
                    return candidate
    return None


def _helper_version_argv(path: Path | None) -> list[str]:
    if path is None:
        return []
    return [str(path), "--version"]


def _helper_version_report(
    spec: AssetAuthoringHelperSpec,
    helper: Mapping[str, object],
    *,
    timeout_s: float,
) -> dict[str, object]:
    argv = tuple(str(part) for part in tuple(helper.get("version_argv", ()) or ()))
    if not argv:
        return {"version_status": "unavailable", "version": "", "version_argv": []}
    try:
        completed = subprocess.run(
            argv,
            cwd=str(Path(argv[0]).expanduser().parent),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except Exception as exc:
        return {"version_status": "failed", "version": "", "version_error": str(exc), "version_argv": list(argv)}
    return {
        "version_status": "ok" if completed.returncode == 0 else "failed",
        "version": _helper_version_from_output(spec, completed.stdout, completed.stderr),
        "version_returncode": completed.returncode,
        "version_argv": list(argv),
    }


def _helper_version_from_output(spec: AssetAuthoringHelperSpec, stdout: str, stderr: str = "") -> str:
    text = "\n".join(part for part in (str(stdout or ""), str(stderr or "")) if part)
    for line in text.splitlines():
        value = line.strip()
        if value:
            return value
    return spec.label if spec.module and not spec.executables else ""


def _scene_mesh_summary(mesh: object) -> dict[str, object]:
    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    return {
        "format": str(getattr(mesh, "format", "") or ""),
        "submesh_count": len(submeshes),
        "vertex_count": sum(len(getattr(submesh, "vertices", ()) or ()) for submesh in submeshes),
        "face_count": sum(len(getattr(submesh, "faces", ()) or ()) for submesh in submeshes),
        "has_uvs": any(bool(getattr(submesh, "uvs", ()) or ()) for submesh in submeshes),
        "has_normals": any(bool(getattr(submesh, "normals", ()) or ()) for submesh in submeshes),
        "has_tangents": any(bool(getattr(submesh, "tangents", ()) or ()) for submesh in submeshes),
        "has_skinning": bool(getattr(mesh, "has_bones", False))
        or any(bool(getattr(submesh, "bone_indices", ()) or getattr(submesh, "bone_weights", ())) for submesh in submeshes),
        "bounds_min": tuple(float(value) for value in tuple(getattr(mesh, "bbox_min", ()) or ())),
        "bounds_max": tuple(float(value) for value in tuple(getattr(mesh, "bbox_max", ()) or ())),
        "parts": [_scene_submesh_summary(index, submesh) for index, submesh in enumerate(submeshes)],
    }


def _scene_submesh_summary(index: int, submesh: object) -> dict[str, object]:
    vertices = tuple(getattr(submesh, "vertices", ()) or ())
    faces = tuple(getattr(submesh, "faces", ()) or ())
    return {
        "index": index,
        "name": str(getattr(submesh, "name", "") or f"part_{index}"),
        "material": str(getattr(submesh, "material", "") or ""),
        "texture": str(getattr(submesh, "texture", "") or ""),
        "vertex_count": len(vertices),
        "face_count": len(faces),
        "has_uvs": len(tuple(getattr(submesh, "uvs", ()) or ())) == len(vertices) if vertices else False,
        "has_normals": len(tuple(getattr(submesh, "normals", ()) or ())) == len(vertices) if vertices else False,
        "has_tangents": len(tuple(getattr(submesh, "tangents", ()) or ())) == len(vertices) if vertices else False,
        "has_skinning": bool(getattr(submesh, "bone_indices", ()) or getattr(submesh, "bone_weights", ())),
    }


def _scene_material_hints(scene_result: object) -> list[dict[str, object]]:
    mesh = getattr(scene_result, "mesh", None)
    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    audit = getattr(scene_result, "external_audit", None)
    inventory = tuple(getattr(audit, "material_inventory", ()) or ())
    by_name = {str(getattr(item, "material_name", "") or ""): item for item in inventory}
    materials: list[dict[str, object]] = []
    seen: set[str] = set()
    for index, submesh in enumerate(submeshes):
        name = str(getattr(submesh, "material", "") or getattr(submesh, "name", "") or f"material_{index}")
        if name in seen:
            continue
        seen.add(name)
        item = by_name.get(name)
        materials.append(
            {
                "name": name,
                "submesh_indices": [
                    submesh_index
                    for submesh_index, candidate in enumerate(submeshes)
                    if str(getattr(candidate, "material", "") or getattr(candidate, "name", "") or "") == name
                ],
                "texture_slots": _scene_inventory_texture_slots(item) if item is not None else [],
                "warnings": list(tuple(getattr(item, "warnings", ()) or ())) if item is not None else [],
            }
        )
    return materials


def _scene_inventory_texture_slots(inventory: object) -> list[dict[str, object]]:
    return [
        {
            "slot": str(getattr(slot, "slot_kind", "") or ""),
            "path": str(getattr(slot, "texture_path", "") or ""),
            "semantic_type": str(getattr(slot, "semantic_type", "") or ""),
            "semantic_subtype": str(getattr(slot, "semantic_subtype", "") or ""),
            "color_space": str(getattr(slot, "color_space", "") or ""),
        }
        for slot in tuple(getattr(inventory, "texture_slots", ()) or ())
    ]


def _scene_texture_hints(scene_result: object) -> list[dict[str, object]]:
    paths = []
    for kind, attr in (
        ("discovered", "discovered_texture_files"),
        ("embedded", "extracted_embedded_files"),
        ("supplemental", "discovered_supplemental_files"),
    ):
        for path in tuple(getattr(scene_result, attr, ()) or ()):
            paths.append({"kind": kind, "path": str(path)})
    return paths


def _scene_skeleton_hints(scene_result: object) -> dict[str, object]:
    mesh = getattr(scene_result, "mesh", None)
    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    skinned_parts = [
        index
        for index, submesh in enumerate(submeshes)
        if bool(getattr(submesh, "bone_indices", ()) or getattr(submesh, "bone_weights", ()))
    ]
    supplemental = tuple(getattr(scene_result, "discovered_supplemental_files", ()) or ())
    skeleton_files = [str(path) for path in supplemental if Path(path).suffix.lower() in {".pab", ".pabc", ".papr"}]
    has_skinning = bool(getattr(mesh, "has_bones", False) or skinned_parts)
    return {
        "has_skinning": has_skinning,
        "skinned_submesh_indices": skinned_parts,
        "skeleton_files": skeleton_files,
        "rig_status": "skinning_detected_target_mapping_required" if has_skinning else "none",
        "animation_status": "not_imported",
    }


def _scene_unsupported_hints(scene_result: object) -> list[str]:
    hints: list[str] = []
    skeleton = _scene_skeleton_hints(scene_result)
    if skeleton["has_skinning"]:
        hints.append("skeleton_binding_requires_target_mapping")
    return hints


def _openimageio_info_argv(helper: Mapping[str, object], source: Path) -> list[str]:
    return [str(helper["path"]), "--info", "-v", "--stats", str(source)]


def _openimageio_metadata_from_output(stdout: str, stderr: str = "") -> dict[str, object]:
    text = "\n".join(part for part in (str(stdout or ""), str(stderr or "")) if part)
    dimensions = re.search(r"(?P<width>\d+)\s*x\s*(?P<height>\d+)", text, re.IGNORECASE)
    channels = re.search(r"(?P<count>\d+)\s+channels?\b", text, re.IGNORECASE)
    bit_depth = _openimageio_bit_depth(text)
    color_space = _openimageio_metadata_value(text, (r"oiio:ColorSpace", r"Color\s*space", r"colorspace"))
    channel_names_match = re.search(r"channel\s+list\s*:\s*(?P<names>[^\r\n]+)", text, re.IGNORECASE)
    channel_names = [
        name.strip()
        for name in (channel_names_match.group("names").split(",") if channel_names_match else ())
        if name.strip()
    ]
    channel_stats = _openimageio_channel_stats(text, channel_names)
    alpha_stats = channel_stats.get("A", channel_stats.get("a", {}))
    alpha_maximum = float(alpha_stats.get("maximum", 0.0) or 0.0) if alpha_stats else 0.0
    alpha_minimum = float(alpha_stats.get("minimum", alpha_maximum) or 0.0) if alpha_stats else 0.0
    alpha_average = float(alpha_stats.get("average", alpha_maximum) or 0.0) if alpha_stats else 0.0
    return {
        "width": int(dimensions.group("width")) if dimensions else 0,
        "height": int(dimensions.group("height")) if dimensions else 0,
        "channel_count": int(channels.group("count")) if channels else 0,
        "bit_depth": bit_depth,
        "color_space": color_space,
        "channel_names": channel_names,
        "channel_stats": channel_stats,
        "has_alpha_channel": bool(alpha_stats),
        "alpha_varies": bool(alpha_stats and alpha_maximum > alpha_minimum),
        "alpha_has_transparency": bool(alpha_stats and alpha_average < alpha_maximum),
        "raw_line_count": len([line for line in text.splitlines() if line.strip()]),
    }


def _openimageio_channel_stats(text: str, channel_names: Sequence[str]) -> dict[str, dict[str, float]]:
    rows: dict[str, list[float]] = {}
    labels = {
        "Min": "minimum",
        "Max": "maximum",
        "Avg": "average",
        "StdDev": "stddev",
    }
    for source_label, target_label in labels.items():
        match = re.search(
            rf"Stats\s+{source_label}\s*:\s*(?P<values>[^\r\n(]+)",
            text,
            re.IGNORECASE,
        )
        if match is None:
            continue
        values = [
            float(value)
            for value in re.findall(r"[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)", match.group("values"), re.IGNORECASE)
        ]
        rows[target_label] = values
    count = max((len(values) for values in rows.values()), default=0)
    names = list(channel_names[:count])
    names.extend(f"channel_{index}" for index in range(len(names), count))
    return {
        name: {
            label: values[index]
            for label, values in rows.items()
            if index < len(values)
        }
        for index, name in enumerate(names)
    }


def _openimageio_diff_thresholds(
    *,
    fail_threshold: float | None,
    fail_percent: float | None,
    hard_fail_threshold: float | None,
) -> dict[str, float | None]:
    values = {
        "fail_threshold": fail_threshold,
        "fail_percent": fail_percent,
        "hard_fail_threshold": hard_fail_threshold,
    }
    normalized: dict[str, float | None] = {}
    for name, value in values.items():
        if value is None:
            normalized[name] = None
            continue
        number = float(value)
        if not math.isfinite(number) or number < 0.0:
            raise ValueError(f"OpenImageIO {name} must be a finite non-negative number.")
        if name == "fail_percent" and number > 100.0:
            raise ValueError("OpenImageIO fail_percent must be between 0 and 100.")
        normalized[name] = number
    return normalized


def _openimageio_number(value: object) -> str:
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError("OpenImageIO numeric arguments must be finite non-negative numbers.")
    return format(number, ".12g")


def _openimageio_diff_metrics(stdout: str, stderr: str = "") -> dict[str, object]:
    text = "\n".join(part for part in (str(stdout or ""), str(stderr or "")) if part)

    def metric(label: str) -> float | str | None:
        match = re.search(
            rf"{label}\s*=\s*(?P<value>[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?|inf(?:inity)?))",
            text,
            re.IGNORECASE,
        )
        if match is None:
            return None
        raw = match.group("value")
        value = float(raw)
        return value if math.isfinite(value) else raw.casefold()

    threshold_rows = []
    for match in re.finditer(
        r"(?P<count>\d+)\s+pixels?\s*\((?P<percent>[\d.]+)%\)\s+over\s+(?P<threshold>\S+)",
        text,
        re.IGNORECASE,
    ):
        threshold_rows.append(
            {
                "pixel_count": int(match.group("count")),
                "percent": float(match.group("percent")),
                "threshold": match.group("threshold"),
            }
        )
    result_rows = re.findall(r"^\s*(PASS|WARNING|FAILURE)\s*$", text, re.IGNORECASE | re.MULTILINE)
    max_location = re.search(r"Max\s+error\s*=.*?@\s*\((?P<location>[^)]+)\)", text, re.IGNORECASE)
    return {
        "mean_error": metric(r"Mean\s+error"),
        "rms_error": metric(r"RMS\s+error"),
        "peak_snr_db": metric(r"Peak\s+SNR"),
        "max_error": metric(r"Max\s+error"),
        "max_error_location": max_location.group("location").strip() if max_location else "",
        "threshold_rows": threshold_rows,
        "result": result_rows[-1].casefold() if result_rows else "unknown",
    }


def _openimageio_metadata_value(text: str, labels: Sequence[str]) -> str:
    for label in labels:
        match = re.search(label + r"\s*[:=]\s*\"?(?P<value>[^\"\r\n]+)", text, re.IGNORECASE)
        if match:
            return match.group("value").strip()
    return ""


def _openimageio_bit_depth(text: str) -> int:
    explicit = re.search(r"Bits?\s+per\s+(?:channel|sample)\s*[:=]\s*(?P<bits>\d+)", text, re.IGNORECASE)
    if explicit:
        return int(explicit.group("bits"))
    for marker, bits in (("uint8", 8), ("uint16", 16), ("half", 16), ("float", 32), ("double", 64)):
        if re.search(rf"\b{marker}\b", text, re.IGNORECASE):
            return bits
    return 0


def _uv_island_report(island: object) -> dict[str, object]:
    return {
        "index": int(getattr(island, "index", 0) or 0),
        "submesh_index": int(getattr(island, "submesh_index", 0) or 0),
        "part_name": str(getattr(island, "part_name", "") or ""),
        "material": str(getattr(island, "material", "") or ""),
        "texture": str(getattr(island, "texture", "") or ""),
        "vertex_count": int(getattr(island, "vertex_count", 0) or 0),
        "face_count": int(getattr(island, "face_count", 0) or 0),
        "uv_min": tuple(float(value) for value in tuple(getattr(island, "uv_min", (0.0, 0.0)) or (0.0, 0.0))[:2]),
        "uv_max": tuple(float(value) for value in tuple(getattr(island, "uv_max", (0.0, 0.0)) or (0.0, 0.0))[:2]),
        "selected": bool(getattr(island, "selected", False)),
        "selected_vertex_count": int(getattr(island, "selected_vertex_count", 0) or 0),
        "selected_face_count": int(getattr(island, "selected_face_count", 0) or 0),
    }


def _uv_missing_parts(mesh: object) -> list[dict[str, object]]:
    missing: list[dict[str, object]] = []
    for index, submesh in enumerate(tuple(getattr(mesh, "submeshes", ()) or ())):
        vertices = tuple(getattr(submesh, "vertices", ()) or ())
        uvs = tuple(getattr(submesh, "uvs", ()) or ())
        faces = tuple(getattr(submesh, "faces", ()) or ())
        if vertices and (len(uvs) != len(vertices) or not faces):
            missing.append(
                {
                    "index": index,
                    "name": str(getattr(submesh, "name", "") or f"part_{index}"),
                    "vertex_count": len(vertices),
                    "uv_count": len(uvs),
                    "face_count": len(faces),
                }
            )
    return missing


def _uv_bounds(islands: Sequence[Mapping[str, object]]) -> dict[str, object]:
    if not islands:
        return {"available": False, "uv_min": (0.0, 0.0), "uv_max": (0.0, 0.0)}
    mins = [tuple(island.get("uv_min", (0.0, 0.0)) or (0.0, 0.0)) for island in islands]
    maxes = [tuple(island.get("uv_max", (0.0, 0.0)) or (0.0, 0.0)) for island in islands]
    return {
        "available": True,
        "uv_min": (min(float(value[0]) for value in mins), min(float(value[1]) for value in mins)),
        "uv_max": (max(float(value[0]) for value in maxes), max(float(value[1]) for value in maxes)),
    }


def _native_auto_uv_report(mesh: object, atlas_size: tuple[int, int]) -> dict[str, object]:
    try:
        from cdmw.modding.mesh_native_core import native_mesh_auto_uv_report

        submesh_indices = set(range(len(tuple(getattr(mesh, "submeshes", ()) or ()))))
        resolution = max(0, int(atlas_size[0] or 0), int(atlas_size[1] or 0))
        report = native_mesh_auto_uv_report(mesh, submesh_indices, resolution=resolution)
    except Exception as exc:
        return {"status": "error", "unwrap_backend": "xatlas", "message": str(exc)}
    if isinstance(report, dict):
        return report
    return {
        "status": "unavailable",
        "unwrap_backend": "xatlas",
        "message": "cdmw_mesh_core auto-uv-json is unavailable.",
    }


def _uv_authoring_warnings(
    islands: Sequence[Mapping[str, object]],
    missing_parts: Sequence[Mapping[str, object]],
    topology: Mapping[str, object],
) -> list[str]:
    warnings: list[str] = []
    if missing_parts:
        warnings.append(f"{len(missing_parts)} part(s) have missing/incomplete UV data or no faces.")
    if not islands:
        warnings.append("No UV islands were found.")
    if bool(topology.get("topology_changed", False)):
        warnings.append("Topology changed from original mesh; UV remap safety needs review.")
    return warnings


def _tangent_authoring_part(index: int, submesh: object) -> dict[str, object]:
    vertices = tuple(getattr(submesh, "vertices", ()) or ())
    faces = tuple(getattr(submesh, "faces", ()) or ())
    uvs = tuple(getattr(submesh, "uvs", ()) or ())
    normals = tuple(getattr(submesh, "normals", ()) or ())
    tangents = tuple(getattr(submesh, "tangents", ()) or ())
    return {
        "index": index,
        "name": str(getattr(submesh, "name", "") or f"part_{index}"),
        "vertex_count": len(vertices),
        "face_count": len(faces),
        "uv_count": len(uvs),
        "normal_count": len(normals),
        "tangent_count": len(tangents),
        "uv_coverage": _channel_coverage(len(uvs), len(vertices)),
        "normal_coverage": _channel_coverage(len(normals), len(vertices)),
        "tangent_coverage": _channel_coverage(len(tangents), len(vertices)),
        "can_generate": bool(vertices and faces and len(uvs) == len(vertices)),
        "face_corner_tangent_count": len(faces) * 3,
    }


def _channel_coverage(count: int, vertex_count: int) -> str:
    if vertex_count <= 0:
        return "empty"
    if count == 0:
        return "missing"
    if count == vertex_count:
        return "complete"
    return "partial"


def _tangent_authoring_totals(parts: Sequence[Mapping[str, object]]) -> dict[str, int]:
    return {
        "part_count": len(parts),
        "complete_tangent_parts": sum(1 for part in parts if part.get("tangent_coverage") == "complete"),
        "missing_tangent_parts": sum(
            1 for part in parts if part.get("vertex_count") and part.get("tangent_coverage") == "missing"
        ),
        "partial_tangent_parts": sum(1 for part in parts if part.get("tangent_coverage") == "partial"),
        "generatable_parts": sum(1 for part in parts if bool(part.get("can_generate"))),
        "missing_uv_parts": sum(
            1 for part in parts if part.get("vertex_count") and part.get("uv_coverage") != "complete"
        ),
        "missing_normal_parts": sum(
            1 for part in parts if part.get("vertex_count") and part.get("normal_coverage") != "complete"
        ),
    }


def _tangent_authoring_warnings(totals: Mapping[str, int], topology: Mapping[str, object]) -> list[str]:
    warnings: list[str] = []
    missing = int(totals.get("missing_tangent_parts", 0) or 0)
    partial = int(totals.get("partial_tangent_parts", 0) or 0)
    missing_uv = int(totals.get("missing_uv_parts", 0) or 0)
    missing_normals = int(totals.get("missing_normal_parts", 0) or 0)
    if missing or partial:
        warnings.append(f"{missing + partial} part(s) have missing or partial tangent data.")
    if missing_uv:
        warnings.append(f"{missing_uv} part(s) need complete UVs before tangent generation.")
    if missing_normals:
        warnings.append(f"{missing_normals} part(s) have missing or partial normals.")
    if bool(topology.get("topology_changed", False)):
        warnings.append("Topology changed from original mesh; regenerated tangents should be reviewed.")
    return warnings


def _mesh_health_part(index: int, submesh: object, duplicate_epsilon: float) -> dict[str, object]:
    vertices = tuple(getattr(submesh, "vertices", ()) or ())
    faces = tuple(getattr(submesh, "faces", ()) or ())
    finite_vertices = {vertex_index for vertex_index, vertex in enumerate(vertices) if _vertex3(vertex) is not None}
    invalid_vertices = len(vertices) - len(finite_vertices)
    duplicate_vertex_groups, duplicate_vertices = _duplicate_vertex_counts(vertices, duplicate_epsilon)

    used_vertices: set[int] = set()
    invalid_faces = 0
    invalid_indices = 0
    invalid_index_faces = 0
    degenerate_faces = 0
    duplicate_faces = 0
    seen_faces: set[tuple[int, int, int]] = set()
    connected_faces: list[tuple[int, int, int]] = []
    for face in faces:
        indices = _face_indices(face)
        if indices is None:
            invalid_faces += 1
            continue
        bad_indices = sum(1 for value in indices if value < 0 or value >= len(vertices))
        if bad_indices:
            invalid_indices += bad_indices
            invalid_index_faces += 1
            continue
        if len(set(indices)) < 3:
            degenerate_faces += 1
            continue
        connected_faces.append(indices)
        used_vertices.update(indices)
        face_key = tuple(sorted(indices))
        if face_key in seen_faces:
            duplicate_faces += 1
        seen_faces.add(face_key)

    loose_vertices = max(0, len(vertices) - len(used_vertices))
    return {
        "index": index,
        "name": str(getattr(submesh, "name", "") or f"part_{index}"),
        "vertex_count": len(vertices),
        "face_count": len(faces),
        "valid_faces": len(connected_faces),
        "invalid_vertices": invalid_vertices,
        "invalid_faces": invalid_faces,
        "invalid_indices": invalid_indices,
        "invalid_index_faces": invalid_index_faces,
        "degenerate_faces": degenerate_faces,
        "duplicate_vertex_groups": duplicate_vertex_groups,
        "duplicate_vertices": duplicate_vertices,
        "duplicate_faces": duplicate_faces,
        "loose_vertices": loose_vertices,
        **_mesh_connectivity_counts(connected_faces),
    }


def _mesh_connectivity_counts(faces: Sequence[tuple[int, int, int]]) -> dict[str, int]:
    edge_slots: dict[tuple[int, int], list[int]] = {}
    edge_directions: dict[tuple[int, int], list[bool]] = {}
    vertex_slots: dict[int, list[int]] = {}
    for slot, corners in enumerate(faces):
        for position in range(3):
            start = corners[position]
            end = corners[(position + 1) % 3]
            key = (start, end) if start < end else (end, start)
            edge_slots.setdefault(key, []).append(slot)
            edge_directions.setdefault(key, []).append(start < end)
            vertex_slots.setdefault(start, []).append(slot)

    boundary_edges = 0
    non_manifold_edges = 0
    inconsistent_winding_edges = 0
    for directions in edge_directions.values():
        if len(directions) == 1:
            boundary_edges += 1
        elif len(directions) > 2:
            non_manifold_edges += 1
        elif directions[0] == directions[1]:
            inconsistent_winding_edges += 1

    fans: dict[tuple[int, int], tuple[int, int]] = {}
    for (left_vertex, right_vertex), slots in edge_slots.items():
        for other in slots[1:]:
            _union_face_fans(fans, (left_vertex, slots[0]), (left_vertex, other))
            _union_face_fans(fans, (right_vertex, slots[0]), (right_vertex, other))

    bowtie_vertices = 0
    for vertex, slots in vertex_slots.items():
        if len(slots) < 2:
            continue
        if len({_find_face_fan(fans, (vertex, slot)) for slot in slots}) > 1:
            bowtie_vertices += 1

    return {
        "boundary_edges": boundary_edges,
        "non_manifold_edges": non_manifold_edges,
        "inconsistent_winding_edges": inconsistent_winding_edges,
        "bowtie_vertices": bowtie_vertices,
    }


def _find_face_fan(fans: dict[tuple[int, int], tuple[int, int]], node: tuple[int, int]) -> tuple[int, int]:
    root = node
    while fans.get(root, root) != root:
        root = fans[root]
    while fans.get(node, node) != node:
        fans[node], node = root, fans[node]
    return root


def _union_face_fans(
    fans: dict[tuple[int, int], tuple[int, int]],
    left: tuple[int, int],
    right: tuple[int, int],
) -> None:
    left_root = _find_face_fan(fans, left)
    right_root = _find_face_fan(fans, right)
    if left_root != right_root:
        fans[left_root] = right_root


def _mesh_health_totals(parts: Sequence[Mapping[str, object]]) -> dict[str, int]:
    keys = (
        "vertex_count",
        "face_count",
        "valid_faces",
        "invalid_vertices",
        "invalid_faces",
        "invalid_indices",
        "invalid_index_faces",
        "degenerate_faces",
        "duplicate_vertex_groups",
        "duplicate_vertices",
        "duplicate_faces",
        "loose_vertices",
        "boundary_edges",
        "non_manifold_edges",
        "inconsistent_winding_edges",
        "bowtie_vertices",
    )
    return {key: sum(int(part.get(key, 0) or 0) for part in parts) for key in keys}


def _mesh_health_warnings(totals: Mapping[str, int], topology: Mapping[str, object]) -> list[str]:
    warnings: list[str] = []
    for key, label in (
        ("invalid_vertices", "non-finite or malformed vertices"),
        ("invalid_faces", "malformed faces"),
        ("invalid_indices", "out-of-range face indices"),
        ("degenerate_faces", "degenerate faces"),
        ("duplicate_vertices", "duplicate vertices"),
        ("duplicate_faces", "duplicate faces"),
        ("loose_vertices", "loose vertices"),
        ("non_manifold_edges", "non-manifold edges shared by more than two faces"),
        ("inconsistent_winding_edges", "edges whose neighbouring faces disagree on winding"),
        ("bowtie_vertices", "bowtie vertices joining otherwise disconnected face fans"),
    ):
        count = int(totals.get(key, 0) or 0)
        if count:
            warnings.append(f"{count} {label} detected.")
    if bool(topology.get("topology_changed", False)):
        warnings.append("Topology changed from original mesh; package output should stay conservative until reviewed.")
    return warnings


def _duplicate_vertex_counts(vertices: Sequence[object], epsilon: float) -> tuple[int, int]:
    groups: dict[tuple[float, float, float] | tuple[int, int, int], int] = {}
    for vertex in vertices:
        parsed = _vertex3(vertex)
        if parsed is None:
            continue
        key = _vertex_key(parsed, epsilon)
        groups[key] = groups.get(key, 0) + 1
    duplicate_groups = sum(1 for count in groups.values() if count > 1)
    duplicate_vertices = sum(count - 1 for count in groups.values() if count > 1)
    return duplicate_groups, duplicate_vertices


def _vertex_key(vertex: tuple[float, float, float], epsilon: float) -> tuple[float, float, float] | tuple[int, int, int]:
    if epsilon <= 0:
        return vertex
    return (round(vertex[0] / epsilon), round(vertex[1] / epsilon), round(vertex[2] / epsilon))


def _bounded_float(value: object, fallback: float, lower: float, upper: float) -> float:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        parsed = fallback
    if not math.isfinite(parsed):
        parsed = fallback
    return min(upper, max(lower, parsed))


def _vertex3(vertex: object) -> tuple[float, float, float] | None:
    try:
        values = tuple(vertex)  # type: ignore[arg-type]
    except TypeError:
        return None
    if len(values) != 3:
        return None
    try:
        parsed = tuple(float(value) for value in values)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in parsed):
        return None
    return (parsed[0], parsed[1], parsed[2])


def _face_indices(face: object) -> tuple[int, int, int] | None:
    try:
        values = tuple(face)  # type: ignore[arg-type]
    except TypeError:
        return None
    if len(values) != 3:
        return None
    indices: list[int] = []
    for value in values:
        if isinstance(value, bool):
            return None
        try:
            index = value.__index__()  # type: ignore[attr-defined]
        except (AttributeError, TypeError):
            return None
        indices.append(int(index))
    return (indices[0], indices[1], indices[2])


def _mesh_topology_delta(original_mesh: object, mesh: object) -> dict[str, object]:
    before = _mesh_topology_summary(original_mesh)
    after = _mesh_topology_summary(mesh)
    changed_fields = [
        key
        for key in ("submesh_count", "vertex_count", "face_count", "index_count")
        if before[key] != after[key]
    ]
    return {
        "available": True,
        "topology_changed": bool(changed_fields),
        "changed_fields": changed_fields,
        "before": before,
        "after": after,
    }


def _mesh_topology_summary(mesh: object) -> dict[str, int]:
    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    face_count = sum(len(tuple(getattr(submesh, "faces", ()) or ())) for submesh in submeshes)
    return {
        "submesh_count": len(submeshes),
        "vertex_count": sum(len(tuple(getattr(submesh, "vertices", ()) or ())) for submesh in submeshes),
        "face_count": face_count,
        "index_count": face_count * 3,
    }


__all__ = [
    "ASSET_AUTHORING_DISCOVERY_SCHEMA",
    "ASSET_AUTHORING_MESH_HEALTH_SCHEMA",
    "ASSET_AUTHORING_SCENE_IMPORT_SCHEMA",
    "ASSET_AUTHORING_SOURCE_IMAGE_SCHEMA",
    "ASSET_AUTHORING_TANGENT_REPORT_SCHEMA",
    "ASSET_AUTHORING_UV_REPORT_SCHEMA",
    "AssetAuthoringService",
    "asset_authoring_discovery_report",
    "asset_authoring_fixture_manifest",
]
