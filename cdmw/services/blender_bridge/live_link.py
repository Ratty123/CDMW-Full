"""Live Link optional preview bridge (deferred to Alpha.9).

In Alpha.8, Crimson Live Edit (Live Link) is excluded so ``live_link_available()``
always returns ``False`` and ``preview_in_live_edit()`` declines gracefully
without dynamically importing archived Live Link modules.
"""

from __future__ import annotations


def live_link_available() -> bool:
    return False


def preview_in_live_edit(_tab) -> str:
    """Live Link preview is deferred to Alpha.9."""

    return "Live Link is deferred to alpha.9."


__all__ = ["live_link_available", "preview_in_live_edit"]
