"""Owned-file validation and atomic publication for immutable Rust previews."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import wraps
from pathlib import Path, PurePosixPath
from uuid import uuid4

from cdmw.core.file_permissions import inherit_parent_permissions
from cdmw.core.filesystem import filesystem_path, logical_path, resolve_logical_path
from cdmw.domain.cancellation import RunCancelled

# One SHA-256 per file per process. Preview files are immutable once
# published: a file verified here is trusted again while it keeps its volume,
# file id, size and modification time. Hard links share one file id, so a
# promoted package that links its direct package's files reuses those checks.
# A verification is remembered only when it happened at least
# _VERIFIED_MIN_AGE_NS after the file's last write; a same-size rewrite inside
# one timestamp tick keeps its time, and a later rewrite never can.
_VERIFIED_FILE_LIMIT = 65_536
_VERIFIED_MIN_AGE_NS = 100_000_000
# Volumes whose times are whole 10 ms steps (FAT, exFAT) need a wider margin.
_VERIFIED_COARSE_STEP_NS = 10_000_000
_VERIFIED_COARSE_MIN_AGE_NS = 3_000_000_000
_verified_files_lock = threading.Lock()

# Preview cache packages (geometry, material DDS, manifests) are verified on
# read and rebuilt when missing or damaged, so they are not flushed to disk
# file by file (decision 6). Build output, drafts, saved work and settings,
# which may be the only copy, keep their flush. Read at call time.
PREVIEW_CACHE_FSYNC = False
EFFECT_OVERLAY_MAX_BYTES = 256 * 1024 * 1024
_verified_files: "OrderedDict[tuple[int, int, int, int], str]" = OrderedDict()


def _verified_file_key(stat_result: os.stat_result) -> tuple[int, int, int, int] | None:
    inode = int(getattr(stat_result, "st_ino", 0) or 0)
    if inode == 0:
        # No stable file id on this filesystem: nothing is remembered.
        return None
    return (int(stat_result.st_dev), inode, int(stat_result.st_size), int(stat_result.st_mtime_ns))


def verified_preview_file_digest(stat_result: os.stat_result) -> str | None:
    """The SHA-256 this process verified for the file, if it is unchanged."""

    key = _verified_file_key(stat_result)
    if key is None:
        return None
    with _verified_files_lock:
        digest = _verified_files.get(key)
        if digest is not None:
            _verified_files.move_to_end(key)
        return digest


def remember_verified_preview_file(
    stat_result: os.stat_result,
    digest: str,
    verified_at_ns: int,
    *,
    path: Path | str | None = None,
) -> None:
    """Remember a digest computed from the file as ``stat_result`` described it.

    ``verified_at_ns`` is when its bytes started to be read. With ``path`` the
    file is checked again, so a change while it was read is never remembered.
    """

    key = _verified_file_key(stat_result)
    if key is None or len(str(digest or "")) != 64:
        return
    try:
        if path is not None:
            if _verified_file_key(os.stat(filesystem_path(path))) != key:
                return
    except OSError:
        return
    mtime = key[3]
    margin = _VERIFIED_COARSE_MIN_AGE_NS if mtime % _VERIFIED_COARSE_STEP_NS == 0 else _VERIFIED_MIN_AGE_NS
    if verified_at_ns - mtime < margin:
        return
    with _verified_files_lock:
        _verified_files[key] = str(digest).upper()
        _verified_files.move_to_end(key)
        while len(_verified_files) > _VERIFIED_FILE_LIMIT:
            _verified_files.popitem(last=False)


def forget_verified_preview_files() -> None:
    """Start from an empty memo (tests)."""

    with _verified_files_lock:
        _verified_files.clear()


def atomic_preview_publication(builder):
    """Build in an owned sibling directory; expose a package only on success."""

    @wraps(builder)
    def publish(*args, **kwargs):
        output = kwargs.get("output_package_dir")
        root = logical_path(kwargs.get("output_root") or Path(tempfile.gettempdir()) / "cdmw_rust_preview")
        destination = logical_path(output) if output is not None else root / f"package_{uuid4().hex}"
        destination = logical_path(os.path.abspath(os.fspath(destination)))
        io_destination = filesystem_path(destination)
        io_destination.parent.mkdir(parents=True, exist_ok=True)
        if io_destination.exists():
            raise FileExistsError(destination)
        staging = logical_path(
            tempfile.mkdtemp(prefix=".rust-preview-", dir=os.fspath(filesystem_path(destination.parent)))
        )
        package_dir = staging / "package"
        try:
            result = builder(*args, **{**kwargs, "output_package_dir": package_dir})
            cancelled = kwargs.get("cancelled")
            if cancelled is not None and cancelled():
                raise RunCancelled("preview package preparation cancelled.")
            # Windows rename refuses an existing destination. Never overwrite a
            # resident/cached package, including a concurrent publisher's output.
            published = replace(
                result,
                package_dir=destination,
                manifest_path=destination / result.manifest_path.relative_to(package_dir),
                status_path=destination / result.status_path.relative_to(package_dir),
                output_dir=destination / result.output_dir.relative_to(package_dir),
                edit_operations_path=destination / result.edit_operations_path.relative_to(package_dir),
            )
            os.rename(filesystem_path(package_dir), io_destination)
            inherit_parent_permissions(destination)
            return published
        finally:
            # Only this freshly allocated sibling is owned by this invocation.
            shutil.rmtree(filesystem_path(staging))

    return publish


_NAME_SURROGATE = 0x20000000  # a reparse tag that names another file: symbolic links, junctions


def _is_link(identity: os.stat_result) -> bool:
    """A symbolic link, junction or other name surrogate. A reparse point that is not one
    (a cloud placeholder, a deduplicated file) is the file itself, as resolve() treated it."""

    return stat.S_ISLNK(identity.st_mode) or bool(int(getattr(identity, "st_reparse_tag", 0) or 0) & _NAME_SURROGATE)


def _contained_file(root: Path, relative: PurePosixPath, real_dirs: set[Path]) -> tuple[Path, os.stat_result]:
    """The regular file at ``relative`` inside the resolved ``root``, and its identity.

    Containment is checked without resolving every path (a realpath per file held
    the UI thread for seconds on a set's preview packages): no directory between
    the root and the file, and not the file itself, may be a link or junction, so
    the lexical path is the real one. Each directory is checked once per call.
    """

    candidate = root.joinpath(*relative.parts)
    directory = candidate.parent
    pending = []
    while directory != root and directory not in real_dirs:
        if directory.parent == directory:
            raise ValueError("preview resource path is not contained")
        pending.append(directory)
        directory = directory.parent
    for directory in pending:
        identity = os.lstat(filesystem_path(directory))
        if _is_link(identity) or not stat.S_ISDIR(identity.st_mode):
            raise ValueError("preview resource path is not contained")
        real_dirs.add(directory)
    identity = os.lstat(filesystem_path(candidate))
    if _is_link(identity) or not stat.S_ISREG(identity.st_mode):
        raise ValueError("preview resource path is not contained")
    return candidate, identity


def validate_preview_files(
    package_dir: Path,
    payload: dict,
    *,
    hash_unverified: bool = True,
    checked_dirs: set[Path] | None = None,
    effect_overlay_max_bytes: int = EFFECT_OVERLAY_MAX_BYTES,
) -> None:
    """Reject incomplete, changed, escaping or writable cached preview inputs.

    With ``hash_unverified=False`` (the checks that run on the UI thread) no
    file content is read: a file this process has not verified is accepted on
    structure, size and containment, since the worker that produced or found
    the package and the helper that loads it both verify every digest.
    ``checked_dirs``, when given, receives the resolved root and every folder
    that holds a referenced file, once the whole check has passed.
    """

    root = resolve_logical_path(package_dir, strict=True)
    if not str(payload.get("session_id", "")).strip() or int(payload.get("process_generation", 0)) <= 0:
        raise ValueError("preview session identity is missing")
    policy = payload.get("output_policy")
    if not isinstance(policy, dict) or policy.get("policy") != "read_only_preview" or policy.get("archive_writes") is not False:
        raise ValueError("preview output policy must be read-only")
    reference_fields = {"path", "data_type", "count", "byte_length", "sha256", "content_type"}
    for name in ("document", "channels"):
        value = payload.get(name)
        if not isinstance(value, dict) or not reference_fields <= value.keys():
            raise ValueError(f"preview {name} reference is missing")

    overlay_ref = payload.get("effects_overlay_file")
    if overlay_ref is not None:
        if not isinstance(overlay_ref, dict) or not reference_fields <= overlay_ref.keys():
            raise ValueError("preview effects_overlay_file reference is invalid")
        count = overlay_ref.get("count")
        byte_length = overlay_ref.get("byte_length")
        if (
            overlay_ref.get("path") != "effects_overlay.json"
            or overlay_ref.get("data_type") != "effects_overlay_json"
            or overlay_ref.get("content_type") != "application/json"
            or isinstance(count, bool)
            or count != 1
            or isinstance(byte_length, bool)
            or not isinstance(byte_length, int)
            or byte_length <= 0
        ):
            raise ValueError("preview effects_overlay_file reference is invalid")
        if byte_length > effect_overlay_max_bytes:
            raise ValueError("preview effects overlay exceeds its size limit")
        state = payload.get("state")
        scene = state.get("preview_scene") if isinstance(state, dict) else None
        if not isinstance(scene, dict):
            raise ValueError("preview effects_overlay_file requires preview_scene state")
        if "effects_overlay" in scene:
            raise ValueError("preview effects_overlay_file conflicts with inline effects_overlay")

    for group in ("textures", "effect_textures"):
        for texture in payload.get(group, ()):
            value = texture.get("file") if isinstance(texture, dict) else None
            if not isinstance(value, dict) or not reference_fields <= value.keys():
                raise ValueError(f"preview {group} file reference is missing")

    verified = {}
    real_dirs: set[Path] = set()
    pending_hashes: list[tuple[Path, str]] = []

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            if "path" in value and {"byte_length", "data_type", "content_type"}.intersection(value):
                if not reference_fields <= value.keys():
                    raise ValueError("preview resource reference is incomplete")
                if not isinstance(value["count"], int) or isinstance(value["count"], bool) or value["count"] < 0:
                    raise ValueError("preview resource count is invalid")
                name = str(value["path"])
                relative = PurePosixPath(name.replace("\\", "/"))
                if not name or relative.is_absolute() or any(part in {"..", "."} or ":" in part for part in relative.parts):
                    raise ValueError("preview resource path is not contained")
                candidate, stat_result = _contained_file(root, relative, real_dirs)
                size = int(value["byte_length"])
                digest = str(value["sha256"]).upper()
                identity = (size, digest)
                if size < 0 or size > 512 * 1024 * 1024 or stat_result.st_size != size:
                    raise ValueError("preview resource size does not match")
                if candidate in verified:
                    if verified[candidate] != identity:
                        raise ValueError("preview resource has conflicting identities")
                    return
                if len(digest) != 64:
                    raise ValueError("preview resource SHA-256 does not match")
                known = verified_preview_file_digest(stat_result)
                if known is not None:
                    if known != digest:
                        raise ValueError("preview resource SHA-256 does not match")
                elif hash_unverified:
                    pending_hashes.append((candidate, digest))
                verified[candidate] = identity
                if (
                    value.get("content_type") == "application/json"
                    and value.get("data_type") != "effects_overlay_json"
                    and hash_unverified
                ):
                    # Geometry/channels JSON may contain additional references.
                    # The UI-thread check reads no content; the worker that
                    # verified this package already followed them.
                    # effects_overlay.json is a pure payload with no nested
                    # file references, so SHA-256 verification alone suffices.
                    with filesystem_path(candidate).open(encoding="utf-8") as stream:
                        nested = json.load(stream)
                    if not isinstance(nested, dict):
                        raise ValueError("preview JSON resource is not an object")
                    visit(nested)
            else:
                for item in value.values():
                    visit(item)

    visit(payload)
    if pending_hashes:
        def _verify_one(item: tuple[Path, str]) -> None:
            candidate, digest = item
            verified_at_ns = time.time_ns()
            with filesystem_path(candidate).open("rb") as stream:
                before = os.fstat(stream.fileno())
                actual = hashlib.file_digest(stream, "sha256").hexdigest().upper()
            if actual != digest:
                raise ValueError("preview resource SHA-256 does not match")
            remember_verified_preview_file(before, actual, verified_at_ns, path=candidate)

        if len(pending_hashes) == 1:
            _verify_one(pending_hashes[0])
        else:
            with ThreadPoolExecutor(max_workers=min(4, len(pending_hashes)), thread_name_prefix="cdmw-verify") as pool:
                futures = [pool.submit(_verify_one, item) for item in pending_hashes]
                for future in futures:
                    future.result()
    if checked_dirs is not None:
        checked_dirs.add(root)
        checked_dirs.update(real_dirs)
