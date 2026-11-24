"""The five Patch Health tiers (plan `#6` D5) as a pure state machine.

The tier strings are the ones `cdmw/services/cdpatch_integration.py` (`#5`) and
`audio_edit_service` (`#1`) already report, so a component's own verdict slots in.

`classify` reads `HealthEvidence`, gathered by `patch_health_service`:

1. a mod CDMW did not write, with no CDMW baseline or recipe, is always
   **Unverified Third-Party**; its heuristics are listed but never promote it;
2. a file that no longer parses, or a component the game can no longer take, is
   **Incompatible**;
3. a 3-way merge conflict, a changed dependency, a component that needs review, or no
   recorded baseline at all is **Stale / Review Needed** (an unknown baseline is never
   healthy);
4. a changed game build or shipped file under recipes, declarative edits or files
   whose 3-way merge is clean is **Auto-Rebasable**;
5. only a recorded build that matches the installed one, with every touched shipped
   file unchanged, is **Verified Healthy**.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional

VERIFIED_HEALTHY = "verified_healthy"
AUTO_REBASABLE = "auto_rebasable"
STALE_REVIEW_NEEDED = "stale_review_needed"
INCOMPATIBLE = "incompatible"
UNVERIFIED_THIRD_PARTY = "unverified_third_party"
TIERS = (VERIFIED_HEALTHY, AUTO_REBASABLE, STALE_REVIEW_NEEDED, INCOMPATIBLE, UNVERIFIED_THIRD_PARTY)
TIER_LABELS = {
    VERIFIED_HEALTHY: "Verified Healthy",
    AUTO_REBASABLE: "Auto-Rebasable",
    STALE_REVIEW_NEEDED: "Stale / Review Needed",
    INCOMPATIBLE: "Incompatible",
    UNVERIFIED_THIRD_PARTY: "Unverified Third-Party",
}
#: Worst first, for the component tiers a subject collects (third-party is not a component tier).
_SEVERITY = (INCOMPATIBLE, STALE_REVIEW_NEEDED, AUTO_REBASABLE, VERIFIED_HEALTHY)

SUBJECT_PROJECT = "project"
SUBJECT_CDMW_MOD = "cdmw_mod"
SUBJECT_THIRD_PARTY = "third_party_mod"


@dataclass(frozen=True)
class HealthEvidence:
    subject_kind: str
    #: CDMW wrote it (generator), or it is a project folder.
    written_by_cdmw: bool
    #: A CDMW baseline, project witness or recipe records what it was built from.
    has_baseline: bool
    #: `mod_compatibility.build_status`: "same", "changed" or "unknown".
    build_status: str = "unknown"
    #: Touched shipped files whose current hash differs from the recorded one.
    files_changed: tuple[str, ...] = ()
    #: ... of which these are rebuilt from recipes or declarative edits.
    rebuildable_changes: tuple[str, ...] = ()
    #: ... of which these merge cleanly 3-way (baseline, mod, current game).
    clean_merges: tuple[str, ...] = ()
    merge_conflicts: tuple[str, ...] = ()
    dependency_changed: tuple[str, ...] = ()
    parse_failures: tuple[str, ...] = ()
    #: Tiers the owning contracts gave the subject's recipes and components.
    component_tiers: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    #: Non-authoritative observations about a third-party mod.
    heuristics: tuple[str, ...] = ()


@dataclass(frozen=True)
class HealthVerdict:
    key: str
    name: str
    subject_kind: str
    tier: str
    reasons: tuple[str, ...] = ()
    heuristics: tuple[str, ...] = ()
    #: Batch rebase may rebuild it (CDMW-owned and Auto-Rebasable only).
    rebasable: bool = False
    folder: Optional[str] = None
    details: Mapping[str, object] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return TIER_LABELS[self.tier]


def worst(tiers: Iterable[str]) -> Optional[str]:
    found = [tier for tier in tiers if tier in _SEVERITY]
    return min(found, key=_SEVERITY.index) if found else None


def classify(evidence: HealthEvidence) -> tuple[str, tuple[str, ...]]:
    """(tier, reasons) for one project or mod."""

    reasons = list(evidence.reasons)
    if evidence.subject_kind == SUBJECT_THIRD_PARTY or not evidence.written_by_cdmw:
        if not reasons:
            reasons.append("CDMW did not write this mod and holds no baseline for it; the notes below are "
                           "heuristics, not a verdict.")
        return UNVERIFIED_THIRD_PARTY, tuple(reasons)
    component = worst(evidence.component_tiers)
    if evidence.parse_failures or component == INCOMPATIBLE:
        reasons.extend(f"{path} no longer reads as its format." for path in evidence.parse_failures)
        return INCOMPATIBLE, tuple(reasons)
    if evidence.merge_conflicts or evidence.dependency_changed or component == STALE_REVIEW_NEEDED:
        reasons.extend(evidence.merge_conflicts)
        reasons.extend(f"{path}: a referenced game file changed." for path in evidence.dependency_changed)
        return STALE_REVIEW_NEEDED, tuple(reasons)
    if not evidence.has_baseline:
        reasons.append("No baseline is recorded, so CDMW cannot tell what the game changed under it.")
        return STALE_REVIEW_NEEDED, tuple(reasons)
    covered = set(evidence.rebuildable_changes) | set(evidence.clean_merges)
    uncovered = [path for path in evidence.files_changed if path not in covered]
    if uncovered:
        reasons.extend(f"{path}: the game changed this file and the mod replaces it whole; review it in its "
                       "studio." for path in uncovered)
        return STALE_REVIEW_NEEDED, tuple(reasons)
    if evidence.files_changed or evidence.build_status == "changed" or component == AUTO_REBASABLE:
        if evidence.build_status == "changed":
            reasons.append("The game build changed since it was built.")
        reasons.extend(f"{path}: changed in the game; it rebuilds cleanly." for path in evidence.files_changed)
        return AUTO_REBASABLE, tuple(reasons)
    if evidence.build_status != "same":
        reasons.append("The game build it was made for cannot be compared with the installed one.")
        return STALE_REVIEW_NEEDED, tuple(reasons)
    return VERIFIED_HEALTHY, tuple(reasons)


def verdict(key: str, name: str, evidence: HealthEvidence, *, folder: Optional[str] = None,
            details: Optional[Mapping[str, object]] = None) -> HealthVerdict:
    tier, reasons = classify(evidence)
    owned = evidence.subject_kind in (SUBJECT_PROJECT, SUBJECT_CDMW_MOD) and evidence.written_by_cdmw
    return HealthVerdict(key, name, evidence.subject_kind, tier, reasons, evidence.heuristics,
                         owned and tier == AUTO_REBASABLE, folder, dict(details or {}))


__all__ = [
    "AUTO_REBASABLE", "INCOMPATIBLE", "STALE_REVIEW_NEEDED", "SUBJECT_CDMW_MOD", "SUBJECT_PROJECT",
    "SUBJECT_THIRD_PARTY", "TIERS", "TIER_LABELS", "UNVERIFIED_THIRD_PARTY", "VERIFIED_HEALTHY", "HealthEvidence",
    "HealthVerdict", "classify", "verdict", "worst",
]
