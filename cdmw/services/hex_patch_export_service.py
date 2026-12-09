"""Export fixed-size in-place hex patches as DMM archive-group mods or loose files."""

from __future__ import annotations

import json
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.atomic_file import atomic_publish_directory, atomic_write_bytes
from cdmw.core.hex_inspector import coalesce_byte_patches
from cdmw.core.protected_roots import check_writable
from cdmw.domain.archives.mutation import ArchivePatchRequest
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.packages.layout import sanitize_mod_package_folder_name
from cdmw.models import ArchiveEntry
from cdmw.services.archive_overlay_package_service import export_archive_overlay_package

HEX_PATCH_MAX_FILE_BYTES = 128 * 1024 * 1024
HEX_PATCH_GENERATOR = "Crimson Desert Mod Workbench - hex inspector"
DMM_ARCHIVE_GROUP = "0036"


@dataclass(frozen=True, slots=True)
class HexPatchModResult:
    folder: Path
    replaced: bool
    title: str
    group: str
    path: str
    patch_count: int
    changed_bytes: int


def _normal(path: object) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/")


def _game_root(entry: ArchiveEntry) -> Optional[Path]:
    pamt = getattr(entry, "pamt_path", None)
    return Path(pamt).parent.parent if pamt else None


def _staging_parent(folder: Path) -> Path:
    above = folder.parent.parent
    if above != folder.parent and above.drive.lower() == folder.parent.drive.lower():
        try:
            probe = Path(tempfile.mkdtemp(prefix=".cdmw-hex-probe-", dir=above))
        except OSError:
            return folder.parent
        probe.rmdir()
        return above
    return folder.parent


def _manifest_generator(folder: Path) -> str:
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(manifest, dict):
        return ""
    return str(manifest.get("generator", "") or "")


def hex_patch_mod_destination(parent: Path, title: str) -> tuple[Path, bool]:
    """The mod folder for `title` under `parent`, and whether it replaces one CDMW's hex inspector wrote."""

    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("Name the mod before exporting it.")
    folder = Path(parent) / sanitize_mod_package_folder_name(clean_title)
    if not folder.exists():
        return folder, False
    generator = _manifest_generator(folder)
    if folder.is_dir() and generator == HEX_PATCH_GENERATOR:
        return folder, True
    if folder.is_dir() and generator.startswith("Crimson Desert Mod Workbench"):
        raise ValueError(
            f"{folder.name} is another kind of mod CDMW wrote, not a hex patch mod. Choose another mod name."
        )
    raise ValueError(
        f"A folder named {folder.name} already exists and CDMW did not write it. Choose another mod name."
    )


def write_hex_patch_dmm_mod(
    entry: ArchiveEntry,
    original: bytes,
    edited: bytes,
    *,
    parent: Path,
    title: str,
    description: str = "",
    author: str = "",
    version: str = "1.0",
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> HexPatchModResult:
    """Write an in-place byte-patched archive file as a DMM archive-group mod."""

    original_bytes = bytes(original)
    edited_bytes = bytes(edited)
    if len(edited_bytes) != len(original_bytes):
        raise ValueError("In-place hex patches must keep the exact file size.")
    if edited_bytes == original_bytes:
        raise ValueError("There are no byte changes to export.")

    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("Name the mod before exporting it.")
    patches = coalesce_byte_patches(original_bytes, edited_bytes)
    changed_bytes = sum(len(patch.new_bytes) for patch in patches)
    folder, replaced = hex_patch_mod_destination(Path(parent), clean_title)
    check_writable(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)

    target_path = _normal(entry.path)
    clean_desc = str(description or "").strip() or (
        f"In-place byte patch for {target_path} ({len(patches)} patch(es), {changed_bytes} byte(s) changed)."
    )
    requests = [ArchivePatchRequest(entry, edited_bytes)]
    with tempfile.TemporaryDirectory(prefix=".cdmw-hex-", dir=_staging_parent(folder)) as staging:
        stage = Path(staging) / folder.name
        stage.mkdir()
        shared = export_archive_overlay_package(
            requests,
            package_root=stage,
            group=DMM_ARCHIVE_GROUP,
            game_root=_game_root(entry),
            on_log=on_log,
            stop_event=stop_event,
        )
        packaged = parse_archive_pamt(stage / shared.group / "0.pamt")
        if len(packaged) != 1 or read_archive_entry_data(packaged[0])[0] != edited_bytes:
            raise ValueError("The written mod archive does not read back as the patched bytes.")
        manifest = {
            "format": "v1",
            "schema_version": 1,
            "kind": "archive_override_mod",
            "name": clean_title,
            "title": clean_title,
            "game": "Crimson Desert",
            "target_game": shared.target_game,
            "version": str(version or "1.0").strip() or "1.0",
            "author": str(author or "").strip(),
            "description": clean_desc,
            "generator": HEX_PATCH_GENERATOR,
            "files_dir": ".",
            "manager_targets": ["dmm"],
            "structure": "archive_group",
            "archive_group": shared.group,
            "file_count": shared.file_count,
            "overrides": list(shared.paths),
            "changed_bytes": changed_bytes,
            "byte_patches": [
                {
                    "offset": f"0x{patch.offset:X}",
                    "old": patch.old_bytes.hex(" ").upper(),
                    "new": patch.new_bytes.hex(" ").upper(),
                }
                for patch in patches[:256]
            ],
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (stage / "modinfo.json").write_text(
            json.dumps(
                {
                    "name": clean_title,
                    "title": clean_title,
                    "version": manifest["version"],
                    "author": manifest["author"],
                    "description": clean_desc,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        patch_lines = "".join(
            f"  0x{patch.offset:08X}: {patch.old_bytes.hex(' ').upper()} -> {patch.new_bytes.hex(' ').upper()}\n"
            for patch in patches[:64]
        )
        if len(patches) > 64:
            patch_lines += f"  ... and {len(patches) - 64} more patch(es)\n"
        (stage / "README.txt").write_text(
            f"{clean_title}\n\n{clean_desc}\n\nPatched file:\n  {target_path}\n\nByte patches:\n{patch_lines}\n"
            "Experimental: raw byte patches are tied to the target game build. "
            "Disable the mod in DMM to undo it. The game's own files were only read.\n",
            encoding="utf-8",
        )
        raise_if_cancelled(stop_event, "Hex patch mod export cancelled.")
        hex_patch_mod_destination(Path(parent), clean_title)
        atomic_publish_directory(stage, folder, replace_existing=True)

    return HexPatchModResult(
        folder=folder,
        replaced=replaced,
        title=clean_title,
        group=shared.group,
        path=target_path,
        patch_count=len(patches),
        changed_bytes=changed_bytes,
    )


def write_patched_loose_file(edited: bytes, destination: Path) -> Path:
    """Atomically write patched bytes to a user-chosen loose destination path."""

    target = Path(destination)
    check_writable(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(target, bytes(edited))
    return target


__all__ = [
    "DMM_ARCHIVE_GROUP",
    "HEX_PATCH_GENERATOR",
    "HEX_PATCH_MAX_FILE_BYTES",
    "HexPatchModResult",
    "hex_patch_mod_destination",
    "write_hex_patch_dmm_mod",
    "write_patched_loose_file",
]
