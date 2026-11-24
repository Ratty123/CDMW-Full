"""Pure rules for Morph & Refit's Batch Multi-Outfit Refit Queue.

A batch applies one saved recipe (fit options, optional cross-body port,
jiggle transfer and body hiding) to several outfits against one target body.
Each outfit ends as one of:

* **Pass**: fitted, no garment sample inside the body and no skin warning;
* **Pass with warnings**: fitted, with skin notes (missing palette bones for
  jiggle, rows cut to their influence limit) or small gaps below the requested
  clearance;
* **Needs manual touch-up**: a garment sample is inside the body by more than
  the tolerance, or the fit could not prove a gap;
* **Failed**: the outfit could not be fitted or built (refused port, unreadable
  PAC); siblings carry on;
* **Cancelled**: the queue stopped before the outfit finished.

These are fit and skin checks on the editor's geometry, not in-game proof.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import math

from cdmw.domain.mesh.body_hiding import BodyHidingChoice
from cdmw.domain.mesh.cross_body import CrossBodySettings
from cdmw.domain.mesh.jiggle_transfer import JiggleTransferSettings

RECIPE_FORMAT = "cdmw.mesh_refit_batch_recipe.v1"
PASS, WARN, TOUCH_UP, FAILED, CANCELLED = "pass", "pass_with_warnings", "needs_manual_touch_up", "failed", "cancelled"
STATUSES = (PASS, WARN, TOUCH_UP, FAILED, CANCELLED)
STATUS_LABELS = {PASS: "Pass", WARN: "Pass with warnings", TOUCH_UP: "Needs manual touch-up",
                 FAILED: "Failed", CANCELLED: "Cancelled"}
#: A sample this far inside the body (metres) needs a manual touch-up.
PENETRATION_TOLERANCE = 0.002
MAX_BATCH_OUTFITS = 64


@dataclass(frozen=True, slots=True)
class RefitBatchRecipe:
    """One saved recipe for every outfit in a batch; optional parts stay optional."""

    reference_body: bool = True
    body_weights: bool = True
    cross_body: CrossBodySettings | None = None
    jiggle: JiggleTransferSettings | None = None
    body_hiding: BodyHidingChoice | None = None
    name: str = ""

    def __post_init__(self):
        if type(self.reference_body) is not bool or type(self.body_weights) is not bool:
            raise ValueError("Invalid batch fit switches.")
        for value, kind in ((self.cross_body, CrossBodySettings), (self.jiggle, JiggleTransferSettings),
                            (self.body_hiding, BodyHidingChoice)):
            if value is not None and not isinstance(value, kind):
                raise ValueError("Invalid batch recipe part.")
        if not isinstance(self.name, str) or len(self.name) > 120:
            raise ValueError("A recipe name has at most 120 characters.")

    def to_dict(self) -> dict[str, object]:
        record: dict[str, object] = {"format": RECIPE_FORMAT, "name": self.name,
                                     "reference_body": self.reference_body, "body_weights": self.body_weights}
        for key, value in (("cross_body", self.cross_body), ("jiggle_transfer", self.jiggle),
                           ("body_hiding", self.body_hiding)):
            if value is not None:
                record[key] = value.to_dict()
        return record

    @classmethod
    def from_dict(cls, value: object) -> "RefitBatchRecipe":
        if not isinstance(value, Mapping) or value.get("format") != RECIPE_FORMAT:
            raise ValueError("Unsupported batch recipe format.")
        if set(value) - {"format", "name", "reference_body", "body_weights", "cross_body", "jiggle_transfer",
                         "body_hiding"}:
            raise ValueError("Unknown batch recipe settings.")
        return cls(
            reference_body=value.get("reference_body", True), body_weights=value.get("body_weights", True),
            cross_body=CrossBodySettings.from_dict(value["cross_body"]) if value.get("cross_body") else None,
            jiggle=JiggleTransferSettings.from_dict(value["jiggle_transfer"]) if value.get("jiggle_transfer") else None,
            body_hiding=BodyHidingChoice.from_dict(value["body_hiding"]) if value.get("body_hiding") else None,
            name=str(value.get("name", "")),
        )


def minimum_normal_offset(diagnostics: object) -> float | None:
    """The smallest signed garment-to-body offset any part reports (negative: inside the body)."""
    found: list[float] = []

    def walk(node):
        if isinstance(node, Mapping):
            for key, value in node.items():
                if key == "minimum_normal_offset" and isinstance(value, (int, float)) and math.isfinite(value):
                    found.append(float(value))
                else:
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)

    walk(diagnostics)
    return min(found) if found else None


def requested_clearance(diagnostics: object) -> float:
    found: list[float] = []

    def walk(node):
        if isinstance(node, Mapping):
            for key, value in node.items():
                if key == "requested_clearance" and isinstance(value, (int, float)) and math.isfinite(value):
                    found.append(float(value))
                else:
                    walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)

    walk(diagnostics)
    return max(found) if found else 0.0


@dataclass
class RefitBatchItemResult:
    outfit: str
    status: str = FAILED
    minimum_offset: float | None = None
    clearance: float = 0.0
    warnings: list[str] = field(default_factory=list)
    reason: str = ""
    output_files: list[str] = field(default_factory=list)
    fit_notes: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return STATUS_LABELS[self.status]

    @property
    def flagged(self) -> bool:
        return self.status in {TOUCH_UP, FAILED}

    def to_dict(self) -> dict[str, object]:
        return {"outfit": self.outfit, "status": self.status, "label": self.label,
                "minimum_offset_m": self.minimum_offset, "requested_clearance_m": self.clearance,
                "warnings": list(self.warnings), "reason": self.reason, "output_files": list(self.output_files),
                "fit_notes": list(self.fit_notes)}


def classify(minimum_offset: float | None, clearance: float, warnings) -> str:
    """Pass / Pass with warnings / Needs manual touch-up from the fit check and skin notes."""
    if minimum_offset is None:
        return TOUCH_UP
    if minimum_offset < -PENETRATION_TOLERANCE:
        return TOUCH_UP
    if warnings or minimum_offset < min(clearance, 0.0005) * 0.5:
        return WARN
    return PASS


def summarise(results) -> dict[str, int]:
    counts = {status: 0 for status in STATUSES}
    for result in results:
        counts[result.status] += 1
    return counts


__all__ = [
    "CANCELLED", "FAILED", "MAX_BATCH_OUTFITS", "PASS", "PENETRATION_TOLERANCE", "RECIPE_FORMAT", "STATUSES",
    "STATUS_LABELS", "TOUCH_UP", "WARN", "RefitBatchItemResult", "RefitBatchRecipe", "classify",
    "minimum_normal_offset", "requested_clearance", "summarise",
]
