"""Bind an output decision to the chosen path and its observed file versions."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from cdmw.core.filesystem import filesystem_path
from cdmw.core.windows_paths import is_junction


def output_revision(path: Path, *, exists: bool) -> str:
    """Fingerprint names and file stamps without reading multi-gigabyte archives."""
    root = filesystem_path(path)
    digest = hashlib.sha256(os.fsencode(os.path.normcase(str(root.resolve()))))
    if root.exists() != exists or root.is_symlink() or is_junction(root):
        raise ValueError(f"The destination changed or is a link. Check {path} before exporting again.")
    if not exists:
        return digest.hexdigest()

    def record(name: str, stat: os.stat_result) -> None:
        digest.update(os.fsencode(name))
        digest.update(repr((stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)).encode())

    def visit(folder: Path) -> None:
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda row: row.name):
                child = Path(entry.path)
                if entry.is_symlink() or is_junction(entry):
                    raise ValueError(f"The destination contains a link. Choose a different folder than {path}.")
                record(str(child.relative_to(root)), entry.stat(follow_symlinks=False))
                if entry.is_dir(follow_symlinks=False):
                    visit(child)

    record("", root.stat())
    if root.is_dir():
        visit(root)
    return digest.hexdigest()
