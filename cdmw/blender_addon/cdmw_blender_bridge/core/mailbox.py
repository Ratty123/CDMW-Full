"""Zero-port file mailbox for one Blender Bridge link.

Each link folder holds two queues, `to_blender/` and `to_cdmw/`. A writer
stages `<seq>.json.tmp` and publishes it with `os.replace`; a reader never
opens a `.tmp`. Sequence numbers are gapless per direction, and both sides
keep their position in small cursor files so either can restart and resume.

Pure Python 3.11: no `bpy`, no `cdmw`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from .protocol import (
    DIRECTIONS,
    MAX_MESSAGE_BYTES,
    ProtocolError,
    decode_message,
    encode_message,
    make_message,
)

_MESSAGE_NAME = re.compile(r"^(\d{8})-([a-z_]{1,32})\.json$")
#: Consumed messages kept on disk for diagnostics before the reader prunes them.
KEEP_CONSUMED = 32


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` through a same-folder `.tmp` and `os.replace`."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
    with open(temporary, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    for attempt in range(20):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            # Windows refuses a replace while another process has the file open.
            if attempt == 19:
                try:
                    temporary.unlink()
                except OSError:
                    pass
                raise
            time.sleep(0.025)


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    atomic_write_bytes(path, json.dumps(payload, indent=1, sort_keys=True, allow_nan=False).encode("utf-8"))


def read_json(path: Path, *, limit: int = MAX_MESSAGE_BYTES) -> Any:
    path = Path(path)
    if path.stat().st_size > limit:
        raise ProtocolError("MESSAGE_TOO_LARGE", f"{path.name} exceeds {limit} bytes.")
    return json.loads(path.read_bytes().decode("utf-8"))


class Mailbox:
    """One side of a link: sends into `outbox`, receives from `inbox`."""

    def __init__(self, link_root: Path | str, link_id: str, *, outbox: str, inbox: str) -> None:
        if {outbox, inbox} != set(DIRECTIONS):
            raise ValueError("A mailbox sends one direction and receives the other.")
        self.root = Path(link_root)
        self.link_id = link_id
        self.outbox = outbox
        self.inbox = inbox
        (self.root / outbox).mkdir(parents=True, exist_ok=True)
        (self.root / inbox).mkdir(parents=True, exist_ok=True)
        self._last_cursors: dict[str, int] = {}
        #: CDMW sends from several threads; each message needs its own number.
        self._send_lock = threading.Lock()

    # -- cursors ---------------------------------------------------------
    def _cursor_path(self, kind: str) -> Path:
        return self.root / f".{kind}_{self.outbox if kind == 'sent' else self.inbox}.json"

    def _read_cursor(self, kind: str) -> int:
        path = self._cursor_path(kind)
        for attempt in range(10):
            try:
                value = read_json(path).get("seq", 0)
            except FileNotFoundError:
                self._last_cursors[kind] = 0
                return 0
            except PermissionError:
                if attempt < 9:
                    time.sleep(0.015)
                    continue
                return self._last_cursors.get(kind, 0)
            except (OSError, ValueError, AttributeError):
                return self._last_cursors.get(kind, 0)
            resolved = int(value) if type(value) is int and value >= 0 else 0
            self._last_cursors[kind] = resolved
            return resolved
        return self._last_cursors.get(kind, 0)

    def _write_cursor(self, kind: str, seq: int) -> None:
        atomic_write_json(self._cursor_path(kind), {"link_id": self.link_id, "seq": int(seq)})
        self._last_cursors[kind] = int(seq)

    @property
    def last_sent(self) -> int:
        # The cursor survives pruning; the folder covers a crash between publish and cursor write.
        on_disk = max((seq for seq, _name, _path in self._listing(self.outbox)), default=0)
        return max(self._read_cursor("sent"), on_disk)

    @property
    def last_received(self) -> int:
        return self._read_cursor("received")

    # -- sending ---------------------------------------------------------
    def send(self, message_type: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._send_lock:
            seq = self.last_sent + 1
            message = make_message(self.outbox, self.link_id, seq, message_type, body)
            data = encode_message(message)
            atomic_write_bytes(self.root / self.outbox / f"{seq:08d}-{message_type}.json", data)
            self._write_cursor("sent", seq)
            return message

    def was_sent(self, message_type: str, *, after: int) -> bool:
        """Whether a message of this type has gone out since message `after`."""

        return any(seq > after and name == message_type for seq, name, _path in self._listing(self.outbox))

    # -- receiving -------------------------------------------------------
    def _listing(self, folder: str) -> list[tuple[int, str, Path]]:
        rows = []
        try:
            entries = list(os.scandir(self.root / folder))
        except FileNotFoundError:
            return rows
        for entry in entries:
            match = _MESSAGE_NAME.match(entry.name)
            if match is None:
                continue  # `.tmp` files and strangers are never read.
            rows.append((int(match.group(1)), match.group(2), Path(entry.path)))
        rows.sort()
        return rows

    def pending(self) -> list[tuple[int, str, Path]]:
        last = self.last_received
        return [row for row in self._listing(self.inbox) if row[0] > last]

    def receive(self, handler: Callable[[dict[str, Any]], None] | None = None, *, limit: int = 64) -> list[dict[str, Any]]:
        """Read every published message after the cursor, in order.

        A gap, a duplicate, an oversize file or a malformed message raises
        `ProtocolError`; the caller faults the link. The cursor advances only
        after `handler` returns, so a crash mid-handler re-delivers the message.
        """

        delivered = []
        expected = self.last_received + 1
        for seq, message_type, path in self.pending()[:limit]:
            if seq != expected:
                raise ProtocolError("SEQUENCE", f"Message {expected} is missing from {self.inbox}; found {seq}.")
            size = None
            raw = None
            for attempt in range(10):
                try:
                    size = path.stat().st_size
                    if size > MAX_MESSAGE_BYTES:
                        raise ProtocolError("MESSAGE_TOO_LARGE", f"{path.name} exceeds {MAX_MESSAGE_BYTES} bytes.")
                    raw = path.read_bytes()
                    break
                except PermissionError:
                    if attempt == 9:
                        raise
                    time.sleep(0.015)
            assert raw is not None
            message = decode_message(raw, direction=self.inbox, link_id=self.link_id, expected_seq=seq)
            if message["type"] != message_type:
                raise ProtocolError("MESSAGE_TYPE", f"{path.name} holds a {message['type']} message.")
            if handler is not None:
                handler(message)
            self._write_cursor("received", seq)
            delivered.append(message)
            expected += 1
        if delivered:
            self._prune(self.inbox, self.last_received)
        return delivered

    def resume_at(self, message_type: str, *, after: int) -> bool:
        """Continue reading at the newest message of this type that came after message `after`.

        This is the way past a message that cannot be read: whatever was sent before the
        chosen message is given up. Returns False, and moves nothing, when there is none.
        """

        found = [seq for seq, name, _path in self._listing(self.inbox) if name == message_type and seq > after]
        if not found:
            return False
        self._write_cursor("received", max(found) - 1)
        return True

    def skip_all(self) -> None:
        """Give up on every message sent so far and read only what comes next."""

        newest = max((seq for seq, _name, _path in self._listing(self.inbox)), default=0)
        self._write_cursor("received", max(newest, self.last_received))

    def _prune(self, folder: str, through: int) -> None:
        for seq, _name, path in self._listing(folder):
            if seq <= through - KEEP_CONSUMED:
                try:
                    path.unlink()
                except OSError:
                    pass


# -- heartbeats ------------------------------------------------------------

def heartbeat_path(link_root: Path | str, side: str) -> Path:
    if side not in {"cdmw", "blender"}:
        raise ValueError(side)
    return Path(link_root) / f"heartbeat_{side}.json"


def write_heartbeat(link_root: Path | str, side: str, *, pid: int, extra: Mapping[str, Any] | None = None,
                    now: float | None = None) -> None:
    payload = {"pid": int(pid), "time": float(time.time() if now is None else now)}
    payload.update(dict(extra or {}))
    atomic_write_json(heartbeat_path(link_root, side), payload)


def read_heartbeat(link_root: Path | str, side: str) -> dict[str, Any] | None:
    try:
        payload = read_json(heartbeat_path(link_root, side))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or type(payload.get("pid")) is not int:
        return None
    return payload


def heartbeat_age(link_root: Path | str, side: str, *, now: float | None = None) -> float | None:
    payload = read_heartbeat(link_root, side)
    if payload is None:
        return None
    try:
        return max(0.0, float(time.time() if now is None else now) - float(payload.get("time", 0.0)))
    except (TypeError, ValueError):
        return None


__all__ = [
    "KEEP_CONSUMED", "Mailbox", "atomic_write_bytes", "atomic_write_json", "heartbeat_age", "heartbeat_path",
    "read_heartbeat", "read_json", "write_heartbeat",
]
