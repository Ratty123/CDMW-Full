"""Session-only archive result files pinned by every consumer of the prepared entries."""

from __future__ import annotations

import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from cdmw.core.owned_temp import (
    RETIRED_PREFIX,
    cleanup_owned_temp_directory,
    create_owned_temp_directory,
)

MAX_LIVE_BYTES = 4 * 1024**3
MAX_LIVE_RESULTS = 64
_PREFIX = "mesh-result-"
_lock = threading.Lock()
_live = weakref.WeakSet()
_cleanup = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mesh-result-cleanup")


def _release(root):
    # A tab close or a QListWidget removal must not walk thousands of files.
    try:
        _cleanup.submit(cleanup_owned_temp_directory, root)
    except RuntimeError:
        pass  # Interpreter shutdown. The next session reclaims the unlocked root.


class ResultLease:
    """One shared pin across the browser, open tabs, draft snapshots and workers."""

    def __init__(self, root: Path):
        self.root = root
        self.size = 0

    def __deepcopy__(self, memo):
        return self

    def reserve(self, size: int):
        with _lock:
            peers = [pin for pin in _live if pin.root.parent == self.root.parent]
            if len(peers) >= MAX_LIVE_RESULTS or sum(pin.size for pin in peers) + size > MAX_LIVE_BYTES:
                raise ValueError("Edited results have reached their storage limit. Remove older results "
                                 "in Browse Archives and close any tabs still using them.")
            self.size = size
            _live.add(self)


@contextmanager
def result_workspace(parent: Path):
    """Use the app's locked marker and directory identity checks, including after a crash."""
    parent = parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    for child in parent.iterdir():
        if child.name.startswith((_PREFIX, RETIRED_PREFIX)):
            cleanup_owned_temp_directory(child, abandoned_only=True)
    root = create_owned_temp_directory(prefix=_PREFIX, parent=parent)
    pin = ResultLease(root)
    try:
        yield pin
    except BaseException:
        with _lock:
            _live.discard(pin)
        cleanup_owned_temp_directory(root)
        raise
    else:
        cleanup = weakref.finalize(pin, _release, root)
        cleanup.atexit = False
