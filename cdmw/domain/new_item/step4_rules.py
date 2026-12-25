"""Step 4 (Stats, Perks & Prices) rules: perk kinds, the item summary card and the
lazy authoring-index queue. Pure; no Qt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------------- perk kinds

#: (id, label) for the perk filter chips. Stat gems are `Item_Stat_*`, Abyss skills
#: (the elemental abilities among them) are `Item_Skill_*`.
PERK_KINDS: Tuple[Tuple[str, str], ...] = (("all", "All"), ("stat", "Stat Gems"), ("skill", "Abyss Skills"))


def perk_kind(detail: str) -> str:
    """``stat``, ``skill`` or ``other`` from a perk catalogue detail line."""

    text = str(detail or "").strip()
    if text.startswith("Ability."):
        return "skill"
    if text.startswith("Stat perk."):
        return "stat"
    lowered = text.casefold()
    if "item_skill" in lowered:
        return "skill"
    if "item_stat" in lowered:
        return "stat"
    return "other"


def filter_perks(entries: Iterable[Tuple[int, str, str]], kind: str) -> Tuple[Tuple[int, str, str], ...]:
    """Catalogue ``(key, label, detail)`` entries of one kind (``all`` keeps everything)."""

    if kind == "all":
        return tuple(entries)
    return tuple(entry for entry in entries if perk_kind(entry[2]) == kind)


# ---------------------------------------------------------------------- summary card


@dataclass(frozen=True)
class ItemSummary:
    """What the docked Live Item Summary Card shows. Built from the draft by the UI."""

    name: str = ""
    template: str = ""
    tier: Optional[int] = None
    required_level: Optional[int] = None
    stat_ranges: Tuple[Tuple[str, int, int], ...] = ()
    levels: int = 0
    sockets: int = 0
    sockets_custom: bool = False
    perks: Tuple[str, ...] = ()
    bonus_levels: int = 0
    bonuses: int = 0
    price: Optional[int] = None
    price_currency: str = ""
    companions: int = 0
    #: The headings whose value is the item's own rather than the template's.
    changed: frozenset = frozenset()


def summary_lines(summary: ItemSummary) -> Tuple[Tuple[str, str], ...]:
    """``(heading, value)`` rows for the card, in display order."""

    rows: List[Tuple[str, str]] = [("Item", summary.name or "Unnamed item")]
    if summary.template:
        rows.append(("Template", summary.template))
    if summary.tier is not None:
        rows.append(("Tier", str(summary.tier)))
    if summary.required_level is not None:
        rows.append(("Required level", str(summary.required_level)))
    rows.append(("Enhancement levels", str(summary.levels)))
    for label, low, high in summary.stat_ranges[:6]:
        rows.append((label, f"{low:,}" if low == high else f"{low:,} → {high:,}"))
    rows.append(("Sockets", f"{summary.sockets} ({'custom' if summary.sockets_custom else 'inherited'})"))
    rows.append(("Preinstalled perks", ", ".join(summary.perks) if summary.perks else "None"))
    rows.append(("Inherent bonuses", f"{summary.bonuses} across {summary.bonus_levels} level(s)" if summary.bonuses else "None"))
    if summary.price is not None:
        rows.append(("Base price", f"{summary.price:,} {summary.price_currency}".strip()))
    if summary.companions:
        rows.append(("Companion rules", f"{summary.companions} .cdpatch recipe(s)"))
    return tuple(rows)


def stat_ranges(columns: Sequence[str], values: Mapping[Tuple[int, int], Optional[int]], levels: int,
                stat_columns: Sequence[int]) -> Tuple[Tuple[str, int, int], ...]:
    """``(column label, lowest, highest)`` over the ladder for each stat column."""

    out = []
    for column in stat_columns:
        present = [values.get((level, column)) for level in range(levels)]
        present = [value for value in present if value is not None]
        if present and 0 <= column < len(columns):
            out.append((columns[column], min(present), max(present)))
    return tuple(out)


# ---------------------------------------------------------------------- lazy loading

IDLE, PENDING, LOADING, READY, FAILED, CANCELLED = "idle", "pending", "loading", "ready", "failed", "cancelled"


@dataclass
class AuthoringIndexQueue:
    """Which authoring indexes a step wants, and the order they load in, one at a time.

    The controller has a single task lane; the queue only decides what to start next.
    ``reset`` drops everything for a new snapshot; ``withdraw`` forgets wants that no
    visible page has any more, and reports a load to cancel when it was one of them.
    """

    states: Dict[str, str] = field(default_factory=dict)
    messages: Dict[str, str] = field(default_factory=dict)
    order: List[str] = field(default_factory=list)
    wanted: List[str] = field(default_factory=list)

    def want(self, kinds: Iterable[str]) -> None:
        for kind in kinds:
            if kind not in self.wanted:
                self.wanted.append(kind)
            if self.states.get(kind, IDLE) in (IDLE, CANCELLED):
                self.states[kind] = PENDING
                if kind not in self.order:
                    self.order.append(kind)

    def withdraw(self, keep: Iterable[str]) -> Optional[str]:
        """Forget wants outside ``keep``; returns a loading kind that should be cancelled."""

        keep = set(keep)
        self.wanted = [kind for kind in self.wanted if kind in keep]
        cancel = None
        for kind in list(self.order):
            if kind in keep:
                continue
            if self.states.get(kind) == PENDING:
                self.states[kind] = IDLE
                self.order.remove(kind)
            elif self.states.get(kind) == LOADING:
                cancel = kind
        return cancel

    def next(self) -> Optional[str]:
        if any(state == LOADING for state in self.states.values()):
            return None
        for kind in self.order:
            if self.states.get(kind) == PENDING:
                return kind
        return None

    def started(self, kind: str) -> None:
        self.states[kind] = LOADING

    def finished(self, kind: str) -> None:
        self.states[kind] = READY
        self._done(kind)

    def failed(self, kind: str, message: str) -> None:
        self.states[kind] = FAILED
        self.messages[kind] = str(message or "")
        self._done(kind)

    def lane_idle(self) -> Optional[str]:
        """The lane went idle: a kind still LOADING was cancelled. Requeue it if wanted."""

        for kind, state in list(self.states.items()):
            if state == LOADING:
                self.states[kind] = PENDING if kind in self.wanted else CANCELLED
                if kind not in self.wanted:
                    self._done(kind)
                return kind
        return None

    def retry(self, kind: str) -> None:
        if self.states.get(kind) in (FAILED, CANCELLED, IDLE):
            self.states[kind] = IDLE
            self.want((kind,))

    def reset(self) -> None:
        """A new snapshot: every index must load again; keep what is wanted."""

        wanted = list(self.wanted)
        self.states.clear()
        self.messages.clear()
        self.order.clear()
        self.wanted.clear()
        self.want(wanted)

    def state(self, kind: str) -> str:
        return self.states.get(kind, IDLE)

    def _done(self, kind: str) -> None:
        if kind in self.order:
            self.order.remove(kind)


__all__ = [
    "AuthoringIndexQueue",
    "CANCELLED",
    "FAILED",
    "IDLE",
    "ItemSummary",
    "LOADING",
    "PENDING",
    "PERK_KINDS",
    "READY",
    "filter_perks",
    "perk_kind",
    "stat_ranges",
    "summary_lines",
]
