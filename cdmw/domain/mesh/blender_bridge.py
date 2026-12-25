"""Pure Blender Bridge rules: link and sync states, Fast Apply, availability.

No Qt, no I/O. The service feeds events in; the UI reads states out.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Mapping

from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import (
    HEARTBEAT_STALE_SECONDS,
    HELLO_TIMEOUT_SECONDS,
    LINK_STATES,
    SYNC_STATES,
)

#: Link states without a working Blender behind them. Edit in Blender starts over, and all but a closed
#: link also recover when Blender says hello again.
TERMINAL_STATES = frozenset({"blender_missing", "blender_closed", "closed", "faulted"})

LINK_LABELS = {
    "none": "Not linked", "exporting": "Exporting for Blender", "launching": "Starting Blender",
    "waiting_hello": "Waiting for Blender", "connected": "Connected", "blender_missing": "Blender did not answer",
    "blender_closed": "Blender closed", "closed": "Link closed", "faulted": "Link stopped",
}
SYNC_LABELS = {
    "in_sync": "In sync", "edited_in_blender": "Edited in Blender", "return_waiting": "Return waiting",
    "cdmw_changed": "CDMW changed", "both_changed": "Both changed",
}


@dataclass(frozen=True)
class LinkStatus:
    state: str = "none"
    sync: str = "in_sync"
    since: float = 0.0
    blender_pid: int = 0
    reason: str = ""

    def __post_init__(self) -> None:
        if self.state not in LINK_STATES or self.sync not in SYNC_STATES:
            raise ValueError(f"Unknown bridge state {self.state}/{self.sync}")

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_STATES


_EDGES = {
    ("none", "export"): "exporting",
    ("exporting", "launch"): "launching",
    ("exporting", "attach"): "waiting_hello",
    ("exporting", "hello"): "connected",
    ("launching", "launched"): "waiting_hello",
    ("launching", "export"): "exporting",
    ("waiting_hello", "export"): "exporting",
    ("waiting_hello", "hello"): "connected",
    ("connected", "hello"): "connected",
    ("connected", "export"): "connected",
    # A Blender that was slow to start, or that found its way back after an error.
    ("none", "hello"): "connected",
    ("blender_missing", "hello"): "connected",
    ("blender_closed", "hello"): "connected",
    ("faulted", "hello"): "connected",
}


def advance(status: LinkStatus, event: str, *, now: float, pid: int = 0, reason: str = "") -> LinkStatus:
    """Apply one link event. Unknown edges are refused, never guessed."""

    if event == "close":
        return replace(status, state="closed", since=now, reason=reason or "Closed in CDMW")
    if event == "fault":
        return replace(status, state="faulted", since=now, reason=reason)
    if event == "goodbye":
        return replace(status, state="blender_closed", since=now, reason=reason or "Blender closed the link")
    if status.terminal and event == "export":
        return LinkStatus(state="exporting", since=now)
    target = _EDGES.get((status.state, event))
    if target is None:
        raise ValueError(f"A bridge link in {status.state} cannot take {event}.")
    changed = target != status.state
    return replace(status, state=target, since=now if changed else status.since,
                   blender_pid=pid or status.blender_pid, reason=reason)


def check_liveness(status: LinkStatus, *, now: float, heartbeat_age: float | None, pid_alive: bool) -> LinkStatus:
    """Time out a missing hello, and notice a Blender that went away."""

    if status.state == "waiting_hello" and now - status.since > HELLO_TIMEOUT_SECONDS:
        return replace(status, state="blender_missing", since=now,
                       reason="Blender did not answer within 60 seconds. If it is still starting, it connects by "
                              "itself. If it closed, click Edit in Blender again.")
    if status.state == "connected":
        stale = heartbeat_age is None or heartbeat_age > HEARTBEAT_STALE_SECONDS
        if stale and not pid_alive:
            return replace(status, state="blender_closed", since=now, reason="Blender is no longer running.")
    return status


def sync_state(*, blender_dirty: bool, cdmw_changed: bool, return_waiting: bool) -> str:
    if return_waiting:
        return "return_waiting"
    if blender_dirty and cdmw_changed:
        return "both_changed"
    if blender_dirty:
        return "edited_in_blender"
    if cdmw_changed:
        return "cdmw_changed"
    return "in_sync"


#: Review warnings that always stop Fast Apply.
FAST_APPLY_PAUSES = frozenset({"BOTH_CHANGED", "TOPOLOGY", "FIT_BAKE", "CLOTH_DISPLACED", "CLOTH_TRANSFER",
                               "TEXTURE_OVERWRITE", "BAKED_PREVIEW_TEXTURE", "ARCHIVE_REFIT"})


def fast_apply_decision(*, enabled: bool, route: str, pauses: Iterable[str]) -> tuple[bool, tuple[str, ...]]:
    """(apply without Review, the reasons Review opens instead)."""

    reasons = tuple(sorted(set(pauses) & FAST_APPLY_PAUSES | ({"TOPOLOGY"} if route != "edit" else set())))
    if not enabled:
        return False, ("FAST_APPLY_OFF", *reasons)
    return (not reasons), reasons


def edit_in_blender_availability(facts: Mapping[str, object]) -> tuple[bool, str]:
    """Whether Edit in Blender can start, with the reason the button shows when not."""

    if not facts.get("blender_configured"):
        return False, "Choose Blender's program first (Install / Update Bridge in Blender)."
    if not facts.get("session_open"):
        return False, "Open a mesh first."
    if facts.get("archive_refit"):
        return False, "Finish this refit first, then edit the result in Blender."
    if facts.get("hair_unconverted"):
        return False, "Convert hair guides to ordinary geometry before editing in Blender."
    if facts.get("replacement_pending"):
        return False, "Finish or undo the replacement before editing in Blender."
    if facts.get("busy"):
        return False, "Wait for the current Mesh Editor task to finish."
    return True, ""


__all__ = [
    "FAST_APPLY_PAUSES", "LINK_LABELS", "LinkStatus", "SYNC_LABELS", "TERMINAL_STATES", "advance", "check_liveness",
    "edit_in_blender_availability", "fast_apply_decision", "sync_state",
]
