"""Send a ported outfit to Create New Item, pre-wired to be wearable by the target body.

Mesh Editor offers the wearer when it opens the built outfit in Create New
Item; the New Item controller takes it once, when the first template that
allows that character is chosen, and says so. A chosen body-hiding tag does
not travel: Create New Item keeps its own body-visibility choices. An offer expires after ten
minutes or when taken. UI thread only; nothing is written.
"""

from __future__ import annotations

from dataclasses import dataclass
import time

_EXPIRY_SECONDS = 600.0
_PENDING: list["PortHandoff"] = []


@dataclass(frozen=True)
class PortHandoff:
    model_path: str
    wearer: str
    offered_at: float = 0.0


def offer_port_handoff(model_path: str, wearer: str) -> PortHandoff:
    if wearer not in {"kliff", "damiane", "oongka"}:
        raise ValueError("A ported outfit can be handed to Create New Item only for a playable character.")
    handoff = PortHandoff(str(model_path), wearer, time.monotonic())
    _PENDING[:] = [handoff]
    return handoff


def pending_port_handoff() -> PortHandoff | None:
    if _PENDING and time.monotonic() - _PENDING[0].offered_at > _EXPIRY_SECONDS:
        _PENDING.clear()
    return _PENDING[0] if _PENDING else None


def take_port_handoff() -> PortHandoff | None:
    handoff = pending_port_handoff()
    _PENDING.clear()
    return handoff


__all__ = ["PortHandoff", "offer_port_handoff", "pending_port_handoff", "take_port_handoff"]
