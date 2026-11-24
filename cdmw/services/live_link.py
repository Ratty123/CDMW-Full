"""The registry other features use to reach Live Link's preview, without importing its UI.

The shell's :class:`~cdmw.ui.live_link.controller.LiveLinkController` registers one provider
on the UI thread when it is built and removes it at shutdown. A caller asks
:func:`preview_service` for it; ``None`` means Live Link is not running in this window.

The provider has two members:

- ``available()``: True while Crimson Live Edit is connected and accepts imports. It only
  reads the last published snapshot, so any thread may call it.
- ``preview(tab)``: send the Mesh Editor tab's working mesh through the same lane and
  staging "Preview in Live Edit" uses. Call it on the UI thread; it raises with the reason
  when nothing was sent.

Blender Bridge's optional "Also Preview in Live Edit" chain
(:mod:`cdmw.services.blender_bridge.live_link`) is the consumer.
"""

from __future__ import annotations

from typing import Any

_provider: Any = None


def register_preview_service(provider: Any) -> None:
    global _provider
    _provider = provider


def unregister_preview_service(provider: Any) -> None:
    global _provider
    if _provider is provider:
        _provider = None


def preview_service() -> Any:
    return _provider


__all__ = ["preview_service", "register_preview_service", "unregister_preview_service"]
