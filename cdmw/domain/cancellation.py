"""Dependency-free cooperative cancellation policy."""

from __future__ import annotations

import threading


class RunCancelled(RuntimeError):
    """Raised when an owned operation observes cooperative cancellation."""


def raise_if_cancelled(
    stop_event: threading.Event | None,
    message: str = "Processing stopped by user.",
) -> None:
    if stop_event and stop_event.is_set():
        raise RunCancelled(message)


def without_pause(stop_event):
    """``stop_event`` for work that others wait for, such as work under a lock.

    A check of a background preload can hold its worker until foreground work is done. When
    that foreground work waits for the preload's lock, neither goes on. The returned token
    still cancels, but never waits for a pause to end.
    """

    unpaused = getattr(stop_event, "without_pause", None)
    return unpaused() if callable(unpaused) else stop_event


__all__ = ["RunCancelled", "raise_if_cancelled", "without_pause"]
