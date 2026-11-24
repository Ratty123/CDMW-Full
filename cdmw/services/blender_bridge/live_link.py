"""The optional chain into Live Link (`#3`): offered only when Live Link is really there.

Live Link is a separate plan (`docs/plans/active/cdmw-live-edit-live-link.md`).
Until its service exists, `live_link_available()` is False and the bridge
offers nothing; there is no stand-in. When it lands, it provides
`cdmw.services.live_link.preview_service()` with `available()` and
`preview(session)`; the bridge calls only those.
"""

from __future__ import annotations

import importlib


def _service():
    try:
        module = importlib.import_module("cdmw.services.live_link")
    except ImportError:
        return None
    factory = getattr(module, "preview_service", None)
    return factory() if callable(factory) else None


def live_link_available() -> bool:
    service = _service()
    try:
        return bool(service is not None and service.available())
    except Exception:  # noqa: BLE001 - a broken optional chain is simply not offered
        return False


def preview_in_live_edit(authoring) -> str:
    """Ask Live Link to preview the applied edit; "" when sent, else why not."""

    service = _service()
    if service is None or not live_link_available():
        return "Live Link is not connected."
    try:
        service.preview(authoring)
    except Exception as exc:  # noqa: BLE001 - the edit is applied either way
        return f"Live Link could not preview it: {exc}"
    return ""


__all__ = ["live_link_available", "preview_in_live_edit"]
