"""Lightweight Rust Mesh Editor executable and protocol contract."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

RUST_MESH_EDITOR_PROTOCOL = "cdmw_rust_mesh_editor_protocol_v1"
RUST_MESH_AUTHORING_PACKAGE = "cdmw_rust_mesh_authoring_package_v1"
RUST_PREVIEW_PROTOCOL = "cdmw_rust_preview_protocol_v1"
RUST_PREVIEW_PACKAGE = "cdmw_rust_preview_package_v1"
RUST_PREVIEW_BACKEND = "cdmw_rust_preview_0.1"
RUST_MESH_CANDIDATE = "cdmw_rust_mesh_candidate_v1"
RUST_MESH_RENDERER = "wgpu_d3d12_rust"
RUST_MESH_EDIT_BACKEND = "cdmw_rust_mesh_0.1"
RUST_MESH_EDITOR_BINARY = "cdmw_mesh_lab.exe"
RUST_MESH_MAX_PAYLOAD_BYTES = 512 * 1024 * 1024
RUST_MESH_PROVENANCE_SCHEMA = "cdmw_rust_mesh_editor_build_provenance_v1"
RUST_MESH_PROVENANCE_FILE = "cdmw_mesh_lab.manifest.json"
RUST_SHADER_COMPILER_FILES = ("dxcompiler.dll", "dxil.dll")
RUST_MESH_CONTROL_CONTRACT_FILE = "cdmw_mesh_lab.control-contract.json"
RUST_MESH_CONTROL_CONTRACT_SCHEMA = "cdmw_rust_mesh_editor_control_contract_v2"
RUST_HAIR_AUTHORING_CAPABILITY = "hair_authoring_v2"
RUST_VERTEX_PARAMETERS_CAPABILITY = "vertex_parameters_v1"
RUST_MESH_DOCUMENT_BINARY_CAPABILITY = "mesh_document_binary_v1"
RUST_EMPTY_AUTHORING_PARTS_CAPABILITY = "empty_authoring_parts_v1"
# Optional hello capability: theme translation catalogues larger than one
# control line arrive as ordered parts. Both sides bound the catalogue alike.
RUST_UI_TRANSLATION_PARTS_CAPABILITY = "ui_translation_parts_v1"
RUST_UI_TRANSLATION_MAX_BYTES = 4 * 1024 * 1024
RUST_UI_TRANSLATION_MAX_ENTRIES = 10_000
# Optional hello capability: the helper takes "cdmw_command", which sends one of
# its panel buttons' commands as the button does (automated test runs only).
RUST_HOST_CDMW_COMMAND_CAPABILITY = "host_cdmw_command_v1"
# Optional hello capability: "cdmw_command" also takes the editing commands select,
# topology, mesh_action and configure_output_policy (AI connections edit by numbers).
RUST_HOST_EDIT_COMMANDS_CAPABILITY = "host_edit_commands_v1"
# Optional hello capability: "cdmw_command" also takes the Rig, Morph & Refit, Cloth,
# Layers, Hair and Import Replacement panels' commands by name.
RUST_HOST_PANEL_COMMANDS_CAPABILITY = "host_panel_commands_v1"
# Optional hello capability: the helper takes "highlight_part", which lights one part
# up in the 3D view without selecting it (the Textures panel's hover).
RUST_HOST_HIGHLIGHT_PART_CAPABILITY = "host_highlight_part_v1"
#: The helper draws the Blender Bridge panel and accepts `blender_bridge` host events.
RUST_HOST_BLENDER_BRIDGE_CAPABILITY = "host_blender_bridge_v1"
#: The helper draws Morph & Refit's Batch Queue drawer and accepts `refit_batch` host events.
RUST_HOST_REFIT_BATCH_CAPABILITY = "host_refit_batch_v1"
#: The helper's Rig page sends, and "cdmw_command" takes, the explicit-row weight edits
#: (rig_set_weight, rig_paint_stroke, smooth, prune, mirror, reference transfer) and the
#: rig_pose_* / rig_clip_* preview commands. An older helper closes on these names.
RUST_HOST_RIG_TOOLS_CAPABILITY = "host_rig_tools_v1"
# Optional hello capability: "cdmw_command" also takes vertex_edit, hair_begin, hair_texture_export,
# export_free_edit, import_editable_package, morph_export_recipe, morph_export_preset and
# replacement_export_rig, with the path a button's file dialog would give.
RUST_HOST_OUTPUT_COMMANDS_CAPABILITY = "host_output_commands_v1"
# Optional hello capability: the helper takes "set_camera" and answers with a "camera" event.
RUST_HOST_CAMERA_CAPABILITY = "host_camera_v1"
# Optional hello capability: the helper takes "set_view_state" (selection shape, operation
# and X-ray, brush, overlay colours and sizes, part visibility) and answers with a
# "view_state" event.
RUST_HOST_VIEW_STATE_CAPABILITY = "host_view_state_v1"
# Optional hello capability: set_view_state also takes the lighting preset and the Studio
# look (wetness, exposure, light_rotation, reset "look"), and view_state reports them.
RUST_HOST_VIEW_LOOK_CAPABILITY = "host_view_look_v1"
# Optional hello capability: the helper takes "editor_control" for the controls its hello
# lists under "editor_controls" (Hair Tools' panel ...) and answers each with an
# "editor_control" event; "cdmw_command" also takes hair_import_custom.
RUST_HOST_EDITOR_CONTROLS_CAPABILITY = "host_editor_controls_v1"
RUST_MESH_REQUIRED_CAPABILITIES = (
    "embedded_child_window_v1",
    "rust_preview_runtime_v1",
    RUST_HAIR_AUTHORING_CAPABILITY,
    RUST_MESH_DOCUMENT_BINARY_CAPABILITY,
    RUST_EMPTY_AUTHORING_PARTS_CAPABILITY,
)
RUST_PREVIEW_REQUIRED_CAPABILITIES = (
    "preview_profile_read_only_v1",
    "preview_session_v1",
    "resident_package_load_v1",
    "resident_preview_package_replace_v2",
    "absolute_camera_state_v1",
    "view_state_changed_v1",
    "viewport_display_modes_v1",
    "read_only_part_pick_v1",
    "overlay_state_update_v1",
    "skeleton_overlay_v1",
    "pbd_cloth_overlay_v1",
    "deterministic_offscreen_capture_v1",
    "comparison_scene_v1",
    "alignment_preview_v1",
    "static_replacement_mesh_input_v1",
    "effect_particle_preview_v1",
    "translucent_material_preview_v1",
    "ui_theme_state_v1",
    "ui_localization_v1",
)


@dataclass(frozen=True, slots=True)
class RustMeshExecutableResolution:
    resolved_path: str = ""
    source: str = "missing"
    exists: bool = False
    is_file: bool = False
    configured_path: str = ""
    env_path: str = ""
    frozen_root: str = ""
    exe_root: str = ""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def rust_mesh_editor_candidate_paths(
    *,
    configured_path: Path | str | None = None,
    env_path: str = "",
    frozen_root: Path | None = None,
    exe_root: Path | None = None,
) -> tuple[tuple[str, Path], ...]:
    candidates: list[tuple[str, Path]] = []
    configured_text = str(configured_path or "").strip()
    if configured_text:
        candidates.append(("configured", Path(configured_text).expanduser()))
    if str(env_path or "").strip():
        candidates.append(("environment", Path(env_path).expanduser()))
    for source, root in (("frozen", frozen_root), ("executable", exe_root)):
        if root is None:
            continue
        candidates.extend(
            (
                (source, root / "native" / "rust_mesh_editor" / RUST_MESH_EDITOR_BINARY),
                (
                    f"{source}_internal",
                    root
                    / "_internal"
                    / "native"
                    / "rust_mesh_editor"
                    / RUST_MESH_EDITOR_BINARY,
                ),
            )
        )
    root = _repo_root()
    candidates.extend(
        (
            (
                "native_release",
                root
                / "native"
                / "rust_mesh_editor"
                / "build"
                / "Release"
                / RUST_MESH_EDITOR_BINARY,
            ),
            (
                "source_release",
                root
                / "tools"
                / "rust_mesh_lab"
                / "target"
                / "release"
                / RUST_MESH_EDITOR_BINARY,
            ),
            (
                "source_debug",
                root
                / "tools"
                / "rust_mesh_lab"
                / "target"
                / "debug"
                / RUST_MESH_EDITOR_BINARY,
            ),
        )
    )
    return tuple(candidates)


def resolve_rust_mesh_editor(
    configured_path: Path | str | None = None,
) -> RustMeshExecutableResolution:
    configured_text = str(configured_path or "").strip()
    env_path = os.environ.get("CDMW_RUST_MESH_EDITOR_EXE", "").strip()
    frozen_root = (
        Path(str(getattr(sys, "_MEIPASS", "")))
        if str(getattr(sys, "_MEIPASS", "") or "").strip()
        else None
    )
    exe_root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None
    first_existing: tuple[str, Path] | None = None
    for source, candidate in rust_mesh_editor_candidate_paths(
        configured_path=configured_path,
        env_path=env_path,
        frozen_root=frozen_root,
        exe_root=exe_root,
    ):
        if candidate.exists() and first_existing is None:
            first_existing = (source, candidate)
        if candidate.is_file():
            return RustMeshExecutableResolution(
                resolved_path=str(candidate.resolve()),
                source=source,
                exists=True,
                is_file=True,
                configured_path=configured_text,
                env_path=env_path,
                frozen_root=str(frozen_root or ""),
                exe_root=str(exe_root or ""),
            )
    if first_existing is not None:
        source, candidate = first_existing
        return RustMeshExecutableResolution(
            resolved_path=str(candidate.resolve()),
            source=source,
            exists=True,
            is_file=False,
            configured_path=configured_text,
            env_path=env_path,
            frozen_root=str(frozen_root or ""),
            exe_root=str(exe_root or ""),
        )
    missing = Path(configured_text).expanduser() if configured_text else None
    if missing is None and env_path:
        missing = Path(env_path).expanduser()
    return RustMeshExecutableResolution(
        resolved_path=str(missing or ""),
        source="missing",
        configured_path=configured_text,
        env_path=env_path,
        frozen_root=str(frozen_root or ""),
        exe_root=str(exe_root or ""),
    )


def rust_mesh_editor_file_signature(resolution: RustMeshExecutableResolution) -> str:
    """Return a cheap cache identity for both executable and provenance inputs.

    This signature is only a cache invalidation aid. Launch authorization always
    re-runs :func:`validate_rust_mesh_editor_package`, including its SHA-256
    check, immediately before starting the integrated process.
    """

    resolved_text = str(resolution.resolved_path or "").strip()
    if not resolved_text:
        return ""
    executable = Path(resolved_text)
    manifest = executable.with_name(RUST_MESH_PROVENANCE_FILE)
    control_contract = executable.with_name(RUST_MESH_CONTROL_CONTRACT_FILE)

    def file_identity(path: Path) -> str:
        try:
            stat = path.stat()
        except OSError:
            return f"{path.resolve()}|missing"
        return (
            f"{path.resolve()}|{stat.st_dev}|{stat.st_ino}|"
            f"{stat.st_size}|{stat.st_mtime_ns}"
        )

    return (
        f"executable={file_identity(executable)}|manifest={file_identity(manifest)}|"
        f"control_contract={file_identity(control_contract)}|"
        + "|".join(file_identity(executable.with_name(name)) for name in RUST_SHADER_COMPILER_FILES)
    )


@lru_cache(maxsize=16)
def _executable_sha256(path: str, signature: tuple[int, ...]) -> str:
    executable = Path(path)
    digest = hashlib.sha256()
    with executable.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    if _executable_hash_signature(executable) != signature:
        raise OSError("executable changed while being hashed")
    return digest.hexdigest()


def _executable_hash_signature(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino


_VALIDATION_CACHE: dict[tuple[str, tuple[tuple[str, tuple[int, ...]], ...]], str] = {}


def _package_validation_cache_key(
    executable: Path,
) -> tuple[str, tuple[tuple[str, tuple[int, ...]], ...]] | None:
    import time as _time

    paths = [
        executable,
        executable.with_name(RUST_MESH_PROVENANCE_FILE),
        executable.with_name(RUST_MESH_CONTROL_CONTRACT_FILE),
        *(executable.with_name(name) for name in RUST_SHADER_COMPILER_FILES),
    ]
    now_ns = _time.time_ns()
    sigs: list[tuple[str, tuple[int, ...]]] = []
    for path in paths:
        try:
            sig = _executable_hash_signature(path)
        except OSError:
            if path.name in RUST_SHADER_COMPILER_FILES:
                sigs.append((path.name, ()))
                continue
            return None
        if now_ns - sig[1] < 2_000_000_000:
            return None
        sigs.append((path.name, sig))
    return (str(executable.resolve()), tuple(sigs))


def validate_rust_mesh_editor_package(
    resolution: RustMeshExecutableResolution,
) -> str:
    """Return a visible incompatibility reason for an integrated Rust helper."""

    if not resolution.is_file:
        return "cdmw_mesh_lab.exe was not found"
    executable = Path(resolution.resolved_path)
    if not executable.is_file():
        return "cdmw_mesh_lab.exe was not found"
    cache_key = _package_validation_cache_key(executable)
    if cache_key is not None and cache_key in _VALIDATION_CACHE:
        return _VALIDATION_CACHE[cache_key]
    reason = _validate_rust_mesh_editor_package_uncached(executable)
    if cache_key is not None and reason == "":
        if len(_VALIDATION_CACHE) >= 16:
            _VALIDATION_CACHE.clear()
        _VALIDATION_CACHE[cache_key] = ""
    return reason


def _validate_rust_mesh_editor_package_uncached(executable: Path) -> str:
    manifest_path = executable.with_name(RUST_MESH_PROVENANCE_FILE)
    if not manifest_path.is_file():
        return "provenance manifest is missing"
    try:
        if manifest_path.stat().st_size > 256 * 1024:
            return "provenance manifest is oversized"
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError):
        return "provenance manifest is unreadable"
    if not isinstance(payload, dict):
        return "provenance manifest is unreadable"
    expected = {
        "schema": RUST_MESH_PROVENANCE_SCHEMA,
        "renderer": RUST_MESH_RENDERER,
        "edit_backend": RUST_MESH_EDIT_BACKEND,
        "protocol": RUST_MESH_EDITOR_PROTOCOL,
        "authoring_package": RUST_MESH_AUTHORING_PACKAGE,
        "preview_protocol": RUST_PREVIEW_PROTOCOL,
        "preview_package": RUST_PREVIEW_PACKAGE,
        "preview_backend": RUST_PREVIEW_BACKEND,
        "control_contract": RUST_MESH_CONTROL_CONTRACT_FILE,
        "control_contract_schema": RUST_MESH_CONTROL_CONTRACT_SCHEMA,
    }
    for key, value in expected.items():
        if str(payload.get(key, "") or "") != value:
            return f"provenance {key} does not match"
    if payload.get("locked_dependencies") is not True:
        return "helper was not built with locked dependencies"
    capabilities = payload.get("capabilities", ())
    if not isinstance(capabilities, list) or not set(RUST_MESH_REQUIRED_CAPABILITIES).issubset(
        {str(value or "") for value in capabilities}
    ):
        return "helper does not support the required embedded Mesh Editor, Hair authoring, binary mesh document, and empty authoring part capabilities"
    preview_capabilities = payload.get("preview_capabilities", ())
    if not isinstance(preview_capabilities, list) or not set(
        RUST_PREVIEW_REQUIRED_CAPABILITIES
    ).issubset({str(value or "") for value in preview_capabilities}):
        return "helper does not support the complete Archive Preview contract"
    expected_hash = str(payload.get("executable_sha256", "") or "").strip().lower()
    if len(expected_hash) != 64:
        return "provenance executable hash is invalid"
    try:
        actual_hash = _executable_sha256(str(executable.resolve()), _executable_hash_signature(executable))
    except OSError:
        return "executable could not be hashed"
    if actual_hash != expected_hash:
        return "executable hash does not match its provenance manifest"
    # Older compatible helpers did not bundle DXC. A manifest which declares
    # it must never silently fall back to another compiler after a missing or
    # replaced DLL; these files also participate in the launch cache identity.
    compiler_files = payload.get("shader_compiler_files")
    if compiler_files is not None:
        if not isinstance(compiler_files, dict) or set(compiler_files) != set(RUST_SHADER_COMPILER_FILES):
            return "shader compiler provenance is invalid"
        for name in RUST_SHADER_COMPILER_FILES:
            path = executable.with_name(name)
            try:
                digest = _executable_sha256(str(path.resolve()), _executable_hash_signature(path))
            except OSError:
                return f"shader compiler file is missing or unreadable: {name}"
            if digest != str(compiler_files[name]).lower():
                return f"shader compiler hash does not match its provenance manifest: {name}"
    contract_path = executable.with_name(RUST_MESH_CONTROL_CONTRACT_FILE)
    if not contract_path.is_file():
        return "control contract is missing"
    expected_contract_hash = str(payload.get("control_contract_sha256", "") or "").strip().lower()
    if len(expected_contract_hash) != 64:
        return "provenance control contract hash is invalid"
    contract_digest = hashlib.sha256()
    try:
        if contract_path.stat().st_size > 8 * 1024 * 1024:
            return "control contract is oversized"
        with contract_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                contract_digest.update(chunk)
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError):
        return "control contract is unreadable"
    if contract_digest.hexdigest().lower() != expected_contract_hash:
        return "control contract hash does not match its provenance manifest"
    if not isinstance(contract, dict) or contract.get("schema") != RUST_MESH_CONTROL_CONTRACT_SCHEMA:
        return "control contract schema does not match"
    if contract.get("ok") is not True:
        return "control contract did not pass"
    return ""


__all__ = [
    "RUST_EMPTY_AUTHORING_PARTS_CAPABILITY",
    "RUST_MESH_AUTHORING_PACKAGE",
    "RUST_MESH_CANDIDATE",
    "RUST_MESH_EDITOR_BINARY",
    "RUST_MESH_CONTROL_CONTRACT_FILE",
    "RUST_MESH_CONTROL_CONTRACT_SCHEMA",
    "RUST_MESH_EDITOR_PROTOCOL",
    "RUST_MESH_EDIT_BACKEND",
    "RUST_MESH_MAX_PAYLOAD_BYTES",
    "RUST_MESH_PROVENANCE_FILE",
    "RUST_MESH_PROVENANCE_SCHEMA",
    "RUST_MESH_RENDERER",
    "RUST_MESH_REQUIRED_CAPABILITIES",
    "RUST_PREVIEW_BACKEND",
    "RUST_PREVIEW_PACKAGE",
    "RUST_PREVIEW_PROTOCOL",
    "RUST_PREVIEW_REQUIRED_CAPABILITIES",
    "RUST_UI_TRANSLATION_MAX_BYTES",
    "RUST_UI_TRANSLATION_MAX_ENTRIES",
    "RUST_UI_TRANSLATION_PARTS_CAPABILITY",
    "RustMeshExecutableResolution",
    "resolve_rust_mesh_editor",
    "rust_mesh_editor_candidate_paths",
    "rust_mesh_editor_file_signature",
    "validate_rust_mesh_editor_package",
]
