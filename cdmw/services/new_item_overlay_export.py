"""Write a plan as a standalone archive-group package for DMM.

The package uses ``0036/0.pamt`` and ``0036/0.paz``, independently of free slots
in the game. DMM recognises that package name and assigns its own mounted group.
Other numeric names take DMM's replacement route and lose newly added paths.

The shared archive builder writes into staging. Publication retains authoring
records in CDMW's local history and removes the supplied mount list, which DMM
rebuilds itself. DMM registers the archived DDS textures, so ``meta/0.pathc``
is omitted as well.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence, Tuple

__all__ = ["OverlayModExport", "export_loose_dmm_mod", "export_overlay_mod"]


@dataclass(frozen=True, slots=True)
class OverlayModExport:
    """What was written into the mod folder."""

    package_root: Path
    group: str
    file_count: int
    payload_bytes: int
    paths: Tuple[str, ...]
    metadata_files: Tuple[str, ...]
    mount_list_written: bool


def export_overlay_mod(
    plan,
    package_root: Path,
    *,
    group: str = "",
    title: str = "",
    description: str = "",
    author: str = "",
    version: str = "1.0.0",
    created_utc: str = "",
    game_root: Optional[Path] = None,
    on_log: Optional[Callable[[str], None]] = None,
    compatibility=None,
    stop_event=None,
) -> OverlayModExport:
    """Write `plan` into `package_root` as an archive group with its mount list.

    `game_root` supplies compatibility evidence and a temporary mount list. DMM
    publication removes that list; the package group name selects standalone loading.
    """

    from cdmw.services.archive_overlay_package_service import export_archive_overlay_package

    shared = export_archive_overlay_package(
        plan.patches,
        plan.additions,
        package_root=Path(package_root),
        group=group,
        game_root=game_root,
        metadata_files=tuple(
            (write.path, write.payload_data) for write in getattr(plan, "meta_files", ())
        ),
        for_dmm=True,
        on_log=on_log,
        compatibility=compatibility,
        stop_event=stop_event,
    )
    root = shared.package_root
    name = shared.group
    written = list(shared.metadata_files)

    spec = plan.spec
    manifest = {
        "format": "v1",
        "schema_version": 1,
        "kind": "archive_override_mod",
        "name": title or f"New item {spec.internal_name}",
        "title": title or f"New item {spec.internal_name}",
        "game": "Crimson Desert",
        "target_game": shared.target_game,
        "version": version,
        "author": author,
        "description": description or f"Adds {spec.internal_name} (item {spec.item_key}) cloned from item {spec.template_key}.",
        "generator": "Crimson Desert Mod Workbench - Create New Item",
        "files_dir": ".",
        "manager_targets": ["dmm"],
        "manager_target_labels": ["Definitive Mod Manager"],
        "structure": "archive_group",
        "archive_group": name,
        "file_count": shared.file_count,
        "created_utc": created_utc,
        "overrides": list(shared.paths),
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (root / "modinfo.json").write_text(
        json.dumps(
            {
                "name": manifest["name"],
                "version": version,
                "author": author,
                "description": manifest["description"],
                "title": manifest["title"],
                "created_utc": created_utc,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "README.txt").write_text(
        "\n".join(
            [
                manifest["title"],
                "=" * len(manifest["title"]),
                "",
                manifest["description"],
                "",
                "What this is",
                "------------",
                f"A standalone archive group ({name}/0.pamt and 0.paz) holding {shared.file_count} file(s), the shape DMM mounts",
                "ahead of the archives the game shipped. The shipped archives are not modified by installing it.",
                "",
                "How to use it",
                "-------------",
                "1. Place this folder inside your mod manager's mods folder.",
                "2. Enable it and mount.",
                f"Keep the {name} folder name inside this package; DMM selects the installed archive directory.",
                "",
                "Two of these cannot both be enabled: each carries the whole item table, so the one mounted last owns it.",
                "Build the second item into the same folder instead, and one group holds both.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return OverlayModExport(
        package_root=root,
        group=name,
        file_count=shared.file_count,
        payload_bytes=shared.payload_bytes,
        paths=shared.paths,
        metadata_files=("manifest.json", "modinfo.json", "README.txt", *written),
        mount_list_written=shared.mount_list_written,
    )



def export_loose_dmm_mod(
    plan,
    package_root: Path,
    *,
    title: str = "",
    description: str = "",
    author: str = "",
    version: str = "1.0.0",
    created_utc: str = "",
    game_root: Optional[Path] = None,
    on_log: Optional[Callable[[str], None]] = None,
    compatibility=None,
    stop_event=None,
) -> OverlayModExport:
    """Write `plan` into `package_root` as exposed game-relative loose files for DMM 5+."""

    from dataclasses import replace

    from cdmw.core.atomic_file import atomic_write_bytes
    from cdmw.core.mod_compatibility import capture_patch_compatibility, write_compatibility
    from cdmw.domain.archives.safety import safe_archive_output_path
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.dmm_send import _plain_copy

    root = Path(package_root)
    meta_files = tuple((write.path, write.payload_data) for write in getattr(plan, "meta_files", ()))
    if compatibility is None:
        compatibility = capture_patch_compatibility(
            plan.patches,
            plan.additions,
            game_root=game_root,
            metadata_files=meta_files,
            stop_event=stop_event,
        )
    compatibility = replace(
        compatibility,
        files=tuple(row for row in compatibility.files if row["path"].casefold() not in {"meta/0.pathc", "meta/0.papgt"}),
        originals={path: data for path, data in compatibility.originals.items() if path.casefold() not in {"meta/0.pathc", "meta/0.papgt"}},
    )

    files: dict[str, bytes] = {}
    for request in plan.patches:
        raise_if_cancelled(stop_event, "Loose mod export cancelled while collecting patches.")
        path = str(request.entry.path).replace("\\", "/").strip("/")
        if path.casefold() in {"meta/0.pathc", "meta/0.papgt"}:
            continue
        files[path] = _plain_copy(path, bytes(request.payload_data))
    for addition in plan.additions:
        raise_if_cancelled(stop_event, "Loose mod export cancelled while collecting additions.")
        path = str(addition.path).replace("\\", "/").strip("/")
        if path.casefold() in {"meta/0.pathc", "meta/0.papgt"}:
            continue
        files[path] = _plain_copy(path, bytes(addition.payload_data))
    for meta_path, payload in meta_files:
        raise_if_cancelled(stop_event, "Loose mod export cancelled before metadata publication.")
        norm_meta = str(meta_path).replace("\\", "/").strip("/")
        if norm_meta.casefold() in {"meta/0.pathc", "meta/0.papgt"}:
            continue
        files[norm_meta] = bytes(payload)
    if not files:
        raise ValueError("A loose DMM mod needs at least one file.")

    root.mkdir(parents=True, exist_ok=True)
    # Remove any packed archive groups carried from an earlier archive-group export in staging.
    for pamt_file in list(root.glob("*/0.pamt")):
        group_dir = pamt_file.parent
        if group_dir.name.isdigit() and (group_dir / "0.paz").is_file():
            for archive_name in ("0.pamt", "0.paz"):
                (group_dir / archive_name).unlink(missing_ok=True)
            if group_dir.is_dir() and not any(group_dir.iterdir()):
                group_dir.rmdir()
    for stale_meta in ("meta/0.pathc", "meta/0.papgt"):
        old_meta = safe_archive_output_path(
            root,
            stale_meta,
            error_message="Loose mod export metadata path escapes the package.",
        )
        old_meta.unlink(missing_ok=True)
        if old_meta.parent.is_dir() and not any(old_meta.parent.iterdir()):
            old_meta.parent.rmdir()

    payload_bytes = 0
    paths = tuple(sorted(files))
    for rel_path in paths:
        raise_if_cancelled(stop_event, "Loose mod export cancelled while writing files.")
        target = safe_archive_output_path(
            root,
            rel_path,
            error_message=f"Loose mod file path escapes the package: {rel_path}",
        )
        data = files[rel_path]
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, data)
        payload_bytes += len(data)

    written_compat = tuple(path.name for path in write_compatibility(root, compatibility, stop_event=stop_event))
    spec = plan.spec
    new_paths = sorted(
        str(path).replace("\\", "/").strip("/")
        for path in (getattr(plan, "new_paths", ()) or ())
        if str(path).replace("\\", "/").strip("/")
    )
    manifest = {
        "format": "v1",
        "schema_version": 1,
        "kind": "archive_loose_mod",
        "name": title or f"New item {spec.internal_name}",
        "title": title or f"New item {spec.internal_name}",
        "game": "Crimson Desert",
        "target_game": compatibility.target_game,
        "version": version,
        "author": author,
        "description": description or f"Adds {spec.internal_name} (item {spec.item_key}) cloned from item {spec.template_key}.",
        "generator": "Crimson Desert Mod Workbench - Create New Item",
        "files_dir": ".",
        "manager_targets": ["dmm"],
        "manager_target_labels": ["Definitive Mod Manager"],
        "structure": "game_relative",
        "file_count": len(paths),
        "new_paths": new_paths,
        "created_utc": created_utc,
        "overrides": list(paths),
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (root / "modinfo.json").write_text(
        json.dumps(
            {
                "name": manifest["name"],
                "version": version,
                "author": author,
                "description": manifest["description"],
                "title": manifest["title"],
                "created_utc": created_utc,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "README.txt").write_text(
        "\n".join(
            [
                manifest["title"],
                "=" * len(manifest["title"]),
                "",
                manifest["description"],
                "",
                "What this is",
                "------------",
                f"Loose game-relative files ({len(paths)} file(s)) for DMM 5 or newer, so .pac_xml materials,",
                ".pami definitions and .dds textures can be inspected or edited directly on disk.",
                "The shipped game archives are not modified when installing or editing this folder.",
                "Exported files are checked offline only; behavior in the running game is untested.",
                "",
                "How to use it",
                "-------------",
                "1. Place this folder inside DMM's mods folder.",
                "2. Enable it (and any companion item registrations entry) in DMM 5+, then click Mount.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    if on_log is not None:
        on_log(f"Wrote {len(paths)} loose file(s), {payload_bytes:,} bytes.")
    return OverlayModExport(
        package_root=root,
        group="",
        file_count=len(paths),
        payload_bytes=payload_bytes,
        paths=paths,
        metadata_files=("manifest.json", "modinfo.json", "README.txt", *written_compat),
        mount_list_written=False,
    )
