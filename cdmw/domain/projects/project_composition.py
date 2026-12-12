"""The staged unified build of a `.cdmwproj`: merge what can be merged, block the rest.

Every enabled component's stage hands in a `StagedOutput`: the finished game files it
writes (`{game path: bytes}`) and any DMM V3 operations. `compose` then decides each game
path once:

1. **One writer**: its bytes are used.
2. **Identical bytes** from several components: kept once.
3. **Structured, mergeable files** (tables `.pabgb`/`.pabgh` and `.staticinfobody`/
   `.staticinfoheader` as pairs, `.paloc`, `.pappt`, `meta/0.pathc`,
   `ui/xml/texture/cd_item_icon.xml`, the bone offset table, `.pab` skeletons): every
   writer's change is applied in stage order to the shipped file with
   `overlay_merge.merge_overlay_files`; two components changing the same record stop the
   build with that record named.
4. **Everything else** (`.pac`, `.dds`, `.prefab`, `.paac`, ...): two different payloads
   block the build until one component is disabled or the project names a **priority
   winner** for the path. A winner also settles a structured file whose merge failed.

DMM operations from every component are joined per table, an identical intent kept once.
Pure: shipped files come in through `read_vanilla(path) -> bytes | None`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional, Sequence

from cdmw.domain.projects.project_schema import game_path

SINGLE = "single"
KEPT_ONCE = "kept_once"
MERGED = "merged"
WINNER = "winner"
BLOCKED = "blocked"
OUTCOME_LABELS = {SINGLE: "one component", KEPT_ONCE: "kept once", MERGED: "merged",
                  WINNER: "priority winner", BLOCKED: "blocked"}

_TABLE_PAIRS = ((".pabgb", ".pabgh"), (".staticinfobody", ".staticinfoheader"))
_MERGEABLE_SUFFIXES = (".pabgb", ".pabgh", ".staticinfobody", ".staticinfoheader", ".paloc", ".pappt", ".pab")
_MERGEABLE_PATHS = ("meta/0.pathc", "ui/xml/texture/cd_item_icon.xml",
                    "character/descriptors/boneoffset/boneoffsetsample.xml")

ReadVanilla = Callable[[str], Optional[bytes]]


@dataclass(frozen=True, slots=True)
class StagedOutput:
    """What one stage of one or more components writes."""

    #: The project components whose work this is (a merged recipe stage can have several).
    owners: tuple[str, ...]
    title: str
    stage: str
    files: Mapping[str, bytes] = field(default_factory=dict)
    #: DMM V3 targets: `{"file": <table>, "intents": [...]}`.
    operations: tuple[Mapping[str, object], ...] = ()
    notes: tuple[str, ...] = ()
    requires_dlc: bool = False


@dataclass(frozen=True, slots=True)
class PathDecision:
    path: str
    outcome: str
    owners: tuple[str, ...]
    winner: str = ""
    detail: str = ""

    @property
    def label(self) -> str:
        return OUTCOME_LABELS.get(self.outcome, self.outcome)


@dataclass(frozen=True, slots=True)
class CompositionPlan:
    files: Mapping[str, bytes]
    operations: tuple[Mapping[str, object], ...]
    decisions: tuple[PathDecision, ...]
    notes: tuple[str, ...] = ()

    @property
    def blockers(self) -> tuple[PathDecision, ...]:
        return tuple(item for item in self.decisions if item.outcome == BLOCKED)

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    def problems(self) -> tuple[str, ...]:
        return tuple(item.detail for item in self.blockers)

    def counts(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for item in self.decisions:
            found[item.outcome] = found.get(item.outcome, 0) + 1
        return found


def is_mergeable(path: str) -> bool:
    """Whether CDMW composes two changes to this game file record by record."""

    key = game_path(path)
    return key in _MERGEABLE_PATHS or key.endswith(_MERGEABLE_SUFFIXES)


def decision_target_path(path: str) -> str:
    """Normalize a CompositionPlan ``PathDecision.path`` back to a ``priority_winners`` key."""

    text = str(path or "").strip()
    if text.endswith(" (+ header)"):
        text = text[: -len(" (+ header)")]
    return game_path(text)


def file_group(path: str) -> tuple[str, ...]:
    """The files that are composed together: a table's body and header, else the file alone."""

    for body, head in _TABLE_PAIRS:
        for suffix in (body, head):
            if path.endswith(suffix):
                stem = path[:-len(suffix)]
                return stem + body, stem + head
    return (path,)


def _label(owners: Sequence[str], titles: Mapping[str, str]) -> str:
    return ", ".join(titles.get(owner, owner) for owner in owners)


def _merge_group(group: tuple[str, ...], writers: list[tuple[StagedOutput, dict[str, bytes]]],
                 read_vanilla: ReadVanilla, merge) -> tuple[Optional[dict[str, bytes]], str]:
    """The group's files with every writer's change applied in order, or (None, why)."""

    from cdmw.domain.archives.overlay_merge import OverlayConflict

    before = {}
    for path in group:
        data = read_vanilla(path)
        if data is None:
            return None, f"{path} is not a shipped game file, so the changes cannot be merged."
        before[path] = bytes(data)
    current = dict(before)
    for output, files in writers:
        # A writer that ships only one half of a table pair leaves the other half shipped.
        after = {path: files[path] if path in files else before[path] for path in group}
        try:
            merged = merge(before, after, current)
        except (OverlayConflict, ValueError) as exc:
            return None, f"{output.title}: {exc}"
        current = {path: bytes(merged[path]) for path in group}
    return current, ""


def compose(outputs: Sequence[StagedOutput], *, read_vanilla: ReadVanilla,
            priority_winners: Mapping[str, str] = None, titles: Mapping[str, str] = None,
            stock_starts: Optional[Mapping[int, int]] = None,
            merge: Optional[Callable] = None) -> CompositionPlan:
    """Decide every game path the outputs write (see the module docstring). `outputs` are in
    stage order; `titles` names components in explanations."""

    from cdmw.domain.archives.overlay_merge import merge_overlay_files

    merge = merge or merge_overlay_files
    winners = {game_path(path): owner for path, owner in (priority_winners or {}).items()}
    titles = dict(titles or {})
    for output in outputs:
        for owner in output.owners:
            titles.setdefault(owner, output.title if len(output.owners) == 1 else owner)
    normalized: list[tuple[StagedOutput, dict[str, bytes]]] = [
        (output, {game_path(path): bytes(data) for path, data in output.files.items()}) for output in outputs]
    groups: dict[tuple[str, ...], None] = {}
    for _output, files in normalized:
        for path in files:
            groups.setdefault(file_group(path), None)
    result: dict[str, bytes] = {}
    decisions: list[PathDecision] = []
    for group in sorted(groups):
        writers = [(output, files) for output, files in normalized if any(path in files for path in group)]
        owners = tuple(owner for output, _files in writers for owner in output.owners)
        label = group[0] if len(group) == 1 else f"{group[0]} (+ header)"
        if len(writers) == 1:
            files = writers[0][1]
            result.update({path: files[path] for path in group if path in files})
            decisions.append(PathDecision(label, SINGLE, owners))
            continue
        payloads = {path: {files[path] for _output, files in writers if path in files} for path in group}
        same_set = len({tuple(path in files for path in group) for _output, files in writers}) == 1
        if same_set and all(len(values) <= 1 for values in payloads.values()):
            files = writers[0][1]
            result.update({path: files[path] for path in group if path in files})
            decisions.append(PathDecision(label, KEPT_ONCE, owners,
                                          detail=f"{_label(owners, titles)} write identical bytes."))
            continue
        winner = next((winners[path] for path in group if path in winners and winners[path] in owners), "")
        why = ""
        if all(is_mergeable(path) for path in group):
            merged, why = _merge_group(group, writers, read_vanilla, merge)
            if merged is not None:
                result.update({path: data for path, data in merged.items()
                               if any(path in files for _output, files in writers)})
                decisions.append(PathDecision(label, MERGED, owners,
                                              detail=f"Changes of {_label(owners, titles)} merged."))
                continue
        if winner:
            chosen = next(files for output, files in writers if winner in output.owners)
            result.update({path: chosen[path] for path in group if path in chosen})
            losers = tuple(owner for owner in owners if owner != winner)
            decisions.append(PathDecision(label, WINNER, owners, winner,
                                          f"{titles.get(winner, winner)} wins over {_label(losers, titles)}."
                                          + (f" ({why})" if why else "")))
            continue
        if why:
            detail = (f"{label}: the changes of {_label(owners, titles)} cannot be merged. {why} "
                      "Disable one component or choose a priority winner.")
        else:
            detail = (f"{label}: {_label(owners, titles)} write different bytes to this file. "
                      "Disable one component or choose a priority winner.")
        decisions.append(PathDecision(label, BLOCKED, owners, detail=detail))
    operations = _join_operations(outputs, stock_starts or {}, decisions, titles)
    notes = tuple(dict.fromkeys(note for output in outputs for note in output.notes))
    return CompositionPlan(dict(sorted(result.items())), operations, tuple(decisions), notes)


def _join_operations(outputs: Sequence[StagedOutput], stock_starts: Mapping[int, int],
                     decisions: list[PathDecision], titles: Mapping[str, str]) -> tuple[Mapping[str, object], ...]:
    joined: dict[str, list] = {}
    shop_owners = []
    for output in outputs:
        for target in output.operations:
            name = str(target.get("file") or "")
            if not name:
                continue
            intents = joined.setdefault(name, [])
            if name == "storeinfo.pabgb":
                shop_owners.extend(output.owners)
            intents.extend(intent for intent in target.get("intents") or () if intent not in intents)
    # Deduplicate the original intents before allocating. StockData.raw_d is
    # the stock index. Its nested DropInfoData.raw_d is unrelated item data.
    used: dict[int, set[int]] = {}
    next_slot = dict(stock_starts)
    shops = joined.get("storeinfo.pabgb", [])
    for position, intent in enumerate(shops):
        if not isinstance(intent, Mapping) or intent.get("op") != "array_append" or intent.get("field") != "stock_data_list":
            continue
        shop, value = intent.get("key"), intent.get("new")
        requested = value.get("raw_d") if isinstance(value, Mapping) else None
        slot = None
        if type(shop) is int and type(requested) is int and requested >= 0:
            taken = used.setdefault(shop, set())
            slot = requested
            if slot in taken or slot < stock_starts.get(shop, 0):
                slot = next_slot.get(shop, 0)
        if slot is None or slot > 0xFFFFFFFF:
            owners = tuple(dict.fromkeys(shop_owners))
            decisions.append(PathDecision(
                "storeinfo.pabgb", BLOCKED, owners,
                detail=f"Shop {shop} has no valid stock index for the additions from {_label(owners, titles)}.",
            ))
            continue
        if slot != requested:
            shops[position] = dict(intent, new=dict(value, raw_d=slot))
        used[shop].add(slot)
        next_slot[shop] = max(next_slot.get(shop, 0), slot + 1)
    return tuple({"file": name, "intents": intents} for name, intents in sorted(joined.items()) if intents)


__all__ = [
    "BLOCKED", "KEPT_ONCE", "MERGED", "OUTCOME_LABELS", "SINGLE", "WINNER", "CompositionPlan", "PathDecision",
    "StagedOutput", "compose", "decision_target_path", "file_group", "is_mergeable",
]
