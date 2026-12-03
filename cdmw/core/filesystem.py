"""Native filesystem paths and handle-pinned directory operations for internal file I/O."""

from __future__ import annotations

import ctypes
import functools
import logging
import os
import stat
from ctypes import wintypes
from pathlib import Path

if os.name == "nt":
    import msvcrt

_logger = logging.getLogger(__name__)

_WIN32_DELETE = 0x00010000
_WIN32_FILE_READ_ATTRIBUTES = 0x0080
_WIN32_FILE_SHARE_READ = 0x00000001
_WIN32_FILE_SHARE_WRITE = 0x00000002
_WIN32_OPEN_EXISTING = 3
_WIN32_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_WIN32_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_WIN32_FILE_RENAME_INFO = 3
_WIN32_ERROR_FILE_NOT_FOUND = 2
_WIN32_ERROR_PATH_NOT_FOUND = 3


def filesystem_path(path: Path | str) -> Path:
    """Allow Windows file I/O beyond MAX_PATH without a machine-wide policy.

    Normalize before adding the extended prefix, which disables Win32's own
    slash/dot normalization. Keep logical paths in settings and cache identities.
    """
    if os.name != "nt":
        return Path(path)
    value = os.fspath(path)
    if value.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(value)
    value = os.path.abspath(value)
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


@functools.lru_cache(maxsize=1)
def _windows_filesystem_api():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.SetFileInformationByHandle.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _win32_rename_handle(api: object, handle: int, destination: Path) -> None:
    dest_text = os.path.abspath(os.fspath(destination))
    if len(dest_text) >= 248:
        dest_text = os.fspath(filesystem_path(dest_text))
    name_bytes = dest_text.encode("utf-16-le") + b"\x00\x00"

    class _FileRenameInfo(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("RootDirectory", wintypes.HANDLE),
            ("FileNameLength", wintypes.DWORD),
            ("FileName", ctypes.c_byte * len(name_bytes)),
        ]

    rename_info = _FileRenameInfo()
    rename_info.Flags = 0
    rename_info.RootDirectory = None
    rename_info.FileNameLength = len(name_bytes) - 2
    ctypes.memmove(rename_info.FileName, name_bytes, len(name_bytes))
    if not api.SetFileInformationByHandle(
        handle,
        _WIN32_FILE_RENAME_INFO,
        ctypes.byref(rename_info),
        ctypes.sizeof(rename_info),
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def quarantine_verified_directory(
    candidate: Path,
    quarantine: Path,
    expected_identity: tuple[int, int],
    *,
    allow_reparse_point: bool = False,
) -> str:
    """Verify ``candidate`` on an open handle before renaming it to ``quarantine``.

    Returns one of ``"missing"``, ``"quarantined"``, ``"reparse_point"``, or
    ``"identity_mismatch"``.
    """

    if os.name == "nt":
        api = _windows_filesystem_api()
        handle = api.CreateFileW(
            os.fspath(filesystem_path(candidate)),
            _WIN32_DELETE | _WIN32_FILE_READ_ATTRIBUTES,
            _WIN32_FILE_SHARE_READ | _WIN32_FILE_SHARE_WRITE,
            None,
            _WIN32_OPEN_EXISTING,
            _WIN32_FILE_FLAG_BACKUP_SEMANTICS | _WIN32_FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if handle == wintypes.HANDLE(-1).value:
            err = ctypes.get_last_error()
            if err in (_WIN32_ERROR_FILE_NOT_FOUND, _WIN32_ERROR_PATH_NOT_FOUND):
                return "missing"
            raise ctypes.WinError(err)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
        except Exception:
            api.CloseHandle(handle)
            raise
        try:
            info = os.fstat(fd)
            file_attrs = int(getattr(info, "st_file_attributes", 0) or 0)
            reparse_mask = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) or 0x400)
            is_reparse = bool(file_attrs & reparse_mask) or stat.S_ISLNK(info.st_mode)
            if is_reparse:
                if not allow_reparse_point:
                    _logger.warning(
                        "Refusing to quarantine reparse point %s (attributes=0x%x)",
                        candidate,
                        file_attrs,
                    )
                    return "reparse_point"
                _win32_rename_handle(api, handle, quarantine)
                return "reparse_point"
            if not stat.S_ISDIR(info.st_mode):
                _logger.warning(
                    "Refusing to quarantine non-directory %s (mode=0o%o)",
                    candidate,
                    info.st_mode,
                )
                return "identity_mismatch"
            observed_identity = (int(info.st_dev), int(info.st_ino))
            if observed_identity != tuple(expected_identity):
                _logger.warning(
                    "Directory identity mismatch for %s (expected=%s, observed=%s)",
                    candidate,
                    tuple(expected_identity),
                    observed_identity,
                )
                return "identity_mismatch"
            _win32_rename_handle(api, handle, quarantine)
            return "quarantined"
        finally:
            os.close(fd)

    if not os.path.lexists(candidate):
        return "missing"
    os.replace(candidate, quarantine)
    try:
        linfo = os.lstat(quarantine)
        if stat.S_ISLNK(linfo.st_mode):
            if allow_reparse_point:
                return "reparse_point"
            if not os.path.lexists(candidate):
                os.replace(quarantine, candidate)
            return "reparse_point"
        if not stat.S_ISDIR(linfo.st_mode):
            if not os.path.lexists(candidate):
                os.replace(quarantine, candidate)
            return "identity_mismatch"
        observed_identity = (int(linfo.st_dev), int(linfo.st_ino))
        if observed_identity != tuple(expected_identity):
            _logger.warning(
                "Directory identity mismatch for %s (expected=%s, observed=%s)",
                candidate,
                tuple(expected_identity),
                observed_identity,
            )
            if not os.path.lexists(candidate):
                os.replace(quarantine, candidate)
            return "identity_mismatch"
        return "quarantined"
    except Exception:
        if os.path.lexists(quarantine) and not os.path.lexists(candidate):
            os.replace(quarantine, candidate)
        raise


__all__ = ["filesystem_path", "quarantine_verified_directory"]
