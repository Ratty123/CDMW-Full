"""Publish a studio mod and its optional, single-folder DMM archive together."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
from typing import Callable
import zipfile

from cdmw.core.atomic_file import atomic_publish_directory, atomic_publish_paths
from cdmw.core.protected_roots import check_writable
from cdmw.services.mod_output_revision import output_revision


def _is_copy(folder: Path, archive: Path) -> bool:
    """Only refresh a previous ZIP if all its contents still match the old mod."""
    try:
        with zipfile.ZipFile(archive) as source:
            files = {path.relative_to(folder.parent).as_posix(): path
                     for path in folder.rglob("*") if path.is_file()}
            if not files or len(files) != len(source.infolist()) or set(files) != set(source.namelist()):
                return False
            for name, path in files.items():
                if path.stat().st_size != source.getinfo(name).file_size:
                    return False
                with source.open(name) as packed, path.open("rb") as original:
                    if hashlib.file_digest(packed, "sha256").digest() != hashlib.file_digest(original, "sha256").digest():
                        return False
            return True
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        return False


def _publish_zip(folder: Path, *, stage: Path | None = None, replaced: bool = False,
                 target: Path | None = None, check_ready: Callable[[], None] | None = None) -> Path:
    # A dotted mod title is a directory name. Its final segment belongs in the ZIP name.
    archive = target if target is not None else folder.with_name(folder.name + ".zip")
    if target is not None and archive.resolve().is_relative_to(folder.resolve()):
        raise ValueError(f"Choose a ZIP destination outside the mod folder: {archive}")
    check_writable(archive)
    archive.parent.mkdir(parents=True, exist_ok=True)
    replace_zip = archive.exists()
    revision = output_revision(archive, exists=replace_zip)
    if replace_zip and target is None and not ((stage is None or replaced) and _is_copy(folder, archive)):
        raise FileExistsError(f"Choose another mod name or move the existing ZIP first: {archive}")
    root = stage or folder
    # A standalone ZIP can be saved on a different drive from its source.
    with tempfile.TemporaryDirectory(prefix=".cdmw-zip-", dir=archive.parent) as temp:
        staged_zip = Path(temp) / archive.name
        with zipfile.ZipFile(staged_zip, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    output.write(path, (Path(folder.name) / path.relative_to(root)).as_posix())
        if check_ready is not None:
            check_ready()
        if output_revision(archive, exists=replace_zip) != revision:
            raise ValueError(f"The ZIP changed during export: {archive}")
        pairs = [] if stage is None else [(stage, folder)]
        allowed = [folder] if replaced else []
        if replace_zip:
            allowed.append(archive)
        atomic_publish_paths([*pairs, (staged_zip, archive)], replace_only=allowed)
    return archive


def zip_studio_mod(folder: Path, target: Path | None = None) -> Path:
    return _publish_zip(folder, target=target)


def publish_studio_mod(stage: Path, folder: Path, *, replaced: bool, make_zip: bool,
                       check_ready: Callable[[], None]) -> Path | None:
    if make_zip:
        return _publish_zip(folder, stage=stage, replaced=replaced, check_ready=check_ready)
    check_ready()
    atomic_publish_directory(stage, folder, replace_existing=replaced)
    return None
