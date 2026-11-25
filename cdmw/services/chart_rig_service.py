"""All Characters / Bosses & NPCs: every action chart, with the skeleton its moves play on.

A chart names clips and blend spaces, not a skeleton, so the skeleton is resolved by two
rules, in order (measured 2026-11-25 on the 558 shipped charts and 269 `.pab` files):

1. `_skeletonFileName` of a `.motionblending` the chart names (139 charts);
2. the rig folder of the chart's clips (`character/motion/<group>/<rig>/...`), matched to a
   `.pab` whose stem is the rig's code (`1_phm` -> `phm_01.pab`; 419 charts).

Together they resolve 444 charts; the other 114 (branch-set and selector charts without
clips, and rigs such as `7_pdm` whose `.pab` has another name) show "no skeleton" and play
nothing in 3D. Playable characters (Kliff `1_phm`, Damiane `2_phw`) keep Carry & Fit; every
other rig opens skeleton-only.

Which characters load a chart comes from the game's own package table,
`characteractionpackagedescription.paacdesc` (checked 2026-11-25): each `Player_*` package
names a main chart and its slot charts. Oongka has no chart folder of his own under `1_pc`;
`Player_Oongka` loads Kliff's `1_phm` upper charts and the `2_phw` rapier and pistol charts,
like `Player_Yahn`, `Player_Nairah` and `Player_Witch`, and there is no `Player_Oongka_Lower`.
His rig, `14_ptm`, plays in the troll NPC charts (`2_mon/ntm_*`, `common_troll_*`). Each
entry lists the characters whose package loads the chart directly (`characters`).

Reads archives: build the catalogue on a worker.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.action_chart_binary import ANIMATION_TABLE, BLEND_TABLE, ActionChart, ActionChartError

#: Chart folders (under actionchart/bin__/<upper|lower>action/) of the playable characters.
PLAYABLE_FOLDERS = {"1_pc/1_phm": "Kliff", "1_pc/2_phw": "Damiane"}
PLAYABLE_RIGS = {"1_phm": "Kliff", "2_phw": "Damiane", "14_ptm": "Oongka"}
NO_SKELETON = "No skeleton: this chart names no blend space with a skeleton and no clip folder with a matching .pab."


@dataclass(frozen=True, slots=True)
class ChartCatalogEntry:
    path: str
    label: str
    group: str
    skeleton: str
    rule: str  # "blend", "clips" or ""
    playable: str  # the playable character's name, or ""
    #: Characters whose `Player_*` package loads this chart as its main or a slot chart.
    characters: tuple[str, ...] = ()

    @property
    def has_skeleton(self) -> bool:
        return bool(self.skeleton)


def _blend_path(value: str) -> str:
    key = value.replace("\\", "/").strip("/").lower()
    return key if key.startswith("character/") else "character/binary/motionblending/" + key


def rig_folders(chart: ActionChart) -> list[str]:
    """The clips' rig folders, most used first (`1_phm`, `m0004_dragon`, ...)."""

    counts: dict[str, int] = {}
    for clip in chart.tables[ANIMATION_TABLE].values:
        parts = clip.replace("\\", "/").lower().split("/")
        if parts and parts[0] == "character":
            parts = parts[2:]
        if len(parts) >= 3:
            counts[parts[1]] = counts.get(parts[1], 0) + 1
    return sorted(counts, key=lambda folder: -counts[folder])


def resolve_skeleton(chart: ActionChart, pab_paths: Sequence[str],
                     blend_skeleton: Callable[[str], str]) -> tuple[str, str]:
    """(skeleton path, rule) for ``chart``; ("", "") when neither rule finds one.

    ``blend_skeleton(path)`` returns a blend space's `_skeletonFileName` ("" when unknown).
    """

    pabs = {path.lower() for path in pab_paths}
    by_stem: dict[str, str] = {}
    for path in sorted(pabs):
        by_stem.setdefault(PurePosixPath(path).stem, path)
    for value in chart.tables[BLEND_TABLE].values:
        skeleton = (blend_skeleton(_blend_path(value)) or "").replace("\\", "/").strip("/").lower()
        if not skeleton:
            continue
        if skeleton in pabs:
            return skeleton, "blend"
        stem = PurePosixPath(skeleton).stem
        if stem in by_stem:
            return by_stem[stem], "blend"
    for folder in rig_folders(chart)[:3]:
        code = folder.split("_", 1)[-1]
        for stem, path in by_stem.items():
            if stem == code or stem.startswith(code + "_") or stem.startswith(folder):
                return path, "clips"
    return "", ""


def chart_group(path: str) -> str:
    parts = path.replace("\\", "/").lower().split("/")
    return "/".join(parts[3:5]) if len(parts) > 4 and parts[0] == "actionchart" else ""


def package_character(package: str) -> str:
    """The character a `Player_*` package belongs to (`Player_Kliff_Lower` -> Kliff), else "".

    The table names packages, not people. `Player_PHW` (player human woman) is taken to be
    Damiane's because it lists the `2_phw` rapier and pistol charts first; that is an inference,
    since no character table row naming the package was read. The other names are the package's
    own."""

    if not package.startswith("Player_"):
        return ""
    base = package[len("Player_"):].removesuffix("_Lower")
    return {"PHW": "Damiane"}.get(base, base)


def chart_characters(rows: Iterable[object]) -> dict[str, tuple[str, ...]]:
    """Lower-case chart path -> characters whose package names it (`CharacterChartRow`s)."""

    found: dict[str, list[str]] = {}
    for row in rows:
        who = package_character(getattr(row, "package", ""))
        if who:
            names = found.setdefault(row.archive_path.lower(), [])
            if who not in names:
                names.append(who)
    return {path: tuple(names) for path, names in found.items()}


def chart_catalog(
    charts: Mapping[str, ActionChart],
    pab_paths: Sequence[str],
    blend_skeleton: Callable[[str], str],
    characters: Optional[Mapping[str, Sequence[str]]] = None,
) -> tuple[ChartCatalogEntry, ...]:
    """Every chart with its resolved skeleton, playable characters' charts first."""

    entries = []
    for path, chart in charts.items():
        group = chart_group(path)
        skeleton, rule = resolve_skeleton(chart, pab_paths, blend_skeleton)
        playable = PLAYABLE_FOLDERS.get(group, "")
        label = PurePosixPath(path).name.removesuffix(".paac")
        who = tuple((characters or {}).get(path.lower(), ()))
        entries.append(ChartCatalogEntry(path, label, group, skeleton, rule, playable, who))
    entries.sort(key=lambda entry: (not entry.playable, entry.group, entry.label))
    return tuple(entries)


def read_chart_catalog(index, read: Callable[[object], bytes]) -> tuple[ChartCatalogEntry, ...]:
    """The catalogue for the game behind a `ChartArchiveIndex` (reads every chart and blend space)."""

    from cdmw.core.prefab_binary import decode_prefab_binary
    from cdmw.services.action_chart_edit_service import is_editable_action_chart_path, load_editable_chart

    charts = {}
    for path in index.paths_by_extension.get(".paac", ()):
        if not is_editable_action_chart_path(path):
            continue
        entry = index.entry_for_path(path)
        if entry is None:
            continue
        try:
            charts[path] = load_editable_chart(read(entry), path)
        except (ActionChartError, OSError, ValueError):
            continue
    skeletons: dict[str, str] = {}

    def blend_skeleton(path: str) -> str:
        if path not in skeletons:
            entry = index.entry_for_path(path)
            value = ""
            if entry is not None:
                try:
                    doc = decode_prefab_binary(read(entry))
                    value = dict((k, v.text) for k, v in doc.root_values).get("_skeletonFileName", "")
                except Exception:  # noqa: BLE001 - a blend space that does not read names no skeleton
                    value = ""
            skeletons[path] = value
        return skeletons[path]

    from cdmw.services.action_chart_edit_service import character_rows_from_index

    try:
        users = chart_characters(character_rows_from_index(index, read))
    except (ActionChartError, OSError, ValueError):
        users = {}  # no package table: entries name no characters
    pabs = tuple(index.paths_by_extension.get(".pab", ()))
    return chart_catalog(charts, pabs, blend_skeleton, users)


__all__ = [
    "ChartCatalogEntry",
    "NO_SKELETON",
    "PLAYABLE_FOLDERS",
    "chart_characters",
    "package_character",
    "PLAYABLE_RIGS",
    "chart_catalog",
    "chart_group",
    "read_chart_catalog",
    "resolve_skeleton",
    "rig_folders",
]
