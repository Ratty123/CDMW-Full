"""Optional, versioned Morph & Refit records carried by drafts.

Each record is validated by its own owner before it is accepted. A record this
app does not know (written by a newer one) is dropped on load rather than
carried forward unvalidated; a draft without any record loads unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from cdmw.domain.mesh.body_hiding import BODY_HIDING_KEY, BodyHidingChoice
from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY, CrossBodySettings
from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY, JiggleTransferSettings


_VALIDATORS: dict[str, Callable[[object], object]] = {
    JIGGLE_TRANSFER_KEY: lambda value: JiggleTransferSettings.from_dict(value).to_dict(),
    BODY_HIDING_KEY: lambda value: BodyHidingChoice.from_dict(value).to_dict(),
    CROSS_BODY_KEY: lambda value: CrossBodySettings.from_dict(value).to_dict(),
}


def validated_refit_extensions(payload: object) -> tuple[tuple[str, object], ...]:
    if not isinstance(payload, Mapping):
        raise ValueError("Invalid Morph & Refit draft settings.")
    rows = {}
    for key, value in payload.items():
        validator = _VALIDATORS.get(str(key))
        if validator is None:
            continue
        rows[str(key)] = validator(value)
    return tuple(sorted(rows.items()))


def session_extension(service, session_id: str, key: str):
    session = service._session(session_id)
    context = getattr(session, "archive_refit_context", None)
    return None if context is None else context.refit_extension(key)


def set_session_extension(service, session_id: str, key: str, value) -> None:
    """Store a validated record on the session's Refit context (UI thread or worker, under its lock)."""
    if key not in _VALIDATORS:
        raise ValueError(f"Unknown Morph & Refit setting: {key}")
    session = service._session(session_id)
    with session.export_lock:
        context = getattr(session, "archive_refit_context", None)
        if context is None:
            raise ValueError("Load a body and garments in Morph & Refit first.")
        record = None if value is None else _VALIDATORS[key](value)
        session.archive_refit_context = context.with_refit_extension(key, record)


__all__ = ["session_extension", "set_session_extension", "validated_refit_extensions"]
