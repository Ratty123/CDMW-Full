"""Morph & Refit cross-body outfit port: orchestration around the existing Fit.

Stage 1 (rest-joint proportion warp) and Stage 2 (surface residual) are the
Fit's own reference-body route: the source body is moved from its skeleton's
bind pose into the target's, bone by bone, and what remains between it and the
target body becomes the native fitter's smooth displacement field. A port adds
the alias solver to that route (:func:`cross_body_match`), an explicit source
body, and a Build Mod step that keeps the garment's weights on target-valid
palette slots (:func:`retarget_outfit_for_build`). Settings live on the session
as the optional ``cross_body`` record; without one, Fit and Build Mod behave as
before.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY, CrossBodySettings, match_bone_names

#: Player body folders and the Create New Item wearer each one is. Oongka's body is in
#: ``5_pom`` and hangs on Kliff's skeleton; ``14_ptm`` is another race with its own armour.
RIG_WEARERS = {
    "character/model/1_pc/1_phm": "kliff",
    "character/model/1_pc/2_phw": "damiane",
    "character/model/1_pc/5_pom": "oongka",
}

_RIG_LABELS = {"1_phm": "Kliff (1_phm)", "2_phw": "Damiane (2_phw)", "5_pom": "Oongka (5_pom)"}


def rig_label(rig: str) -> str:
    """A rig folder as the user knows it: "Damiane (2_phw)", or the folder name."""
    name = PurePosixPath(str(rig)).name
    return _RIG_LABELS.get(name, name)


def rig_folder(model_path: str) -> str:
    """``character/model/<group>/<rig>`` of a model path, or ""."""
    parts = PurePosixPath(str(model_path).replace("\\", "/").casefold()).parts
    if len(parts) < 5 or parts[:2] != ("character", "model"):
        return ""
    return "/".join(parts[:4])


def detect_cross_body(garment_path: str, body_path: str) -> tuple[str, str] | None:
    """(source rig, target rig) when the body belongs to another rig than the garment."""
    source, target = rig_folder(garment_path), rig_folder(body_path)
    if source and target and source != target:
        return source, target
    return None


def port_wearer(target_rig: str) -> str | None:
    return RIG_WEARERS.get(str(target_rig).casefold())


def cross_body_match(source_skeleton, target_skeleton) -> tuple[dict[str, str], dict]:
    """The alias map for the reference retarget and its summary for the Fit readout."""
    from cdmw.modding.mesh_cross_body import proportion_report

    source = [str(bone.name) for bone in tuple(getattr(source_skeleton, "bones", ()) or ())]
    target = [str(bone.name) for bone in tuple(getattr(target_skeleton, "bones", ()) or ())]
    match = match_bone_names(source, target)
    summary = {"exact": len(match.exact), "alias": len(match.aliases), "ambiguous": list(match.ambiguous),
               "source_only": list(match.source_only), "target_only": len(match.target_only),
               "proportions": proportion_report(source_skeleton, target_skeleton)}
    return dict(match.mapping), summary


def summary_line(summary: dict | None) -> str:
    if not summary:
        return ""
    ratio = summary.get("proportions", {}).get("height", {}).get("ratio")
    height = f", height x{ratio:.2f}" if isinstance(ratio, float) and ratio == ratio else ""
    folded = len(summary.get("source_only", ()))
    return (f"Cross-body port: {summary.get('exact', 0)} exact and {summary.get('alias', 0)} alias bone matches, "
            f"{folded} bones folded to an ancestor{height}.")


def session_cross_body(context) -> CrossBodySettings | None:
    record = context.refit_extension(CROSS_BODY_KEY) if callable(getattr(context, "refit_extension", None)) else None
    return CrossBodySettings.from_dict(record) if record else None


def fit_uses_body_weights(settings: CrossBodySettings | None, requested: bool) -> bool:
    """Hybrid keeps the authored weights unless a target-body blend was asked for."""
    if settings is None:
        return requested
    return requested and (settings.retarget == "full" or settings.target_weight_blend > 0)


@dataclass
class CrossBodyBuildReport:
    parts: dict[str, dict] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def record(self) -> dict:
        return {"experimental": True, "outfits": self.parts}


class CrossBodyRefused(ValueError):
    """The port cannot be written without unverified palette slots or dropped influences."""


def retarget_outfit_for_build(snapshot, morph_state, settings: CrossBodySettings, requests: Sequence[object],
                              *, stop_event=None) -> tuple[list[object], CrossBodyBuildReport]:
    """Build Mod step: every written garment PAC keeps its weights on target-valid slots."""
    from cdmw.domain.archives.mutation import ArchivePatchRequest
    from cdmw.modding.mesh_cross_body import hybrid_retarget_pac, skeleton_parents, target_valid_slots
    from cdmw.services.mesh_archive_refit import archive_refit_body_assets
    from cdmw.services.mesh_refit_reference_lookup import _dependencies, _reader, _skeleton
    from cdmw.services.mesh_service_morph_jiggle import palette_names

    context = getattr(snapshot, "archive_refit_context", None)
    if context is None:
        raise CrossBodyRefused("A cross-body port needs a Morph & Refit body and bound garments.")
    bodies = archive_refit_body_assets(context, morph_state)
    if len(bodies) != 1:
        raise CrossBodyRefused("A cross-body port needs exactly one target body.")
    dependencies = _dependencies(context)
    if dependencies is None:
        raise CrossBodyRefused("The archive files the outfit was loaded with are no longer available.")
    read = _reader(None)

    def skeleton(asset):
        resolved = _skeleton(asset, dependencies, read)
        if isinstance(resolved, str):
            raise CrossBodyRefused(f"Cross-body port: {resolved}.")
        return resolved.skeleton

    target = skeleton(bodies[0])
    target_names = [str(bone.name) for bone in target.bones]
    target_parents = skeleton_parents(target)
    garments = {asset.entry.identity: asset for asset in context.assets
                if asset.entry.identity != bodies[0].entry.identity}
    report = CrossBodyBuildReport()
    result = []
    refusals = []
    for request in requests:
        raise_if_cancelled(stop_event, "Cross-body port cancelled.")
        asset = garments.get(request.entry.identity)
        if asset is None or not str(request.entry.path).casefold().endswith(".pac"):
            result.append(request)
            continue
        source = skeleton(asset)
        names = palette_names(bytes(request.payload_data), source)
        if not names:
            refusals.append(f"{request.entry.path}: its bone palette does not resolve on its own skeleton")
            continue
        match = match_bone_names([str(b.name) for b in source.bones], target_names)
        retargeted = hybrid_retarget_pac(bytes(request.payload_data), names, match, skeleton_parents(source),
                                         target_names, target_parents, strict_palette=settings.strict_palette,
                                         valid_slots=target_valid_slots(bytes(request.payload_data), target))
        diagnostics = retargeted.diagnostics
        report.parts[str(request.entry.path)] = {
            "changed_rows": diagnostics.changed_rows, "cloth_rows": diagnostics.cloth_rows,
            "capped_rows": diagnostics.capped_rows, "refused_parts": dict(diagnostics.refused_parts),
            "unresolved_palette_slots": {str(k): v for k, v in diagnostics.unresolved_slots.items()},
            "dormant_palette_slots": {str(k): v for k, v in diagnostics.dormant_slots.items()},
            "bones": diagnostics.table(),
        }
        if not diagnostics.ok:
            reasons = list(diagnostics.refused_parts.values())
            if diagnostics.unresolved_slots:
                reasons.append("palette slots the target skeleton lacks: "
                               + ", ".join(sorted(set(diagnostics.unresolved_slots.values()))))
            refusals.append(f"{PurePosixPath(str(request.entry.path)).name}: " + "; ".join(reasons))
            continue
        if diagnostics.dormant_slots:
            report.notes.append(
                f"{PurePosixPath(str(request.entry.path)).name} keeps unused palette slots for bones the body's "
                f"skeleton lacks: {', '.join(sorted(set(diagnostics.dormant_slots.values())))}. "
                "How the game treats them is unproven.")
        if diagnostics.capped_rows:
            report.notes.append(f"{PurePosixPath(str(request.entry.path)).name}: {diagnostics.capped_rows} skin rows "
                                "were cut to their record's influence limit (6, or 4 on cloth).")
        result.append(ArchivePatchRequest(request.entry, retargeted.data))
    if refusals:
        raise CrossBodyRefused("The cross-body port was not built, so no unverified bone is shipped: "
                               + " | ".join(refusals))
    report.notes.append("Cross-body port is experimental: test the outfit in game. Palettes were not extended.")
    return result, report


__all__ = [
    "CrossBodyBuildReport", "CrossBodyRefused", "RIG_WEARERS", "cross_body_match", "detect_cross_body",
    "fit_uses_body_weights", "port_wearer", "rig_label", "retarget_outfit_for_build", "rig_folder", "session_cross_body",
    "summary_line",
]
