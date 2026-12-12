from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator, TextIO
from uuid import uuid4

# Every writer here refuses a path in a game folder unless the caller holds the permit
# only Restore Backup and the removal action have, and never replaces a game folder or
# a folder that holds one (decision 46). Targets are checked before anything is made,
# again after their folder is made, and right before each move into place; staged
# sources are checked too, since moving them takes them out of where they are.
from cdmw.core.file_permissions import inherit_parent_permissions
from cdmw.core.filesystem import filesystem_path, logical_path
from cdmw.core.protected_roots import check_removable, check_writable


def _replace(staged: Path, target: Path, *, folder: bool = False) -> None:
    check = check_removable if folder else check_writable
    check(staged)
    check(target)
    os.replace(filesystem_path(staged), filesystem_path(target))


def _settle_published(target: Path) -> None:
    """A move keeps the staging folder's permissions, and a ``tempfile.mkdtemp``
    folder is private on Windows: published output takes its new folder's instead."""
    inherit_parent_permissions(target)


def _temporary_file(target: Path) -> tuple[int, Path]:
    check_writable(target)
    filesystem_path(target.parent).mkdir(parents=True, exist_ok=True)
    check_writable(target)
    descriptor, name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=os.fspath(filesystem_path(target.parent)),
    )
    return descriptor, logical_path(name)


@contextmanager
def atomic_binary_writer(path: Path | str, *, durable: bool = True) -> Iterator[BinaryIO]:
    """Publish a complete binary file without exposing partial contents.

    ``durable=False`` skips the flush to disk. Only for files that are verified
    on read and rebuilt when missing, such as preview cache packages; build
    output and anything that is the only copy keep the default.
    """

    target = logical_path(path)
    descriptor, temporary = _temporary_file(target)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            yield handle
            handle.flush()
            if durable:
                os.fsync(handle.fileno())
        _replace(temporary, target)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        filesystem_path(temporary).unlink(missing_ok=True)


@contextmanager
def atomic_text_writer(
    path: Path | str, *, encoding: str = "utf-8", durable: bool = True,
) -> Iterator[TextIO]:
    """Publish a complete text file without exposing partial contents.

    ``durable`` as for :func:`atomic_binary_writer`.
    """

    target = logical_path(path)
    descriptor, temporary = _temporary_file(target)
    try:
        with os.fdopen(descriptor, "w", encoding=encoding, newline="") as handle:
            descriptor = -1
            yield handle
            handle.flush()
            if durable:
                os.fsync(handle.fileno())
        _replace(temporary, target)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        filesystem_path(temporary).unlink(missing_ok=True)


def atomic_write_bytes(path: Path | str, data: bytes, *, durable: bool = True) -> None:
    with atomic_binary_writer(path, durable=durable) as handle:
        handle.write(data)


def atomic_write_text(
    path: Path | str, text: str, *, encoding: str = "utf-8", durable: bool = True,
) -> None:
    with atomic_text_writer(path, encoding=encoding, durable=durable) as handle:
        handle.write(text)


def atomic_copy_file(source: Path | str, destination: Path | str) -> None:
    with filesystem_path(source).open("rb") as source_handle, atomic_binary_writer(destination) as destination_handle:
        shutil.copyfileobj(source_handle, destination_handle, length=1024 * 1024)


def atomic_publish_files(files: Mapping[Path | str, Path | str]) -> None:
    """Publish staged files as one rollback-capable operation."""

    pairs = [(logical_path(staged), logical_path(target)) for staged, target in files.items()]
    for staged, target in pairs:
        check_writable(staged)
        check_writable(target)
    if len({target for _staged, target in pairs}) != len(pairs):
        raise ValueError("atomic publication targets must be unique")
    if any(not filesystem_path(staged).is_file() for staged, _target in pairs):
        raise FileNotFoundError("atomic publication requires every staged file")
    published: list[tuple[Path, Path | None]] = []
    success = False
    try:
        for staged, target in pairs:
            io_target = filesystem_path(target)
            io_target.parent.mkdir(parents=True, exist_ok=True)
            if io_target.exists() and not io_target.is_file():
                raise IsADirectoryError(target)
            backup = target.with_name(f".{target.name}.{uuid4().hex}.bak") if io_target.exists() else None
            if backup is not None:
                _replace(target, backup)
            try:
                _replace(staged, target)
            except Exception:
                if backup is not None:
                    os.replace(filesystem_path(backup), io_target)
                raise
            published.append((target, backup))
            _settle_published(target)
        success = True
    finally:
        if not success:
            for target, backup in reversed(published):
                io_target = filesystem_path(target)
                io_backup = filesystem_path(backup) if backup is not None else None
                if io_backup is not None and io_backup.exists():
                    os.replace(io_backup, io_target)
                else:
                    io_target.unlink(missing_ok=True)
        else:
            for _target, backup in published:
                if backup is not None:
                    filesystem_path(backup).unlink(missing_ok=True)


def atomic_publish_directory(
    staged: Path | str,
    target: Path | str,
    *,
    replace_existing: bool = True,
    retain_backup: bool = False,
) -> Path | None:
    """Publish with rollback; optionally refuse replacement or retain and return old output."""
    staged_path = logical_path(staged)
    target_path = logical_path(target)
    check_removable(staged_path)
    check_removable(target_path)
    io_staged = filesystem_path(staged_path)
    io_target = filesystem_path(target_path)
    if not io_staged.is_dir():
        raise NotADirectoryError(staged_path)
    io_target.parent.mkdir(parents=True, exist_ok=True)
    if io_target.exists() and not io_target.is_dir():
        raise NotADirectoryError(target_path)
    if io_target.exists() and not replace_existing:
        raise FileExistsError(f"Destination already exists: {target_path}")
    backup = target_path.with_name(f".{target_path.name}.{uuid4().hex}.bak") if io_target.exists() else None
    if backup is not None:
        _replace(target_path, backup, folder=True)
    try:
        _replace(staged_path, target_path, folder=True)
    except Exception:
        if backup is not None:
            os.replace(filesystem_path(backup), io_target)
        raise
    _settle_published(target_path)
    if backup is not None:
        if retain_backup:
            return backup
        shutil.rmtree(filesystem_path(backup), ignore_errors=True)
    return None


def atomic_publish_paths(
    paths: Sequence[tuple[Path, Path]],
    *,
    check_cancelled: Callable[[], None] | None = None,
    replace_existing: bool = True,
    replace_only: Iterable[Path] | None = None,
    after_publish: Callable[[], None] | None = None,
) -> None:
    """Publish files and directories together, restoring prior output on failure.

    With replace_only, replacement is limited to the listed targets. All others
    must be fresh. after_publish runs while the outputs can still be rolled back.
    """
    pairs = [(logical_path(staged), logical_path(target)) for staged, target in paths]
    allowed = None if replace_only is None else {logical_path(path).absolute() for path in replace_only}

    def may_replace(target: Path) -> bool:
        return replace_existing and (allowed is None or target.absolute() in allowed)

    for staged, target in pairs:
        check_removable(staged)
        check_removable(target)
    if len({os.path.normcase(str(target.absolute())) for _, target in pairs}) != len(pairs):
        raise ValueError("atomic publication targets must be unique")
    for staged, target in pairs:
        io_staged = filesystem_path(staged)
        io_target = filesystem_path(target)
        if not io_staged.exists():
            raise FileNotFoundError(staged)
        if not may_replace(target) and (io_target.exists() or io_target.is_symlink()):
            raise FileExistsError(f"Destination already exists: {target}")
        if io_target.exists() and not io_target.is_symlink() and io_staged.is_dir() != io_target.is_dir():
            raise ValueError(f"atomic publication cannot change the target type: {target}")

    def remove(path: Path) -> None:
        io_path = filesystem_path(path)
        if io_path.is_dir() and not io_path.is_symlink():
            shutil.rmtree(io_path)
        else:
            io_path.unlink(missing_ok=True)

    published: list[tuple[Path, Path | None]] = []
    try:
        for staged, target in pairs:
            if check_cancelled is not None:
                check_cancelled()
            io_staged = filesystem_path(staged)
            io_target = filesystem_path(target)
            io_target.parent.mkdir(parents=True, exist_ok=True)
            replace = may_replace(target)
            if not replace and (io_target.exists() or io_target.is_symlink()):
                raise FileExistsError(f"Destination already exists: {target}")
            backup = target.with_name(f".{target.name}.{uuid4().hex}.bak") if replace and (io_target.exists() or io_target.is_symlink()) else None
            check_removable(staged)
            check_removable(target)
            if backup is not None:
                io_target.replace(filesystem_path(backup))
            try:
                if replace:
                    io_staged.replace(io_target)
                elif os.name != "nt" and io_staged.is_file():
                    # POSIX rename can overwrite an intervening file.
                    os.link(io_staged, io_target)
                    try:
                        io_staged.unlink()
                    except BaseException:
                        io_target.unlink()
                        raise
                else:
                    io_staged.rename(io_target)
            except BaseException:
                if backup is not None:
                    filesystem_path(backup).replace(io_target)
                raise
            published.append((target, backup))
            _settle_published(target)
        if after_publish is not None:
            after_publish()
        if check_cancelled is not None:
            check_cancelled()
    except BaseException:
        for target, backup in reversed(published):
            remove(target)
            if backup is not None:
                filesystem_path(backup).replace(filesystem_path(target))
        raise
    else:
        for _, backup in published:
            if backup is not None:
                try:
                    remove(backup)
                except OSError:
                    # Publication already succeeded; retain an undeletable backup.
                    pass


__all__ = [
    "atomic_binary_writer",
    "atomic_copy_file",
    "atomic_publish_directory",
    "atomic_publish_files",
    "atomic_publish_paths",
    "atomic_text_writer",
    "atomic_write_bytes",
    "atomic_write_text",
]
