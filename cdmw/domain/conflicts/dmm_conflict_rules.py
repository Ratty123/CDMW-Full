"""Pure rules of the DMM Conflict Inspector (plan `#6` D4) and its shareable report.

**Layer 1** (`resolve_path`, `layer1`): every game path two or more mods (or a project
dry-run) write. The winner is the source DMM's `manifest.tsv` serves when the loadout is
mounted (`basis = "manifest"`); otherwise it is *predicted* from DMM's load order, the
later entry winning (`basis = "predicted"`). Files DMM merges itself
(`bin64/dmm/files/`) have no single winner. Identical bytes are reported as such.

**Sibling mistakes** (`sibling_mistakes`): two or more variants of one package that say
"pick one" (or similar) enabled together.

**Layer 2 classifiers**: companion sets split across mods (`.pac` / `.pac_xml` / `.dds`),
global singleton files, DLC-layer shadowing by full-copy tables and descriptors, sound
bank and voice-language notices, and `.cdpatch` multi-mod merge handoffs. The record-level
merge check itself runs in the service, which has the bytes.

**Report** (`anonymize`, `sanitize`, `report_markdown`): every machine path becomes a
placeholder (`<GAME_ROOT>`, `<DMM_ROOT>`, `<PROJECT_ROOT>`, `<HOME>`, `<LOCAL_PATH>`) and
the user name `<USER>`, so a report can be posted in a bug thread.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Iterable, Mapping, Optional, Sequence

ORIGIN_MOD = "mod"
ORIGIN_PROJECT = "project"
BASIS_MANIFEST = "manifest"
BASIS_PREDICTED = "predicted"

KIND_SHADOWED = "shadowed"
KIND_IDENTICAL = "identical"
KIND_DMM_MERGED = "dmm_merged"
KIND_DISABLED = "disabled_only"

SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"

HANDOFF_MOD_MERGE = "mod_merge"
HANDOFF_CSS_MERGE = "css_merge"
HANDOFF_MESH_EDITOR = "mesh_editor"
HANDOFF_PROJECT_PRIORITY = "project_priority"
HANDOFF_CDPATCH_MERGE = "cdpatch_merge"
HANDOFF_SHIP_MERGE = "ship_recipe_merge"
HANDOFF_DMM_ORDER = "dmm_order"

_TABLE_SUFFIXES = (".pabgb", ".pabgh", ".staticinfobody", ".staticinfoheader")
_DESCRIPTOR_SUFFIXES = (".xml", ".pac_xml", ".prefabdata_xml")
_SINGLETONS = re.compile(r"(?:^|/)(?:partshrinkdesc\.xml|[^/]*\.sockets\.xml|phm_description_[^/]*\.xml)$")
_EXCLUSIVE = re.compile(r"pick\s*(?:only\s*)?one|choose\s*(?:only\s*)?one|select\s*(?:only\s*)?one|only\s*one\b"
                        r"|\bone\s+of\b", re.IGNORECASE)
_LOD_SUFFIX = re.compile(r"(?:_lod\d+|_\d+)$")


@dataclass(frozen=True, slots=True)
class Claim:
    """One mod's (or a dry-run project's) copy of one game path."""

    mod: str
    name: str
    #: Where the copy is; opaque here, anonymized in reports.
    source: str
    #: Position in DMM's load order (later wins when predicting); a dry-run project is last.
    order: int
    enabled: bool = True
    origin: str = ORIGIN_MOD
    digest: str = ""
    size: int = -1


@dataclass(frozen=True, slots=True)
class PathConflict:
    path: str
    winner: Optional[Claim]
    losers: tuple[Claim, ...]
    basis: str
    merged_by_dmm: bool = False
    identical: bool = False

    @property
    def kind(self) -> str:
        if self.merged_by_dmm:
            return KIND_DMM_MERGED
        if self.identical:
            return KIND_IDENTICAL
        if self.winner is not None and not any(item.enabled for item in self.losers):
            return KIND_DISABLED
        return KIND_SHADOWED

    @property
    def mods(self) -> tuple[str, ...]:
        found = ([self.winner.mod] if self.winner is not None else []) + [item.mod for item in self.losers]
        return tuple(dict.fromkeys(found))

    @property
    def category(self) -> str:
        return path_category(self.path)


def path_category(path: str) -> str:
    """What kind of game file a path is, for grouping and the semantic pass."""

    key = str(path).lower()
    if _SINGLETONS.search(key):
        return "singleton"
    if key.endswith(_TABLE_SUFFIXES):
        return "table"
    if key.endswith(".paloc"):
        return "strings"
    if key.endswith(".pappt"):
        return "part_table"
    if key == "ui/xml/texture/cd_item_icon.xml":
        return "icons"
    if key.endswith("boneoffsetsample.xml"):
        return "bones"
    if key.endswith(".css"):
        return "css"
    if key.endswith(".pac") or key.endswith(".pam") or key.endswith(".pamlod"):
        return "mesh"
    if key.endswith(".pac_xml"):
        return "material"
    if key.endswith(".dds"):
        return "texture"
    if key.endswith(".bnk"):
        return "audio_bank"
    if key.endswith(".wem"):
        return "audio_media"
    if key.endswith(_DESCRIPTOR_SUFFIXES):
        return "descriptor"
    return "other"


def resolve_path(path: str, claims: Sequence[Claim], *, manifest_source: Optional[str] = None,
                 merged_by_dmm: bool = False) -> Optional[PathConflict]:
    """The winner and losers of one path, or None when only one copy competes."""

    claims = tuple(claims)
    if len(claims) < 2 and not (merged_by_dmm and claims):
        return None
    if merged_by_dmm:
        return PathConflict(path, None, tuple(sorted(claims, key=lambda item: item.order)), BASIS_MANIFEST, True)
    winner = None
    basis = BASIS_PREDICTED
    if manifest_source:
        wanted = str(manifest_source).replace("\\", "/").casefold()
        winner = next((item for item in claims if item.enabled
                       and str(item.source).replace("\\", "/").casefold() == wanted), None)
        if winner is not None:
            basis = BASIS_MANIFEST
    enabled = [item for item in claims if item.enabled]
    projects = [item for item in enabled if item.origin == ORIGIN_PROJECT]
    if projects:
        # A dry-run predicts what sending the project adds on top of the mounted loadout.
        winner, basis = max(projects, key=lambda item: item.order), BASIS_PREDICTED
    if winner is None:
        if not enabled:
            return None
        winner = max(enabled, key=lambda item: item.order)
    losers = tuple(sorted((item for item in claims if item is not winner), key=lambda item: -item.order))
    if not any(item.enabled for item in losers) and len(enabled) < 2 and not losers:
        return None
    digests = {item.digest for item in claims}
    identical = len(digests) == 1 and "" not in digests
    return PathConflict(path, winner, losers, basis, False, identical)


def layer1(claims_by_path: Mapping[str, Sequence[Claim]], *, manifest_sources: Mapping[str, str] = None,
           merged_paths: Iterable[str] = ()) -> tuple[PathConflict, ...]:
    """Every path with competing copies, sorted by path."""

    manifest_sources = manifest_sources or {}
    merged = {str(path).lower() for path in merged_paths}
    found = []
    for path in sorted(claims_by_path):
        conflict = resolve_path(path, claims_by_path[path], manifest_source=manifest_sources.get(path),
                                merged_by_dmm=path in merged)
        if conflict is not None:
            found.append(conflict)
    return tuple(found)


# --------------------------------------------------------------------------- sibling mistakes


@dataclass(frozen=True, slots=True)
class SiblingWarning:
    package: str
    members: tuple[str, ...]
    reason: str

    def guidance(self) -> tuple[str, ...]:
        return (f"In DMM, open the package \"{self.package}\".",
                f"Keep one of: {', '.join(self.members)}; disable the others.",
                "Mount again in DMM.")


def sibling_mistakes(enabled_entries: Sequence[str], *, colliding: Iterable[tuple[str, str]] = ()
                     ) -> tuple[SiblingWarning, ...]:
    """Variants of one package enabled together that their names say to pick one of.

    `colliding` (pairs of enabled entries that write the same path with different bytes)
    also flags siblings of one package as likely alternatives."""

    groups: dict[str, list[str]] = {}
    for entry in enabled_entries:
        text = str(entry or "").replace("\\", "/").strip("/")
        if "/" not in text:
            continue
        package, member = text.split("/", 1)
        groups.setdefault(package, []).append(member)
    warnings = []
    for package, members in sorted(groups.items()):
        marked = sorted({member for member in members if _EXCLUSIVE.search(member)})
        if len(marked) >= 2:
            warnings.append(SiblingWarning(package, tuple(marked),
                                           "Their names say to pick one, but several are enabled."))
    flagged = {warning.package for warning in warnings}
    pairs: dict[str, set[str]] = {}
    for first, second in colliding:
        a, b = str(first).replace("\\", "/"), str(second).replace("\\", "/")
        if "/" in a and "/" in b and a.split("/", 1)[0] == b.split("/", 1)[0]:
            package = a.split("/", 1)[0]
            pairs.setdefault(package, set()).update((a.split("/", 1)[1], b.split("/", 1)[1]))
    for package, members in sorted(pairs.items()):
        if package not in flagged:
            warnings.append(SiblingWarning(package, tuple(sorted(members)),
                                           "Variants of one package replace the same files differently; they are "
                                           "probably alternatives."))
    return tuple(warnings)


# --------------------------------------------------------------------------- layer 2


@dataclass(frozen=True, slots=True)
class SemanticFinding:
    path: str
    kind: str
    severity: str
    message: str
    mods: tuple[str, ...] = ()
    handoff: str = ""


def material_sidecar_path(mesh_path: str) -> str:
    """Where the game keeps a skinned mesh's material sidecar (`/model/` -> `/modelproperty/`)."""

    path = str(mesh_path).replace("\\", "/").strip("/").lower()
    return path.replace("/model/", "/modelproperty/", 1) + "_xml"


def companion_splits(winners: Mapping[str, str]) -> tuple[SemanticFinding, ...]:
    """A mesh one mod serves with its material sidecar or textures served by another."""

    findings = []
    textures: dict[str, list[tuple[str, str]]] = {}
    for path, mod in winners.items():
        if path.endswith(".dds"):
            folder, _sep, name = path.rpartition("/")
            textures.setdefault(folder, []).append((PurePosixPath(name).stem, mod))
    for path, mod in sorted(winners.items()):
        if not path.endswith(".pac"):
            continue
        sidecar = material_sidecar_path(path)
        other = winners.get(sidecar)
        if other is not None and other != mod:
            findings.append(SemanticFinding(path, "companion_split", SEVERITY_WARNING,
                                            f"{mod} serves the mesh but {other} serves its material sidecar "
                                            f"{sidecar}; the mesh may draw with the wrong materials.",
                                            (mod, other), HANDOFF_MESH_EDITOR))
        folder, _sep, name = path.rpartition("/")
        stem = _LOD_SUFFIX.sub("", PurePosixPath(name).stem)
        texture_folder = folder.replace("/model/", "/texture/", 1)
        for candidate in (folder, texture_folder):
            for texture_stem, owner in textures.get(candidate, ()):
                if owner != mod and stem and texture_stem.startswith(stem):
                    findings.append(SemanticFinding(path, "companion_split", SEVERITY_WARNING,
                                                    f"{mod} serves the mesh but {owner} serves its texture "
                                                    f"{candidate}/{texture_stem}.dds.", (mod, owner),
                                                    HANDOFF_MESH_EDITOR))
                    break
    return tuple(findings)


def singleton_contention(conflicts: Sequence[PathConflict]) -> tuple[SemanticFinding, ...]:
    findings = []
    for conflict in conflicts:
        if conflict.category == "singleton" and conflict.kind == KIND_SHADOWED:
            findings.append(SemanticFinding(
                conflict.path, "singleton", SEVERITY_WARNING,
                "The game reads one copy of this file for every character; only "
                f"{conflict.winner.name}'s copy is used, so {', '.join(item.name for item in conflict.losers)} lose "
                "their changes to it.", conflict.mods, HANDOFF_MOD_MERGE))
    return tuple(findings)


def dlc_shadowing(mod_paths: Mapping[str, Iterable[str]], dlc_paths: Iterable[str]) -> tuple[SemanticFinding, ...]:
    """Full copies of tables and descriptors the DLC layer updates or extends."""

    dlc = {str(path).lower() for path in dlc_paths}
    findings = []
    for mod, paths in sorted(mod_paths.items()):
        for path in sorted(paths):
            key = str(path).lower()
            if key in dlc and (path_category(key) in ("table", "strings", "part_table", "descriptor", "icons")):
                findings.append(SemanticFinding(
                    key, "dlc_shadowing", SEVERITY_WARNING,
                    f"{mod} ships a full copy of a file the DLC updates; the DLC's rows or entries may be lost. "
                    "A delta (DMM operations or a .cdpatch recipe) keeps them.", (mod,), HANDOFF_CDPATCH_MERGE
                    if path_category(key) == "table" else HANDOFF_MOD_MERGE))
    return tuple(findings)


def audio_findings(conflicts: Sequence[PathConflict], mod_paths: Mapping[str, Iterable[str]],
                   selected_language: Optional[str]) -> tuple[SemanticFinding, ...]:
    from cdmw.domain.audio.audio_edit import path_language
    from cdmw.domain.audio.voiceover_matching import dmm_language_advisory

    findings = []
    for conflict in conflicts:
        if conflict.category == "audio_bank" and conflict.kind == KIND_SHADOWED:
            findings.append(SemanticFinding(conflict.path, "audio_bank", SEVERITY_WARNING,
                                            "Sound banks are replaced whole; only one mod's bank plays. Rebuild the "
                                            "edits together in Audio & Voiceover.", conflict.mods, HANDOFF_MOD_MERGE))
        elif conflict.category == "audio_media" and conflict.kind == KIND_SHADOWED:
            findings.append(SemanticFinding(conflict.path, "audio_media", SEVERITY_INFO,
                                            f"Only {conflict.winner.name}'s sound plays here.", conflict.mods))
    if selected_language is not None:
        for mod, paths in sorted(mod_paths.items()):
            languages = {path_language(str(path)) for path in paths if str(path).lower().endswith((".wem", ".bnk"))}
            notice = dmm_language_advisory([item for item in languages if item], selected_language)
            if notice:
                findings.append(SemanticFinding("", "audio_language", SEVERITY_WARNING, f"{mod}: {notice}", (mod,),
                                                HANDOFF_DMM_ORDER))
    return tuple(findings)


def cdpatch_handoffs(conflicts: Sequence[PathConflict], recipe_mods: Iterable[str]) -> tuple[SemanticFinding, ...]:
    """Table conflicts between mods that carry `.cdpatch` recipes: merge the recipes instead."""

    carriers = set(recipe_mods)
    findings = []
    for conflict in conflicts:
        if conflict.category != "table" or conflict.kind != KIND_SHADOWED:
            continue
        mods = [mod for mod in conflict.mods if mod in carriers]
        if len(mods) >= 2:
            findings.append(SemanticFinding(conflict.path, "cdpatch_merge", SEVERITY_INFO,
                                            "These mods carry table recipes; CDMW can merge the recipes into one "
                                            "compatibility mod.", tuple(mods), HANDOFF_CDPATCH_MERGE))
    return tuple(findings)


def ship_recipe_handoffs(conflicts: Sequence[PathConflict], ship_mods: Iterable[str]) -> tuple[SemanticFinding, ...]:
    """Collisions between CDMW ship-part mods (#8a): their `ship_recipe`s merge into one mod instead.

    Two ship mods copy whole DLC tables (`iteminfo.dlc_01`, `gimmickinfo.dlc_01`) and may
    edit the same material file; the recipes say exactly what each changes, so CDMW can
    build one mod holding both unless they set one value differently.
    """

    carriers = set(ship_mods)
    findings = []
    for conflict in conflicts:
        if conflict.kind != KIND_SHADOWED:
            continue
        mods = [mod for mod in conflict.mods if mod in carriers]
        if len(mods) >= 2:
            findings.append(SemanticFinding(conflict.path, "ship_recipe_merge", SEVERITY_INFO,
                                            "These ship-part mods carry recipes; CDMW can merge the recipes into one "
                                            "ship-part mod.", tuple(mods), HANDOFF_SHIP_MERGE))
    return tuple(findings)


# --------------------------------------------------------------------------- the shareable report


_HOME = re.compile(r"(?i)\b[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]+[^\\/\s\"'<>|]+")
_POSIX_HOME = re.compile(r"(?:/home|/Users)/[^/\s\"'<>|]+")
_ABSOLUTE = re.compile(r"(?i)(?<![A-Za-z0-9<])[A-Z]:[\\/][^\s\"'<>|]*")
_UNC = re.compile(r"\\\\[^\\\s\"'<>|]+\\[^\s\"'<>|]*")


def _variants(path: str) -> tuple[str, ...]:
    text = str(path).rstrip("\\/")
    if not text:
        return ()
    return tuple(dict.fromkeys((text, text.replace("\\", "/"), text.replace("/", "\\"),
                                text.replace("\\", "\\\\"))))


def anonymize(text: str, roots: Sequence[tuple[str, str]] = (), users: Iterable[str] = ()) -> str:
    """`text` with each known root replaced by its placeholder, then every home folder,
    UNC share and other absolute path, and the user names."""

    out = str(text)
    ordered = sorted(((placeholder, variant) for placeholder, root in roots if root for variant in _variants(root)),
                     key=lambda item: -len(item[1]))
    for placeholder, variant in ordered:
        out = re.sub(re.escape(variant), placeholder.replace("\\", "\\\\"), out, flags=re.IGNORECASE)
    out = _HOME.sub("<HOME>", out)
    out = _POSIX_HOME.sub("<HOME>", out)
    out = _UNC.sub("<LOCAL_PATH>", out)
    out = _ABSOLUTE.sub("<LOCAL_PATH>", out)
    for user in users:
        if user and len(user) >= 2:
            out = re.sub(rf"(?i)\b{re.escape(user)}\b", "<USER>", out)
    return out


def sanitize(value: object, roots: Sequence[tuple[str, str]] = (), users: Iterable[str] = ()) -> object:
    """A JSON-like value with every string anonymized."""

    users = tuple(users)
    if isinstance(value, str):
        return anonymize(value, roots, users)
    if isinstance(value, Mapping):
        return {anonymize(str(key), roots, users): sanitize(child, roots, users) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(child, roots, users) for child in value]
    return value


def report_markdown(report: Mapping[str, object]) -> str:
    """The report document (see `dmm_conflict_service.conflict_report`) as Markdown."""

    lines = [f"# {report.get('title', 'CDMW report')}", ""]
    for key in ("generated", "game_build", "mounted", "basis"):
        if report.get(key):
            lines.append(f"- **{key.replace('_', ' ').capitalize()}:** {report[key]}")
    for banner in report.get("banners") or ():
        lines.append(f"- **Note:** {banner}")
    lines.append("")
    for section in report.get("sections") or ():
        lines.append(f"## {section.get('title', '')}")
        lines.append("")
        rows = section.get("rows") or ()
        if not rows:
            lines.append("_None._")
        for row in rows:
            lines.append(f"- {row}")
        lines.append("")
    lines.append(str(report.get("footer") or "Generated by CDMW. Offline inspection only: it does not prove in-game "
                                           "load order or stability."))
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "BASIS_MANIFEST", "BASIS_PREDICTED", "HANDOFF_CDPATCH_MERGE", "HANDOFF_CSS_MERGE", "HANDOFF_DMM_ORDER",
    "HANDOFF_SHIP_MERGE", "ship_recipe_handoffs",
    "HANDOFF_MESH_EDITOR", "HANDOFF_MOD_MERGE", "HANDOFF_PROJECT_PRIORITY", "KIND_DISABLED", "KIND_DMM_MERGED",
    "KIND_IDENTICAL", "KIND_SHADOWED", "ORIGIN_MOD", "ORIGIN_PROJECT", "SEVERITY_ERROR", "SEVERITY_INFO",
    "SEVERITY_WARNING", "Claim", "PathConflict", "SemanticFinding", "SiblingWarning", "anonymize", "audio_findings",
    "cdpatch_handoffs", "companion_splits", "dlc_shadowing", "layer1", "material_sidecar_path", "path_category",
    "report_markdown", "resolve_path", "sanitize", "sibling_mistakes", "singleton_contention",
]
