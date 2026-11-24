"""Morph & Refit's experimental body-jiggle transfer: settings history and output.

The transfer is a source-relative output step. The session keeps one
:class:`JiggleTransferHistory`; Build Mod applies its current settings to each
garment PAC it writes, taking the jiggle from the body the Fit follows. Undo
steps back through earlier settings and **Restore original jiggle** clears the
transfer, so the garment keeps the jiggle values it was authored with. Drafts
carry the settings under an optional, versioned key; drafts without it open
unchanged.

The transfer is badged experimental. Mesh Editor's jiggle overlay and motion
preview read the editor's own jiggle state (owned by the Rust editor, which this
change does not alter), so they show the source values, not the transferred
ones, until the built mod is reopened.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.jiggle_transfer import (
    JIGGLE_TRANSFER_KEY, JiggleTransferReport, JiggleTransferSettings,
)

_HISTORY_LIMIT = 64


@dataclass
class JiggleTransferHistory:
    """Undoable settings for one editing session; ``None`` means no transfer."""

    _states: list[JiggleTransferSettings | None] = field(default_factory=lambda: [None])
    _position: int = 0

    @property
    def current(self) -> JiggleTransferSettings | None:
        return self._states[self._position]

    @property
    def can_undo(self) -> bool:
        return self._position > 0

    @property
    def can_redo(self) -> bool:
        return self._position < len(self._states) - 1

    def apply(self, settings: JiggleTransferSettings) -> JiggleTransferSettings:
        if not isinstance(settings, JiggleTransferSettings):
            raise TypeError("Jiggle transfer needs JiggleTransferSettings.")
        self._push(settings)
        return settings

    def restore(self) -> None:
        """Restore original jiggle: an undoable step back to no transfer."""
        if self.current is not None:
            self._push(None)

    def undo(self) -> JiggleTransferSettings | None:
        if self.can_undo:
            self._position -= 1
        return self.current

    def redo(self) -> JiggleTransferSettings | None:
        if self.can_redo:
            self._position += 1
        return self.current

    def _push(self, value):
        del self._states[self._position + 1:]
        self._states.append(value)
        if len(self._states) > _HISTORY_LIMIT:
            del self._states[0]
        self._position = len(self._states) - 1

    def payload(self) -> dict[str, object] | None:
        """The draft record: only the current settings (history is not saved)."""
        return None if self.current is None else self.current.to_dict()

    @classmethod
    def from_payload(cls, value: object) -> "JiggleTransferHistory":
        history = cls()
        if value is not None:
            history.apply(JiggleTransferSettings.from_dict(value))
            # A reopened draft starts with its settings as the baseline.
            history._states = [history.current]
            history._position = 0
        return history


def session_jiggle_history(session: object) -> JiggleTransferHistory:
    """The session's transfer history, created on first use."""
    history = getattr(session, "jiggle_transfer_history", None)
    if not isinstance(history, JiggleTransferHistory):
        history = JiggleTransferHistory()
        setattr(session, "jiggle_transfer_history", history)
    return history


def _sync(service, session_id: str, history: JiggleTransferHistory) -> JiggleTransferSettings | None:
    from cdmw.services.mesh_refit_extensions import set_session_extension

    set_session_extension(service, session_id, JIGGLE_TRANSFER_KEY,
                          None if history.current is None else history.current.to_dict())
    return history.current


def session_history(service, session_id: str) -> JiggleTransferHistory:
    """The session's history, seeded from a reopened draft's settings."""
    from cdmw.services.mesh_refit_extensions import session_extension

    session = service._session(session_id)
    history = getattr(session, "jiggle_transfer_history", None)
    if not isinstance(history, JiggleTransferHistory):
        history = JiggleTransferHistory.from_payload(session_extension(service, session_id, JIGGLE_TRANSFER_KEY))
        setattr(session, "jiggle_transfer_history", history)
    return history


def apply_session_jiggle_transfer(service, session_id: str, settings: JiggleTransferSettings):
    history = session_history(service, session_id)
    history.apply(settings)
    return _sync(service, session_id, history)


def undo_session_jiggle_transfer(service, session_id: str):
    history = session_history(service, session_id)
    history.undo()
    return _sync(service, session_id, history)


def redo_session_jiggle_transfer(service, session_id: str):
    history = session_history(service, session_id)
    history.redo()
    return _sync(service, session_id, history)


def restore_session_original_jiggle(service, session_id: str):
    history = session_history(service, session_id)
    history.restore()
    return _sync(service, session_id, history)


def draft_jiggle_record(payload: Mapping[str, object], history: JiggleTransferHistory | None) -> dict[str, object]:
    """``payload`` with the optional transfer key added, or left out when unused."""
    result = dict(payload)
    record = None if history is None else history.payload()
    if record is None:
        result.pop(JIGGLE_TRANSFER_KEY, None)
    else:
        result[JIGGLE_TRANSFER_KEY] = record
    return result


def jiggle_history_from_draft(payload: Mapping[str, object]) -> JiggleTransferHistory:
    """Read the optional key; an older draft without it has no transfer."""
    return JiggleTransferHistory.from_payload(dict(payload or {}).get(JIGGLE_TRANSFER_KEY))


def rigid_exclusions(asset_part_indices: Sequence[int], morph_state, working_mesh) -> tuple[frozenset[int], dict[int, frozenset[int]]]:
    """Rigid component Parts and island vertices of one asset, in its own Part order."""
    refit = getattr(morph_state, "refit", None)
    local = {int(session): position for position, session in enumerate(asset_part_indices)}
    parts, vertices = set(), {}
    for item in tuple(getattr(refit, "garment_settings", ()) or ()):
        position = local.get(int(item.submesh_index))
        if position is None:
            continue
        if item.mode == "rigid_component":
            parts.add(position)
            continue
        submeshes = tuple(getattr(working_mesh, "submeshes", ()) or ())
        if not 0 <= int(item.submesh_index) < len(submeshes):
            continue
        faces = tuple(submeshes[int(item.submesh_index)].faces)
        chosen = set()
        for island in tuple(getattr(item, "island_settings", ()) or ()):
            if island.mode != "rigid_component":
                continue
            for face in island.face_indices:
                if 0 <= int(face) < len(faces):
                    chosen.update(int(v) for v in faces[int(face)])
        if chosen:
            vertices[position] = frozenset(chosen)
    return frozenset(parts), vertices


def palette_names(data: bytes, skeleton: object) -> tuple[str, ...]:
    """Bone names for each PAC palette slot, or () when the palette does not resolve."""
    from cdmw.modding.mesh_parser import resolve_pac_bone_palette

    bones = tuple(getattr(skeleton, "bones", ()) or ())
    palette = resolve_pac_bone_palette(data, skeleton) if bones else ()
    return tuple(str(bones[index].name) if 0 <= index < len(bones) else "" for index in palette)


@dataclass(frozen=True)
class JiggleTransferPlan:
    settings: JiggleTransferSettings
    body_path: str
    #: garment entry identity -> (local rigid parts, local rigid vertices, palette names, appearance)
    garments: Mapping[object, tuple[frozenset[int], dict[int, frozenset[int]], tuple[str, ...]]]
    surface: object
    name_key: Callable[[str], str] | None = None


def plan_jiggle_transfer(
    context,
    morph_state,
    working_mesh,
    settings: JiggleTransferSettings,
    skeleton_for: Callable[[object], object],
    *,
    name_key: Callable[[str], str] | None = None,
    body_current: bytes | None = None,
    body_points=None,
) -> JiggleTransferPlan:
    """Prepare the body surface and each garment's exclusions; refuse without a body.

    ``skeleton_for(asset)`` returns the asset's parsed skeleton or raises.
    ``body_current`` is the body PAC as it is now (rebuilt from its current
    shape), so a slider-morphed body is measured where the fitted garment is.
    ``body_points`` (one position list per body LOD 0 Part, in the editor's
    neutral space) places the body where the editor shows it instead.
    Each asset's neutral appearance maps body and garments into one space.
    """
    from cdmw.modding.pac_jiggle_transfer import BodySurface
    from cdmw.services.mesh_archive_refit import archive_refit_body_assets

    bodies = archive_refit_body_assets(context, morph_state)
    if len(bodies) != 1:
        raise ValueError("Jiggle transfer needs exactly one loaded body for the Fit to follow.")
    body = bodies[0]
    body_data = bytes(getattr(body.source, "original_data", b"") or b"")
    if not body_data:
        raise ValueError("The body has no original PAC bytes to read jiggle from.")
    names = palette_names(body_data, skeleton_for(body))
    if not names:
        raise ValueError("The body's bone palette does not resolve against its skeleton.")
    surface = BodySurface(body_data, names, current_data=body_current,
                          appearance=getattr(body, "neutral_appearance", None), current_points=body_points,
                          **({"name_key": name_key} if name_key else {}))
    body_ids = {body.entry.identity}
    garments = {}
    garment_indices = set(getattr(getattr(morph_state, "refit", None), "garment_submesh_indices", ()) or ())
    for asset in context.assets:
        if asset.entry.identity in body_ids or not garment_indices.intersection(asset.part_indices):
            continue
        rigid_parts, rigid_vertices = rigid_exclusions(asset.part_indices, morph_state, working_mesh)
        data = bytes(getattr(asset.source, "original_data", b"") or b"")
        try:
            garment_names = palette_names(data, skeleton_for(asset)) if data else ()
        except ValueError:
            garment_names = ()
        garments[asset.entry.identity] = (rigid_parts, rigid_vertices, garment_names,
                                          getattr(asset, "neutral_appearance", None))
    if not garments:
        raise ValueError("Bind at least one garment before transferring body jiggle.")
    return JiggleTransferPlan(settings, str(body.entry.path), garments, surface, name_key)


def apply_jiggle_transfer(
    plan: JiggleTransferPlan,
    requests: Sequence[object],
    *,
    replace_request: Callable[[object, bytes], object],
    stop_event=None,
) -> tuple[list[object], JiggleTransferReport]:
    """Return ``requests`` with every planned garment PAC transferred.

    ``replace_request(request, data)`` builds the replacement patch request.
    """
    from cdmw.modding.pac_jiggle_transfer import transfer_body_jiggle

    combined = JiggleTransferReport()
    result = []
    seen = set()
    for request in requests:
        raise_if_cancelled(stop_event, "Jiggle transfer cancelled.")
        entry = request.entry
        planned = plan.garments.get(entry.identity)
        if planned is None or not str(entry.path).casefold().endswith(".pac"):
            result.append(request)
            continue
        rigid_parts, rigid_vertices, names, appearance = planned
        kwargs = {"name_key": plan.name_key} if plan.name_key else {}
        data, report = transfer_body_jiggle(
            bytes(request.payload_data), plan.surface, names, plan.settings,
            rigid_parts=rigid_parts, rigid_vertices=rigid_vertices, appearance=appearance,
            stop_event=stop_event, **kwargs,
        )
        seen.add(entry.identity)
        combined.parts.extend(report.parts)
        combined.missing_palette_bones.update(
            {f"{PurePosixPath(str(entry.path)).name} {key}": value for key, value in report.missing_palette_bones.items()})
        combined.notes.extend(report.notes)
        result.append(replace_request(request, data))
    if not seen:
        combined.notes.append("No bound garment PAC is written by this build, so no jiggle was transferred.")
    return result, combined


def transfer_jiggle_for_build(snapshot, morph_state, settings: JiggleTransferSettings, requests,
                              *, body_current: bytes | None = None, stop_event=None, name_key=None):
    """Build Mod step: transfer the Fit body's jiggle into every written garment PAC."""
    from cdmw.domain.archives.mutation import ArchivePatchRequest
    from cdmw.services.mesh_refit_reference_lookup import _dependencies, _reader, _skeleton

    context = getattr(snapshot, "archive_refit_context", None)
    if context is None:
        raise ValueError("Jiggle transfer needs a Morph & Refit body and bound garments.")
    dependencies = _dependencies(context)
    if dependencies is None:
        raise ValueError("Jiggle transfer needs the archive files the body was loaded with; reopen the body.")
    read = _reader(None)

    def skeleton_for(asset):
        resolved = _skeleton(asset, dependencies, read)
        if isinstance(resolved, str):
            raise ValueError(f"Jiggle transfer: {resolved}.")
        return resolved.skeleton

    plan = plan_jiggle_transfer(context, morph_state, snapshot.mesh, settings, skeleton_for, name_key=name_key,
                                body_current=body_current)
    return apply_jiggle_transfer(plan, requests, stop_event=stop_event,
                                 replace_request=lambda request, data: ArchivePatchRequest(request.entry, data))


__all__ = [
    "transfer_jiggle_for_build",
    "apply_session_jiggle_transfer", "redo_session_jiggle_transfer", "restore_session_original_jiggle",
    "session_history", "undo_session_jiggle_transfer",
    "JiggleTransferHistory", "JiggleTransferPlan", "apply_jiggle_transfer", "draft_jiggle_record",
    "jiggle_history_from_draft", "palette_names", "plan_jiggle_transfer", "rigid_exclusions",
    "session_jiggle_history",
]
