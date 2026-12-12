"""Windows path predicates also used on the supported Python 3.11 runtime."""

from __future__ import annotations

import ntpath
import os
from pathlib import Path
import re
import stat


def is_junction(entry: Path | os.DirEntry) -> bool:
    """Recognize directory mount points without following their targets."""
    native = getattr(entry, "is_junction", None)
    if native is not None:
        return native()
    if os.name != "nt":
        return False
    try:
        info = entry.stat(follow_symlinks=False)
    except FileNotFoundError:
        return False
    return getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


def is_reserved_name(name: str) -> bool:
    """Check a single Windows filename, including DOS devices with extensions."""
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    if name not in {".", ".."} and name.endswith((" ", ".")):
        return True
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
        return True
    stem = name.partition(".")[0].rstrip(" ").upper()
    return bool(re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", stem))
