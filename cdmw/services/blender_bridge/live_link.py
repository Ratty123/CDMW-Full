"""The optional chain into Live Link (`#3`): offered only when Live Link is really there.

Live Link's shell controller registers a provider in `cdmw.services.live_link`;
`preview_service()` returns it, or None when Live Link is not running in this
window. Without it, or while Crimson Live Edit is not connected,
`live_link_available()` is False and the bridge offers nothing; there is no
stand-in. The bridge calls only `available()` and `preview(tab)`, where `tab` is
the Mesh Editor tab whose working mesh was just updated.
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


def preview_in_live_edit(tab) -> str:
    """Ask Live Link to preview the applied edit in ``tab``; "" when sent, else why not."""

    service = _service()
    if service is None or not live_link_available():
        return "Live Link is not connected."
    try:
        service.preview(tab)
    except Exception as exc:  # noqa: BLE001 - the edit is applied either way
        return f"Live Link could not preview it: {exc}"
    return ""


__all__ = ["live_link_available", "preview_in_live_edit"]
