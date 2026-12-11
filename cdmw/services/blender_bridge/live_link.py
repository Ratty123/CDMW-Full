"""Expose Live Link availability without importing archived modules."""

from __future__ import annotations


def live_link_available() -> bool:
    return False


def preview_in_live_edit(_tab) -> str:
    return "Live Link preview is unavailable in this build."


__all__ = ["live_link_available", "preview_in_live_edit"]
