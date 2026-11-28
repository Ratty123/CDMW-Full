"""Small thumbnails of a model's texture maps, decoded off the UI thread.

Each texture is read from the snapshot and decoded by the DirectXTex helper (a
subprocess) on a pool thread, downscaled to PNG bytes and handed back through a
queued signal. Capped (``MAX_THUMBNAILS`` per request), cached by archive path and
cancelled when a newer request replaces the old one or the owner stops it. A failed
decode reports ``b""`` and the row keeps its placeholder.
"""

from __future__ import annotations

import io
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Iterable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from cdmw.domain.cancellation import RunCancelled, raise_if_cancelled

MAX_THUMBNAILS = 16
MAX_CACHE_ENTRIES = 256
THUMBNAIL_SIDE = 48


def thumbnail_png(data: bytes, *, stop_event=None) -> bytes:
    """``data`` (a DDS) as a small PNG, or b"" when it cannot be decoded here."""

    from PIL import Image

    from cdmw.core.texture_native_rgba import decode_dds_rgba8_with_directxtex

    with tempfile.TemporaryDirectory(prefix="cdmw_thumb_") as directory:
        path = Path(directory) / "texture.dds"
        path.write_bytes(bytes(data))
        pixels = decode_dds_rgba8_with_directxtex(path, stop_event=stop_event)
    if pixels is None:
        return b""
    image = Image.fromarray(pixels, "RGBA")
    image.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _cache_key(path: str, data: bytes | None = None) -> tuple:
    try:
        candidate = Path(path)
        if candidate.is_file():
            st = candidate.stat()
            return ("file", str(candidate), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        pass
    if data is not None:
        return ("bytes", str(path), len(data))
    return ("path", str(path))


class _Relay(QObject):
    ready = Signal(int, str, object, bytes)


class _Job(QRunnable):
    def __init__(self, generation: int, paths, read: Callable[[str], bytes], relay: _Relay, stop_event: threading.Event) -> None:
        super().__init__()
        self._generation, self._paths, self._read, self._relay, self._stop = generation, paths, read, relay, stop_event

    def run(self) -> None:
        for path in self._paths:
            key = ("path", str(path))
            try:
                raise_if_cancelled(self._stop)
                data = self._read(path)
                key = _cache_key(path, data)
                png = thumbnail_png(data, stop_event=self._stop)
            except RunCancelled:
                return
            except Exception:  # noqa: BLE001 - a thumbnail must never break the page
                png = b""
            if self._stop.is_set():
                return
            try:
                self._relay.ready.emit(self._generation, path, key, png)
            except RuntimeError:  # the owner was deleted while this job ran
                return


class TextureThumbnailLoader(QObject):
    """Requests thumbnails for archive texture paths; ``thumbnail_ready(path, png)``."""

    thumbnail_ready = Signal(str, bytes)

    def __init__(self, read: Callable[[str], bytes], parent=None) -> None:
        super().__init__(parent)
        self._read = read
        self._cache: OrderedDict[tuple, bytes] = OrderedDict()
        self._path_keys: dict[str, tuple] = {}
        self._generation = 0
        self._stop = threading.Event()
        self._relay = _Relay(self)
        self._relay.ready.connect(self._keep_thumbnail)

    def request(self, paths: Iterable[str]) -> None:
        self.cancel()
        self._generation += 1
        generation = self._generation
        wanted = []
        for path in dict.fromkeys(str(path) for path in paths if path):
            existing_key = self._path_keys.get(path)
            if existing_key is not None and existing_key in self._cache:
                candidate = Path(path)
                stale = False
                if existing_key[0] == "file":
                    try:
                        st = candidate.stat()
                        stale = existing_key != ("file", str(candidate), int(st.st_mtime_ns), int(st.st_size))
                    except OSError:
                        stale = True
                if not stale:
                    self._cache.move_to_end(existing_key)
                    self.thumbnail_ready.emit(path, self._cache[existing_key])
                    continue
            if len(wanted) < MAX_THUMBNAILS:
                wanted.append(path)
        if wanted:
            self._stop = threading.Event()
            QThreadPool.globalInstance().start(_Job(generation, tuple(wanted), self._read, self._relay, self._stop))

    def cancel(self) -> None:
        self._generation += 1
        self._stop.set()

    def clear(self) -> None:
        self.cancel()
        self._cache.clear()
        self._path_keys.clear()

    def _keep_thumbnail(self, generation: int, path: str, key: object, png: bytes) -> None:
        if generation != self._generation:
            return
        payload = bytes(png)
        if payload and isinstance(key, tuple):
            self._cache[key] = payload
            self._cache.move_to_end(key)
            self._path_keys[path] = key
            while len(self._cache) > MAX_CACHE_ENTRIES:
                evicted_key, _ = self._cache.popitem(last=False)
                for p, k in tuple(self._path_keys.items()):
                    if k == evicted_key:
                        self._path_keys.pop(p, None)
        self.thumbnail_ready.emit(path, payload)


__all__ = ["MAX_THUMBNAILS", "TextureThumbnailLoader", "thumbnail_png"]
