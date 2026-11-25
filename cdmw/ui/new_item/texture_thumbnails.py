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
from pathlib import Path
from typing import Callable, Iterable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from cdmw.domain.cancellation import RunCancelled, raise_if_cancelled

MAX_THUMBNAILS = 16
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


class _Relay(QObject):
    ready = Signal(str, bytes)


class _Job(QRunnable):
    def __init__(self, paths, read: Callable[[str], bytes], relay: _Relay, stop_event: threading.Event) -> None:
        super().__init__()
        self._paths, self._read, self._relay, self._stop = paths, read, relay, stop_event

    def run(self) -> None:
        for path in self._paths:
            try:
                raise_if_cancelled(self._stop)
                png = thumbnail_png(self._read(path), stop_event=self._stop)
            except RunCancelled:
                return
            except Exception:  # noqa: BLE001 - a thumbnail must never break the page
                png = b""
            if self._stop.is_set():
                return
            try:
                self._relay.ready.emit(path, png)
            except RuntimeError:  # the owner was deleted while this job ran
                return


class TextureThumbnailLoader(QObject):
    """Requests thumbnails for archive texture paths; ``thumbnail_ready(path, png)``."""

    thumbnail_ready = Signal(str, bytes)

    def __init__(self, read: Callable[[str], bytes], parent=None) -> None:
        super().__init__(parent)
        self._read = read
        self._cache: dict[str, bytes] = {}
        self._stop = threading.Event()
        self._relay = _Relay(self)
        self._relay.ready.connect(self._keep_thumbnail)

    def request(self, paths: Iterable[str]) -> None:
        self.cancel()
        wanted = []
        for path in dict.fromkeys(str(path) for path in paths if path):
            if path in self._cache:
                self.thumbnail_ready.emit(path, self._cache[path])
            elif len(wanted) < MAX_THUMBNAILS:
                wanted.append(path)
        if wanted:
            self._stop = threading.Event()
            QThreadPool.globalInstance().start(_Job(tuple(wanted), self._read, self._relay, self._stop))

    def cancel(self) -> None:
        self._stop.set()

    def _keep_thumbnail(self, path: str, png: bytes) -> None:
        self._cache[path] = bytes(png)
        self.thumbnail_ready.emit(path, bytes(png))


__all__ = ["MAX_THUMBNAILS", "TextureThumbnailLoader", "thumbnail_png"]
