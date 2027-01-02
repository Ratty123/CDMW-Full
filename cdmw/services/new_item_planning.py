"""Turning a valid :class:`NewItemSpec` into archive changes.

The planner composes the format owners into one set of patches (whole replacement
payloads for the tables and language files a new item touches) and additions
(brand-new files: a cloned model family and a generated icon). The order inside a
plan is the order the game needs the data to exist in: StringInfo strings first, so
every hash the row carries resolves; part-prefab records, so every stem the strings
name resolves to a file; then the ItemInfo row that points at them; item groups,
the store, the names in every language; and the files.

Nothing here writes to the archives. A :class:`NewItemPlan` is data that
:class:`~cdmw.services.new_item_service.NewItemService` exports as a loose mod or
installs through :class:`~cdmw.services.archive_mutation_service.ArchiveMutationService`.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

if TYPE_CHECKING:
    from cdmw.services.new_item_replacement import ReplacementDraft

from cdmw.core.item_icon_addition import NewItemIcon, icon_string_for_stem
from cdmw.core.item_icon_registry import ICON_REGISTRY_PATH, IconRegistryError, add_icon_texture
from cdmw.core.pathc_format import PATHC_RELATIVE_PATH, PathcError, encode_pathc, register_dds, register_texture, validate_dds_payload
from cdmw.core.effect_edit import EMITTER_DIR
from cdmw.core.item_model_family import FamilyPart, ItemModelFamily
from cdmw.core.itemgroupinfo_table import add_group_members, apply_item_group_row, groups_containing
from cdmw.core.multichangeinfo_table import allocate_multichange_keys, clone_transition_rows, find_multichange_keys, transition_rows_for
from cdmw.core.iteminfo_row import (
    EnchantLevel,
    ItemInfoRow,
    clone_iteminfo_row,
    level_with_buy_price,
    level_with_stat,
    next_level_like,
    parse_iteminfo_row,
    price_list_with,
    rebuild_stat_block,
    set_max_stack_count,
    socket_slots_for,
)
from cdmw.core.paloc_format import add_localization_entries, encode_paloc, entries_like, text_for_language
from cdmw.core.pappt_format import PAPPT_PREFAB_ROOT, encode_pappt, insert_part_prefabs
from cdmw.core.prefab_binary_edit import rewrite_prefab_paths_any_length
from cdmw.core.storeinfo_table import apply_store_row, insert_stock_entry, swap_stock_item
from cdmw.core.stringinfo_table import append_stringinfo_strings, stringinfo_key
from cdmw.core.structured_binary_editor import (
    append_table_rows,
    next_static_info_index,
    parse_pabgh_table,
    set_row_static_info_index,
)
from cdmw.domain.archives.mutation import ArchiveAddRequest, ArchivePatchRequest, MetaFileWrite
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.new_item.rules import MAX_SHIPPED_SOCKET_SLOTS, ValidationIssue
from cdmw.domain.new_item.spec import UNLIMITED_STOCK, EnhancementRows, IconSource, ItemGroupsChoice, ModelSource, NewItemSpec, PlacementKind, SheathedModel
from cdmw.models import ArchiveEntry
from cdmw.services.new_item_snapshot import EFFECT_DIR, NewItemSnapshot, NewItemSnapshotError, TablePair
from cdmw.services.new_item_effect_planning import EffectPlanningMixin
from cdmw.services.new_item_effect_targets import is_sheathed_family_part


def _effect_file(stem: str) -> str:
    """The archive path of an effect binary by stem."""

    return "".join((EFFECT_DIR, stem, ".pae"))


def _emitter_file(stem: str) -> str:
    """The archive path of an emitter binary by stem."""

    return "".join((EMITTER_DIR, stem, ".paem"))


class NewItemPlanError(ValueError):
    """Raised when a spec cannot become a plan; carries the validation issues when there are any."""

    def __init__(self, message: str, issues: Sequence[ValidationIssue] = ()) -> None:
        super().__init__(message)
        self.issues = tuple(issues)


def needs_own_parts(spec: NewItemSpec, snapshot: NewItemSnapshot) -> bool:
    """The item gets a model family of its own: the spec asks for one, or the template
    owns parts only a DLC part-prefab table holds, which a new item's row cannot reach."""

    return spec.needs_own_family or bool(snapshot.dlc_only_owned_parts(spec.template_key))


@dataclass(frozen=True, slots=True)
class NewItemPlan:
    """Everything a new item changes, as data."""

    spec: NewItemSpec
    patches: Tuple[ArchivePatchRequest, ...]
    additions: Tuple[ArchiveAddRequest, ...]
    #: game-relative path -> bytes, for every patch and every addition (the loose form).
    loose_files: Mapping[str, bytes]
    new_paths: Tuple[str, ...]
    summary_lines: Tuple[str, ...]
    warnings: Tuple[str, ...]
    manifest: Mapping[str, object]
    issues: Tuple[ValidationIssue, ...] = ()
    #: Loose index files beside the archives to rewrite on install (`meta/0.pathc` with
    #: the new textures registered). Not part of a loose mod: the managers build it.
    meta_files: Tuple[MetaFileWrite, ...] = ()
    # Worker handoff only; never part of the mod manifest or exported package.
    refreshed_snapshot: Optional[NewItemSnapshot] = field(default=None, repr=False, compare=False)
    source_revision: object = field(default=None, repr=False, compare=False)
    #: Existing CDMW-range items inherited from the game, without a selected mod base.
    unselected_source_items: Tuple[str, ...] = ()
    # Mounted-content exports retain their underlying game baselines separately
    # from the currently installed (already modified) source bytes.
    export_compatibility: object = field(default=None, repr=False, compare=False)
    # Prepared portable inputs, captured only for the opt-in package workflow.
    independent_inputs: object = field(default=None, repr=False, compare=False)
    # Derived from validated output adapters, never trusted package metadata.
    reference_assessment: object = field(default=None, repr=False, compare=False)

    @property
    def touched_paths(self) -> Tuple[str, ...]:
        return tuple(request.entry.path for request in self.patches) + self.new_paths + tuple(m.path for m in self.meta_files)


@dataclass(slots=True)
class ModelFiles:
    """An imported build, as the planner needs it: the mesh and its side files."""

    pac_data: bytes
    #: game-relative template path -> bytes for the sidecar and textures the import produced.
    side_files: Mapping[str, bytes] = field(default_factory=dict)
    #: how the materials were written (`MaterialRoute` value), and what that route has to say
    material_route: str = ""
    notes: Tuple[str, ...] = ()
    warnings: Tuple[str, ...] = ()
    palette_extension: object = None
    #: bones the mesh's palette uses that are appended to its rig (SkeletonEditRecipe); the plan patches that PAB
    skeleton_edit: object = None
    #: Cloth paint bound this model's cloth explicitly: painted vertices follow the
    #: template's guides with four bones, the rest follow bones only (up to six).
    cloth_painted: bool = False
    #: Own cloth guides: (profile, part names). "" keeps the template's profile
    #: assignment, which must then exist; a name is written into the sidecar.
    cloth_profile: object = None
    #: A finished model from an item package: the appearance already written into its
    #: files (see `_baked_key`), which planning never applies again.
    baked_appearance: object = None
    #: A finished replacement retains its game PAC and fingerprint across package replays.
    replacement_source: tuple[str, str] | None = None
    #: Local Recent items can rebuild this exact save. Portable recipes only need the finished bytes.
    replacement_draft: ReplacementDraft | None = field(default=None, repr=False, compare=False)
    shape_lods: bool = False


def _baked_key(translucency, surface_settings, shader_controls, glow, material_route) -> tuple:
    """What a finished model has written in: translucency, surfaces, shader controls, glow, route.

    Glow and the material route are written into the sidecar and textures by the
    import's routing, so a package's finished model carries them as fixed as the rest.
    """

    parts = tuple(getattr(glow, "parts", ()) or ()) if glow is not None else ()
    glow_key = None if not parts else (
        tuple(str(part).casefold() for part in parts),
        tuple(float(channel) for channel in tuple(glow.color)),
        float(glow.intensity), glow.animation, glow.rgb,
    )
    route = str(getattr(material_route, "value", material_route) or "")
    return translucency, tuple(surface_settings or ()), tuple(shader_controls or ()), glow_key, route


def baked_model_files(files: "ModelFiles", translucency, surface_settings, shader_controls, *,
                      glow, material_route) -> "ModelFiles":
    """`files` marked as already carrying these appearance settings."""

    return replace(files, baked_appearance=_baked_key(
        translucency, surface_settings, shader_controls, glow, material_route))


def require_baked_appearance(files: "ModelFiles", translucency, surface_settings, shader_controls, label: str, *,
                             glow, material_route) -> None:
    """Refuse appearance edits a finished package model cannot take without its source."""

    if files.baked_appearance != _baked_key(translucency, surface_settings, shader_controls, glow, material_route):
        if files.replacement_source:
            raise NewItemPlanError(
                f"{label} uses a finished replacement. Change its materials in Mesh Editor, "
                "finish the draft and select it again.")
        raise NewItemPlanError(
            f"{label} uses the finished model from the item package, which already has its material route, "
            "glow, translucency, surface and shader settings written in. Import the source model again in "
            "step 3 to change them."
        )


@dataclass(slots=True)
class _Planner(EffectPlanningMixin):
    spec: NewItemSpec
    snapshot: NewItemSnapshot
    model: Optional[ModelFiles]
    icon: Optional[NewItemIcon]
    on_log: Optional[Callable[[str], None]]
    stop_event: Optional[threading.Event]
    patches: List[ArchivePatchRequest] = field(default_factory=list)
    additions: List[ArchiveAddRequest] = field(default_factory=list)
    meta_files: List[MetaFileWrite] = field(default_factory=list)
    summary: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    manifest: Dict[str, object] = field(default_factory=dict)
    icon_string: str = ""
    icon_hash: int = 0
    enhancement_map: Dict[int, int] = field(default_factory=dict)
    recipe_keys: Optional[Tuple[int, ...]] = None
    recipe_source_keys: Optional[Tuple[int, ...]] = None
    variant_models: Mapping[tuple, ModelFiles] = field(default_factory=dict)
    variant_plan: object = None
    body_visibility_plan: object = None
    #: What the graft names: the shipped effect, or the clone with the item's look.
    effect_reference: str = ""
    effect_outputs: List[tuple] = field(default_factory=list)
    price_perks: tuple = ()
    reserved_item_keys: tuple = ()
    identity_bindings: object = None
    independent: bool = False
    owned_resource_bytes: int = 0
    private_texture_copies: Dict[str, str] = field(default_factory=dict)
    texture_checksums: set[int] = field(default_factory=set)
    #: new prefab path -> the template prefab it was copied from
    prefab_copies: Dict[str, str] = field(default_factory=dict)
    #: The template's own parts that only a DLC part-prefab table holds; the item copies
    #: its model family even when the spec keeps the template's look.
    dlc_parts: Tuple[str, ...] = ()
    definition_text: object = None

    def allocate_owned_keys(self, namespace, symbols, used):
        if self.identity_bindings is None:
            # A block of the item's own keeps two separately built mods from creating
            # the same record differently (DMM then mounts only one of them).
            from cdmw.domain.new_item.allocation import allocate_owned_record_keys
            item_key = getattr(self.spec, "item_key", None)
            if item_key:
                return allocate_owned_record_keys(used, len(symbols), int(item_key))
            return allocate_multichange_keys(used, len(symbols))
        taken = set(used)
        result = []
        for symbol in symbols:
            value = self.identity_bindings.allocate(namespace, symbol, taken)
            result.append(value)
            taken.add(value)
        return tuple(result)

    # ------------------------------------------------------------------ helpers

    def log(self, message: str) -> None:
        if self.on_log is not None:
            self.on_log(message)

    def check(self) -> None:
        raise_if_cancelled(self.stop_event, "New item plan cancelled.")

    @property
    def template(self) -> ItemInfoRow:
        return self.snapshot.row(self.spec.template_key)

    @property
    def family(self) -> ItemModelFamily:
        return self.snapshot.family(self.spec.template_key)

    @property
    def new_stem(self) -> str:
        return str(self.spec.stem or "")

    @property
    def clones_model(self) -> bool:
        """The item gets a model family of its own: an imported build, or the template's
        mesh copied so its prefabs can carry an effect or sit in the base part table."""

        return self.spec.needs_own_family or bool(self.dlc_parts)

    def patch(self, entry: ArchiveEntry, payload: bytes, what: str) -> None:
        # A table has one final payload even when multiple authoring operations edit it.
        self.patches[:] = [request for request in self.patches if request.entry.path.lower() != entry.path.lower()]
        self.patches.append(ArchivePatchRequest(entry=entry, payload_data=bytes(payload)))
        self.summary.append(what)

    def plan_table_edits(self) -> None:
        from cdmw.services.new_item_table_edits import plan_table_edits
        plan_table_edits(self)

    def plan_cdpatch_companions(self) -> None:
        from cdmw.services.new_item_table_edits import plan_cdpatch_companions
        plan_cdpatch_companions(self)

    def table_data(self, pair: TablePair) -> Tuple[bytes, bytes]:
        changed = {request.entry.path.lower(): request.payload_data for request in self.patches}
        return (bytes(changed.get(pair.payload_entry.path.lower(), pair.payload)),
                bytes(changed.get(pair.header_entry.path.lower(), pair.header)))

    def add(self, template_entry: ArchiveEntry, path: str, payload: bytes, what: str) -> None:
        if self.snapshot.has_entry(path):
            raise NewItemPlanError(f"{path} already exists in the archives; a new item must not overwrite it")
        if any(request.path.lower() == path.lower() for request in self.additions):
            raise NewItemPlanError(f"{path} is added twice")
        if self.independent:
            from cdmw.services.new_item_resource_copies import check_owned_resource_budget
            check_owned_resource_budget(self, len(payload))
        self.additions.append(ArchiveAddRequest.from_template(template_entry, path, payload))
        if path.lower().endswith(".dds"):
            from cdmw.core.pathc_format import pathc_checksum
            self.texture_checksums.add(pathc_checksum(path))
        if path.lower().endswith(".prefab") and template_entry.path.lower().endswith(".prefab"):
            self.prefab_copies[path] = template_entry.path
        if self.independent:
            self.owned_resource_bytes += len(payload)
        self.summary.append(what)

    def owned_stem_map(self) -> Mapping[str, str]:
        """old part stem -> new part stem for the template's owned prefabs."""

        if self.variant_plan is not None:
            return self.variant_plan.stem_map
        if self.body_visibility_plan is not None:
            return self.body_visibility_plan.stem_map
        return {part.stem: self.family.rename_member(part.stem, self.new_stem) for part in self.family.owned_parts if part.record is not None}

    def prefab_source(self, path: str) -> bytes:
        if self.body_visibility_plan is not None:
            payload = self.body_visibility_plan.prefabs.get(path.replace("\\", "/").casefold())
            if payload is not None:
                return payload
        return self.snapshot.payload(path)

    @property
    def owns_sheathed_parts(self) -> bool:
        """The item gets sheathed (`_IN`) parts of its own drawing the imported mesh."""

        if self.spec.sheathed_model is not SheathedModel.OWN_MODEL or self.spec.model_source is not ModelSource.IMPORTED:
            return False
        if self.variant_plan is None:
            return True
        return any(choice.custom_model for choice in self.variant_plan.settings)

    def sheathed_parts(self) -> Tuple[FamilyPart, ...]:
        """The template's borrowed `_IN` parts (the sheathed look), with a readable record and mesh."""

        variant_stems = set(self.variant_plan.stem_map) if self.variant_plan is not None else set()
        return tuple(
            part for part in self.family.borrowed_parts
            if is_sheathed_family_part(part) and part.stem not in variant_stems
        )

    def sheathed_stem_map(self) -> Mapping[str, str]:
        """borrowed `_IN` stem -> the item's own `_IN` stem, when the spec asks for them.

        `<new stem>_in`, with the hand from the part name (`_r_in`, `_l_in`) when the
        record says one, and a counter when two would collide.
        """

        if not self.owns_sheathed_parts:
            return {}
        out: Dict[str, str] = {}
        taken = set(self.variant_plan.stem_map.values()) if self.variant_plan is not None else set()
        for part in self.sheathed_parts():
            hand = ""
            for p in part.record.parts:
                match = re.search(r"_IN_([RL])(?![A-Za-z0-9])", p.name, re.I)
                if match:
                    hand = f"_{match.group(1).lower()}"
                    break
            base = self.new_stem + hand + "_in"
            candidate = base
            counter = 2
            while candidate in taken:
                candidate = base + str(counter)
                counter += 1
            taken |= {candidate}
            out[part.stem] = candidate
        return out

    # ------------------------------------------------------------------ steps

    def plan_strings(self) -> None:
        texts: List[str] = []
        if self.clones_model:
            texts.extend(self.owned_stem_map().values())
            texts.extend(self.sheathed_stem_map().values())
        if self.spec.icon is IconSource.GENERATED:
            self.icon_string = planned_icon_string(self.spec, self.snapshot)
            if self.icon is not None and self.icon.icon_string != self.icon_string:
                raise NewItemPlanError(f"the built icon is named {self.icon.icon_string!r}, the plan needs {self.icon_string!r}")
            self.icon_hash = stringinfo_key(self.icon_string)
            texts.append(self.icon_string)
        self.manifest["stringinfo_texts"] = list(texts)
        if not texts:
            return
        pair = self.snapshot.stringinfo
        extra_pairs = [self.table_data(sib) for sib in self.snapshot.metadata_pairs.get("stringinfo", ()) if sib is not pair]
        payload, header, _keys = append_stringinfo_strings(*self.table_data(pair), texts, name="stringinfo", extra_pairs=extra_pairs)
        self.patch(pair.payload_entry, payload, f"StringInfo: {len(texts)} new string(s)")
        self.patch(pair.header_entry, header, "StringInfo directory")

    def plan_part_prefabs(self) -> None:
        if self.variant_plan is not None:
            from cdmw.services.new_item_variants import plan_variant_records
            plan_variant_records(self)
            return
        if not self.clones_model:
            return
        mapping = self.owned_stem_map()
        if not mapping:
            raise NewItemPlanError(f"{self.template.string_key} owns no part-prefab records to clone")
        sheathed = self.sheathed_stem_map()
        index = self.snapshot.pappt.index()
        records = [index[old].cloned(new) for old, new in mapping.items()]
        records += [index[old].cloned(new) for old, new in sheathed.items()]
        base = self.snapshot.pappt_base if self.snapshot.pappt_base is not None else self.snapshot.pappt
        donor = next(iter(mapping))
        table = insert_part_prefabs(base, records, after_stem=donor if donor in base.index() else None)
        self.manifest["pappt_records"] = dict(mapping)
        self.manifest["sheathed_records"] = dict(sheathed)
        self.patch(self.snapshot.pappt_entry, encode_pappt(table), f"partprefabtable.pappt: {len(records)} record(s) cloned")
        if self.dlc_parts and not self.spec.needs_own_family:
            self.manifest["dlc_part_copies"] = list(self.dlc_parts)
            self.summary.append(f"Model: the template's parts are DLC-only ({', '.join(self.dlc_parts)}), so the item gets its own copies")

    def plan_enhancements(self) -> None:
        """Preserve inherited progression with owned references on current tables."""

        self.manifest["enhancement_rows"] = None
        current = self.snapshot.sources and self.snapshot.sources.static_layout
        if self.spec.recipes is not None or (current and (self.snapshot.multichange_rows or self.spec.enhancement is EnhancementRows.OWN)):
            from cdmw.services.new_item_recipes import plan_recipes
            self.recipe_keys = plan_recipes(self)
            return
        if self.spec.enhancement is not EnhancementRows.OWN:
            return
        pair = self.snapshot.multichange
        if pair is None:
            raise NewItemPlanError("the archives have no multichangeinfo table, so the item cannot get enhancement rows of its own")
        listed = find_multichange_keys(self.template, self.snapshot.multichange_rows)
        own = transition_rows_for(self.snapshot.multichange_rows, listed, self.template.key)
        if not own:
            self.warnings.append(f"{self.template.string_key} has no enhancement rows of its own to clone; the item shares whatever its template lists.")
            return
        keys = self.allocate_owned_keys("multichangeinfo", tuple(f"transition:{row.key}" for row in own), self.snapshot.multichange_rows)
        from cdmw.services.new_item_tables import sibling_table_pairs
        extra_pairs = sibling_table_pairs(self.snapshot, "multichangeinfo", pair, self.table_data)
        payload, header, mapping = clone_transition_rows(
            pair.payload, pair.header, own, new_item_key=int(self.spec.item_key), new_item_name=self.spec.internal_name, new_keys=keys,
            extra_pairs=extra_pairs,
        )
        self.enhancement_map = dict(mapping)
        self.manifest["enhancement_rows"] = {str(old): new for old, new in mapping.items()}
        self.warnings.append(f"The item has {len(own)} enhancement row(s) of its own; cloned rows are unproven in game.")
        self.patch(pair.payload_entry, payload, f"MultiChangeInfo: {len(own)} transition row(s) cloned")
        self.patch(pair.header_entry, header, "MultiChangeInfo directory")

    def _item_key_layout(self) -> Optional[str]:
        pair = getattr(self.snapshot, "iteminfo", None)
        if pair is not None and getattr(pair, "header", None) is not None:
            return parse_pabgh_table(pair.header, payload=pair.payload).key_layout
        return getattr(self.template, "key_layout", None)

    def plan_item_row(self) -> bytes:
        template = self.template
        item_kl = self._item_key_layout()
        if self.spec.behavior_settings is not None:
            from cdmw.services.new_item_behavior import apply_behavior
            from cdmw.domain.new_item.item_behavior import encode_behavior_settings
            raw = apply_behavior(template.raw,self.spec.behavior_settings,self.snapshot,stop_event=self.stop_event,key_layout=item_kl)
            template = parse_iteminfo_row(raw,structured=True,string_key=template.string_key,key_layout=item_kl)
            self.manifest['behavior_settings'] = encode_behavior_settings(self.spec.behavior_settings)
        hashes: Dict[int, int] = {}
        if self.clones_model:
            hashes.update({stringinfo_key(old): stringinfo_key(new) for old, new in self.owned_stem_map().items()})
            hashes.update({stringinfo_key(old): stringinfo_key(new) for old, new in self.sheathed_stem_map().items()})
        if self.spec.icon is IconSource.GENERATED and self.family.icon_hash:
            hashes[self.family.icon_hash] = self.icon_hash
        row_bytes = clone_iteminfo_row(
            template,
            key=int(self.spec.item_key),
            string_key=self.spec.internal_name,
            name_key=str(self.spec.name_key),
            desc_key=self.spec.desc_key,
            replace_hashes=hashes or None,
            replace_recipes=self.enhancement_map or None,
        )
        row_bytes = self._apply_row_edits(row_bytes)
        if not self.spec.include_perk_prices:
            from cdmw.services.new_item_prices import own_zero_price_perks
            allocator = None if self.identity_bindings is None else lambda key, used: self.identity_bindings.allocate("iteminfo", f"perk:{key}", used)
            row_bytes, self.price_perks = own_zero_price_perks(row_bytes, self.snapshot, self.reserved_item_keys, allocate_key=allocator, key_layout=item_kl)
            self.manifest["owned_price_perks"] = [{"source_key": source.key, "item_key": clone.key} for source, clone in self.price_perks]
            self.summary.append(f"Shop price: {len(self.price_perks)} owned perk copies with zero price contribution; bonuses retained")
        if self.recipe_keys is not None:
            from cdmw.services.new_item_recipes import replace_recipe_references
            known_keys = set(self.snapshot.rows) | {int(self.spec.item_key)} | {int(clone.key) for _, clone in self.price_perks}
            cloned = parse_iteminfo_row(row_bytes, item_keys=known_keys, string_key=self.spec.internal_name, key_layout=item_kl)
            row_bytes = replace_recipe_references(cloned, self.snapshot.multichange_rows, self.recipe_keys,
                                                 source_keys=self.recipe_source_keys, key_layout=item_kl)
        pair = self.snapshot.iteminfo
        body, header = self.table_data(pair)
        table = parse_pabgh_table(header, payload=body)
        appended_rows = [row_bytes, *(clone.raw for _source, clone in self.price_perks)]
        if table.header_format == "indexed_3840":
            extra_pairs = [self.table_data(sib) for sib in self.snapshot.metadata_pairs.get("iteminfo", ()) if sib is not pair]
            next_index = next_static_info_index((body, header), *extra_pairs)
            appended_rows = [
                set_row_static_info_index(row_data, table.key_width, next_index + idx)
                for idx, row_data in enumerate(appended_rows)
            ]
            names = [self.spec.internal_name, *(clone.string_key for _source, clone in self.price_perks)]
            payload, header = append_table_rows(body, header, appended_rows, string_keys=names)
        else:
            payload, header = append_table_rows(body, header, appended_rows)
        self.manifest["iteminfo"] = {
            "template_key": template.key, "template_name": template.string_key,
            "item_key": int(self.spec.item_key), "internal_name": self.spec.internal_name,
            "name_key": self.spec.name_key, "desc_key": self.spec.desc_key,
            "hash_swaps": {f"0x{old:08X}": f"0x{new:08X}" for old, new in hashes.items()},
            "rows_before": len(self.snapshot.rows), "rows_after": len(self.snapshot.rows) + 1 + len(self.price_perks),
        }
        self.patch(pair.payload_entry, payload, f"ItemInfo: row {self.spec.item_key} {self.spec.internal_name} appended (template {template.string_key})")
        self.patch(pair.header_entry, header, "ItemInfo directory")
        return row_bytes

    def _apply_row_edits(self, row_bytes: bytes) -> bytes:
        spec = self.spec
        item_kl = self._item_key_layout()
        row = parse_iteminfo_row(row_bytes, item_keys=set(self.snapshot.rows) | {int(spec.item_key)},
                                 structured=any(value is not None for value in (spec.item_settings, spec.stat_settings, spec.inventory_settings, spec.definition_settings, spec.behavior_settings)),
                                 string_key=spec.internal_name, key_layout=item_kl)
        from cdmw.domain.new_item.item_properties import property_values
        properties = property_values(spec)
        if any(value is not None for value in properties.values()):
            from cdmw.core.iteminfo_properties import set_item_properties
            row_bytes = set_item_properties(row, properties)
            row = parse_iteminfo_row(row_bytes, item_keys=set(self.snapshot.rows) | {int(spec.item_key)}, string_key=spec.internal_name, key_layout=item_kl)
        if spec.max_stack_count is not None and int(spec.max_stack_count) != row.max_stack_count:
            row_bytes = set_max_stack_count(row, int(spec.max_stack_count))
            row = parse_iteminfo_row(row_bytes, item_keys=set(self.snapshot.rows) | {int(spec.item_key)}, string_key=spec.internal_name, key_layout=item_kl)
        sockets = None if spec.socket_items is None else tuple(int(item) for item in spec.socket_items)
        if sockets is not None and sockets == tuple(row.socket_items):
            sockets = None
        if not (spec.stat_edits or spec.buy_price_edits or spec.price_edits) and sockets is None and spec.socket_slots is None and spec.equipment_bonuses is None:
            return self._apply_extended_settings(row_bytes)
        if row.stat_block_offset is None:
            raise NewItemPlanError(f"{self.template.string_key} has no decoded stat block; stats, prices and socket items cannot be edited")
        levels: List[EnchantLevel] = list(row.enchant_levels)
        added_stats: List[int] = []
        for edit in spec.stat_edits:
            levels = _grow_levels(levels, edit.level, what=f"stat {edit.status_key}")
            had = any(int(stat.status_key) == int(edit.status_key) for stat in levels[edit.level].stats)
            if not had and int(edit.status_key) not in added_stats:
                added_stats.append(int(edit.status_key))
            levels[edit.level] = level_with_stat(levels[edit.level], int(edit.status_key), int(edit.value))
        self._check_stat_values_against_the_corpus()
        if added_stats:
            names = [self.snapshot.status_names.get(key, str(key)) for key in added_stats]
            self.summary.append(f"stats added to the row: {', '.join(names)}")
            self.manifest["added_stats"] = list(added_stats)
            self.warnings.append(
                f"The row carries {len(added_stats)} stat(s) the template lacks ({', '.join(names)}); the game reads the stat block "
                "as a list, so it should take them, but a rebuilt list is unproven in game until the first check."
            )
        for edit in spec.buy_price_edits:
            levels = _grow_levels(levels, edit.level, what=f"buy price in item {edit.item_key}")
            levels[edit.level] = level_with_buy_price(levels[edit.level], int(edit.item_key), int(edit.price))
        prices = row.price_list
        for edit in spec.price_edits:
            prices = price_list_with(prices, int(edit.item_key), int(edit.price))
        if spec.equipment_bonuses is not None:
            from cdmw.services.new_item_equipment_bonuses import apply_equipment_bonuses, load_equipment_bonuses
            index = load_equipment_bonuses(self.snapshot, stop_event=self.stop_event) if spec.equipment_bonuses else None
            levels = apply_equipment_bonuses(levels, spec.equipment_bonuses, index)
            self.manifest["equipment_bonuses"] = [{"level": level.level, "bonuses": [
                {"buff_key": key, "parameter": value} for key, value in zip(level.equip_buffs, level.equip_buff_extras)]} for level in levels]
            self.summary.append(f"Inherent bonuses: {sum(len(level.equip_buffs) for level in levels)} selections across {len(levels)} enhancement levels")
        slots = None if spec.socket_slots is None else tuple(slot.record() for slot in spec.socket_slots)
        if slots is not None:
            selected = row.socket_items if sockets is None else sockets
            if len(selected) > len(slots):
                raise NewItemPlanError("The selected perks need more slots. Increase capacity or explicitly remove perks.")
            if any(key not in self.snapshot.rows for key, _amount, _extra in slots):
                raise NewItemPlanError("A socket unlock material is not an item in the active tables.")
        if slots is None and sockets is not None and len(sockets) > len(row.add_socket_materials):
            # a row uses at most as many socket items as it has slots (`_addSocketMaterialList`)
            slots = socket_slots_for(row, len(sockets))
        rebuilt = rebuild_stat_block(row, levels=levels, price_list=prices, socket_items=sockets, add_socket_materials=slots)
        again = parse_iteminfo_row(rebuilt, item_keys=set(self.snapshot.rows) | {int(spec.item_key)}, string_key=spec.internal_name, key_layout=item_kl)
        if again.stat_block_offset is None or again.enchant_count != len(levels) or (sockets is not None and again.socket_items != sockets):
            raise NewItemPlanError("the rebuilt stat block did not parse back the way it was written")
        if slots is not None:
            if spec.socket_slots is None:
                self.summary.append(f"socket slots: grown from {len(row.add_socket_materials)} to {len(slots)} so every socket item has a slot")
            self.summary.append(f"socket slots: {len(slots)}; unlock costs: {', '.join(f'{amount} × item {key}' for key, amount, _extra in slots) or 'none'}")
            self.manifest["socket_slots"] = [list(item) for item in slots]
            if len(slots) > MAX_SHIPPED_SOCKET_SLOTS:
                self.warnings.append(
                    f"The row carries {len(slots)} socket slots; no shipped item carries more than {MAX_SHIPPED_SOCKET_SLOTS}, "
                    "so a list that long is unproven in game."
                )
        if len(levels) > len(row.enchant_levels):
            self.warnings.append(
                f"The row carries {len(levels) - len(row.enchant_levels)} enchant level(s) the template lacks; "
                "a rebuilt ladder is unproven in game."
            )
        if sockets is not None:
            names = [self.snapshot.rows[item].string_key if item in self.snapshot.rows else str(item) for item in sockets]
            self.summary.append(f"socket items: {len(sockets)} ({', '.join(names)}) instead of the template's {len(row.socket_items)}")
            self.manifest["socket_items"] = list(sockets)
            if len(sockets) > 4:
                self.warnings.append(f"The row carries {len(sockets)} socket items; no shipped item carries more than 4, so that many is unproven in game.")
            users = self.snapshot.socket_item_users()
            unshipped = [item for item in sockets if not users.get(int(item))]
            if unshipped:
                labels = [self.snapshot.rows[item].string_key if item in self.snapshot.rows else str(item) for item in unshipped]
                self.warnings.append(
                    f"{len(unshipped)} of the chosen perks are carried by no shipped item ({', '.join(labels[:4])}"
                    f"{', ...' if len(labels) > 4 else ''}); whether an equipment row may hold them is unproven in game."
                )
        self.summary.append(
            f"stats: {len(spec.stat_edits)} stat, {len(spec.buy_price_edits)} buy-price and {len(spec.price_edits)} price edit(s)"
        )
        return self._apply_extended_settings(rebuilt)

    def _apply_extended_settings(self, raw):
        item_kl = self._item_key_layout()
        settings = self.spec.item_settings
        if settings is not None:
            from cdmw.services.new_item_settings import validate_settings_dependencies, inherited_settings
            from cdmw.core.iteminfo_settings import set_item_settings
            validate_settings_dependencies(inherited_settings(settings, raw, key_layout=item_kl), self.snapshot, stop_event=self.stop_event)
            raw = set_item_settings(raw, settings, key_layout=item_kl)
            from cdmw.domain.new_item.item_settings import encode_settings
            self.manifest['item_settings'] = encode_settings(settings)
        if self.spec.stat_settings is not None:
            from cdmw.core.iteminfo_stats import set_item_stats
            from cdmw.services.new_item_settings import validate_stat_dependencies
            from cdmw.domain.new_item.item_stats import encode_stat_settings
            raw = set_item_stats(raw, self.spec.stat_settings, key_layout=item_kl)
            validate_stat_dependencies(raw, self.snapshot, stop_event=self.stop_event, key_layout=item_kl)
            self.manifest['stat_settings'] = encode_stat_settings(self.spec.stat_settings)
        if self.spec.inventory_settings is not None:
            from cdmw.core.iteminfo_inventory import set_item_inventory
            from cdmw.services.new_item_settings import validate_inventory_dependencies
            from cdmw.domain.new_item.item_inventory import encode_inventory_settings
            raw = set_item_inventory(raw, self.spec.inventory_settings, key_layout=item_kl)
            validate_inventory_dependencies(raw, self.snapshot, stop_event=self.stop_event, key_layout=item_kl)
            self.manifest['inventory_settings'] = encode_inventory_settings(self.spec.inventory_settings)
        if self.spec.definition_settings is not None:
            from cdmw.services.new_item_definition import apply_definition
            from cdmw.domain.new_item.item_definition import encode_definition_settings
            raw, self.definition_text = apply_definition(raw, self.spec.definition_settings, self.snapshot,
                self.spec.item_key, self.spec.template_key, stop_event=self.stop_event, key_layout=item_kl)
            self.manifest['definition_settings'] = encode_definition_settings(self.spec.definition_settings)
        return raw

    def _check_stat_values_against_the_corpus(self) -> None:
        """Warn when a stat edit sits far outside what shipped equipment carries for it.

        A stat the game only ever sees in the tens of millions, written as a few thousand,
        is not a small mistake: it is a value the game has never been asked to read on
        that stat, and it is where an item goes wrong in play rather than in the tables.
        """

        ranges = self.snapshot.status_value_ranges()
        reported: set = set()
        for edit in self.spec.stat_edits:
            key = int(edit.status_key)
            measured = ranges.get(key)
            if measured is None or key in reported:
                continue
            _entries, low, _median, high = measured
            value = int(edit.value)
            if low <= value <= high or (low / 10 <= value <= high * 10 if low > 0 else value <= high * 10):
                continue
            reported.add(key)
            name = self.snapshot.status_names.get(key, str(key))
            self.warnings.append(
                f"{name} is written as {value:,}; shipped equipment carries it between {low:,} and {high:,}. "
                "A value that far outside the game's own range has crashed the game on purchase (an item carrying "
                "AttackSpeedRate at 10,000, where the game's own rows hold 30 to 90 million, 2026-08-19). The tables "
                "read fine either way, so nothing shows until the item is bought."
            )

    def plan_item_groups(self) -> None:
        template_key = int(self.spec.template_key)
        if self.spec.item_groups is ItemGroupsChoice.EXPLICIT:
            wanted = {int(k) for k in self.spec.explicit_item_groups}
            groups = [g for g in self.snapshot.item_groups if g.key in wanted]
        else:
            groups = list(groups_containing(self.snapshot.item_groups, template_key))
            if self.spec.item_groups is ItemGroupsChoice.ORDINARY:
                from cdmw.domain.new_item.groups import ordinary_group
                groups = [group for group in groups if ordinary_group(group)]
        if not groups:
            self.manifest["item_groups"] = []
            return
        from cdmw.services.new_item_tables import row_pair
        names, dlc_only = [], []
        base_pair = self.snapshot.itemgroupinfo
        base_keys = None
        for group in groups:
            pair = row_pair(self.snapshot,'itemgroupinfo',group.key)
            if pair is not base_pair:
                if base_keys is None:
                    from cdmw.core.structured_binary_editor import parse_pabgh_table
                    base_keys = {row.row_id for row in parse_pabgh_table(base_pair.header, payload=base_pair.payload).rows}
                if group.key not in base_keys:
                    dlc_only.append(group.name)
            payload,header = self.table_data(pair)
            grown = add_group_members(group, [int(self.spec.item_key)], after=template_key if template_key in group.members else None)
            payload, header = apply_item_group_row(payload, header, grown)
            self.patch(pair.payload_entry,payload,f'ItemGroupInfo: joined {group.name}')
            self.patch(pair.header_entry,header,'ItemGroupInfo directory')
            names.append(group.name)
        self.manifest["item_groups"] = names
        if dlc_only:
            from cdmw.services.dmm_dlc_tables import dlc_only_group_note
            self.warnings.append("For DMM: " + dlc_only_group_note(dlc_only))

    def plan_store(self) -> None:
        from cdmw.services.new_item_shops import plan_shops
        from cdmw.services.new_item_tables import row_pair
        from dataclasses import replace
        selections = (self.spec.placement,) if self.spec.shop_placements is None else self.spec.shop_placements
        grouped = {}
        for choice in selections:
            if choice.kind is PlacementKind.NONE: continue
            store = self.snapshot.store(choice.store_name)
            pair = row_pair(self.snapshot,'storeinfo',store.key)
            grouped.setdefault(pair.payload_entry.path,(pair,[]))[1].append(choice)
        placements = []
        for pair,choices in grouped.values():
            spec = replace(self.spec,shop_placements=tuple(choices))
            payload,header,summaries,warnings,records = plan_shops(spec,self.snapshot,*self.table_data(pair))
            self.patch(pair.payload_entry,payload,'StoreInfo: selected shop placements')
            self.patch(pair.header_entry,header,'StoreInfo directory')
            self.summary.extend(summaries); self.warnings.extend(warnings); placements.extend(records)
        self.manifest['store'] = placements[0] if len(placements)==1 else None
        self.manifest['stores'] = placements

    def plan_acquisition(self) -> None:
        from cdmw.services.new_item_reward_acquisition import plan_reward_acquisition
        plan_reward_acquisition(self)

    def _text_source(self, index, key: str, field: str, language: str) -> str:
        """The key of the text entry a new item text copies its category from.

        That is the template's own entry. Some shipped rows (Oongka_Rocket_Helm has no
        description, TestSword has no name either) have none, and then any other item's
        entry does, as long as the game files all of them the same way.
        """

        if key in index:
            return key
        shapes: Dict[Tuple[int, int], str] = {}
        for row in self.snapshot.rows.values():
            other = str(getattr(row, field) or "")
            entry = index.get(other)
            if entry is not None:
                shapes.setdefault((entry.category, entry.reserved), other)
        if len(shapes) != 1:
            raise NewItemPlanError(f"the {language} table has no entry {key} to copy for {self.template.string_key}")
        return next(iter(shapes.values()))

    def plan_names(self) -> None:
        template = self.template
        if not template.name_key:
            raise NewItemPlanError(f"{template.string_key} has no name key to copy the category from")
        languages = self.snapshot.languages
        written: Dict[str, Dict[str, str]] = {}
        for language in languages:
            self.check()
            table = self.snapshot.paloc_table(language)
            index = table.index()
            template_name = index.get(template.name_key)
            name = (text_for_language(self.spec.display_names, language)
                    or (template_name.text if template_name is not None else self.spec.internal_name))
            texts = {str(self.spec.name_key): name}
            new_entries = entries_like(
                table, self._text_source(index, template.name_key, "name_key", language), dict(texts))
            if self.spec.desc_key and template.desc_key:
                template_desc = index.get(template.desc_key)
                description = (text_for_language(self.spec.descriptions, language)
                               or (template_desc.text if template_desc is not None else ""))
                if description:
                    desc_texts = {str(self.spec.desc_key): description}
                    new_entries += entries_like(
                        table, self._text_source(index, template.desc_key, "desc_key", language), desc_texts)
                    texts.update(desc_texts)
            if self.definition_text is not None:
                definition = self.definition_text
                source_text = index[definition.source_key].text
                translated = definition.texts.get(language, definition.texts.get('eng', source_text))
                new_entries += entries_like(table, definition.source_key, {definition.key: translated})
                texts[definition.key] = translated
            for source, clone in self.price_perks:
                for old_key, new_key in ((source.name_key, clone.name_key), (source.desc_key, clone.desc_key)):
                    if not old_key:
                        continue
                    original = index.get(old_key)
                    if original is None:
                        raise NewItemPlanError(f"The {language} table has no localization for perk {source.string_key}: {old_key}")
                    new_entries += entries_like(table, old_key, {new_key: original.text})
                    texts[new_key] = original.text
            entry = self.snapshot.paloc_entries[language]
            from cdmw.core.paloc_format import parse_paloc
            target = parse_paloc(self.snapshot.payload(entry.path),name=entry.path)
            grown = add_localization_entries(target, new_entries)
            self.patch(entry, encode_paloc(grown), f"{language}: {len(new_entries)} localisation record(s)")
            written[language] = texts
        self.manifest["localisation"] = written

    def plan_bone_offsets(self) -> None:
        """Carry the template prefabs' bone-offset fit corrections to the copied prefabs.

        The game applies an entry while the prefab it names is worn; a copy under a new
        name would otherwise lose the template's fit.
        """

        from cdmw.core.bone_offset_table import BONE_OFFSET_PATH, BoneOffsetTableError, clone_prefab_entries, prefab_entry_names

        if not self.prefab_copies or not self.snapshot.has_entry(BONE_OFFSET_PATH):
            return

        def stem(path: str) -> str:
            return path.replace("\\", "/").rsplit("/", 1)[-1][:-len(".prefab")]

        # Only a plan that copies a fit depends on the table. Looking without recording
        # the read keeps the table out of every other plan's inputs, so item packages
        # made before fits were carried still match what they pinned.
        reader = getattr(self.snapshot.provenance, "reader", None)
        peeked = bytes(reader(self.snapshot.entry(BONE_OFFSET_PATH))) if reader is not None else self.snapshot.payload(BONE_OFFSET_PATH)
        try:
            keyed = prefab_entry_names(peeked)
            copies = [(stem(old), stem(new)) for new, old in self.prefab_copies.items() if stem(old).lower() in keyed]
            if not copies:
                return
            source = self.snapshot.payload(BONE_OFFSET_PATH)
            changed = clone_prefab_entries(source, copies)
        except BoneOffsetTableError as exc:
            raise NewItemPlanError(f"Cannot carry the template's bone offsets: {exc}") from exc
        self.manifest["bone_offsets"] = [{"source_prefab": old, "output_prefab": new} for old, new in copies]
        if changed != source:
            self.patch(self.snapshot.entry(BONE_OFFSET_PATH), changed,
                       f"Bone offsets: the template's fit correction copied for {len(copies)} prefab(s)")

    def plan_skeleton_edits(self) -> None:
        """Append the bones the item's meshes are weighted to onto the shared rig.

        Every character on that rig sees the bones, so models that each append to it
        are combined by name, as Send to DMM combines items.
        """

        from cdmw.modding.skeleton_writer import (
            append_bone_definitions, appended_bones, read_pab_document, write_pab_document)
        from cdmw.services.pab_skeleton_edit_service import PAB_APPEND_NOTES

        models = [("the imported model", self.model),
                  *((f"the variant {binding[1]}", model) for binding, model in sorted(self.variant_models.items()))]
        by_path: Dict[str, list] = {}
        sources: Dict[str, Dict[object, list]] = {}
        for label, model in models:
            if model is not None and model.skeleton_edit is not None:
                recipe = model.skeleton_edit
                by_path.setdefault(recipe.path, []).append(recipe)
                sources.setdefault(recipe.path, {}).setdefault(recipe, []).append(label)
        if not by_path:
            return
        self.manifest["skeleton_edits"] = [{"path": path, "bones": list(dict.fromkeys(
            name for recipe in group for name in recipe.bone_names))} for path, group in sorted(by_path.items())]
        for path, group in sorted(by_path.items()):
            entry = self.snapshot.entry(path)
            source = self.snapshot.payload(path)
            try:
                shipped = read_pab_document(source, path)
                document = shipped
                for recipe in group:
                    document = append_bone_definitions(
                        document, appended_bones(shipped, read_pab_document(recipe.apply(source).data, path)))
                changed = write_pab_document(document)
            except ValueError as exc:
                versions = sources[path]
                if len(versions) > 1:
                    # Variants imported before the bones last changed keep the older bones.
                    labels = ", ".join(label for group in versions.values() for label in group)
                    raise NewItemPlanError(
                        f"Cannot add the model's bones to {path}: {exc} {labels} were weighted to different versions "
                        "of these bones. Select each variant so its model is weighted to the current bones, "
                        "then build the plan again.") from exc
                raise NewItemPlanError(f"Cannot add the model's bones to {path}: {exc}") from exc
            added = len(document.bones) - len(shipped.bones)
            self.patch(entry, changed, f"Skeleton: {added} bone(s) appended to {path}")
            self.warnings.append(f"{path} is shared by every character on that rig. {PAB_APPEND_NOTES[2]} {PAB_APPEND_NOTES[3]}")

    def plan_model_files(self) -> None:
        overrides = tuple(getattr(self.spec, "texture_overrides", ()) or ())
        if overrides:
            # Refused, never dropped: each route that cannot carry them says so.
            if self.independent:
                raise NewItemPlanError("Texture overrides are written to DMM mod folders only. Reset them under "
                                       "Appearance > Texture maps to write an item package.")
            if not self.clones_model and self.variant_plan is None:
                raise NewItemPlanError("Texture overrides need the item's own copy of the model.")
        if self.variant_plan is not None:
            from cdmw.services.new_item_variants import plan_variant_files
            plan_variant_files(self)
            return
        if not self.clones_model:
            self.manifest["model_files"] = []
            self.manifest["effect"] = None
            return
        family = self.family
        renamed = {old: (role, new) for role, old, new in family.renamed(self.new_stem)}
        if self.body_visibility_plan is not None:
            for part in family.owned_parts:
                if part.record is not None:
                    renamed[part.prefab_path] = ("prefab", part.record.cloned(self.owned_stem_map()[part.stem]).prefab_path)
        pac_files = [item for item in family.files_for("pac") if item.exists]
        if not pac_files:
            raise NewItemPlanError(f"{self.template.string_key}'s family has no .pac to replace")
        # The family stem names the mesh the import replaces; a second owned mesh (a
        # sheath) is copied under the new stem so its prefabs keep resolving.
        primary = next((item for item in pac_files if item.path.lower().rsplit("/", 1)[-1] == f"{family.model_stem.lower()}.pac"), pac_files[0])
        if self.model is None:
            if self.spec.model_source is ModelSource.IMPORTED:
                raise NewItemPlanError("the spec imports a model but no build was given")
            # an effect on the template's own model: the family is copied as it is
            self.model = ModelFiles(pac_data=self.snapshot.payload(primary.path))
        pac_map = {item.path: renamed[item.path][1] for item in pac_files}
        old_pac = primary.path
        texture_map = self._texture_renames()
        texture_paths = {}
        used_target_paths: set[str] = set()
        overrides_applied: set = set()
        for path in self.model.side_files:
            if path.lower().endswith(".dds"):
                norm_path = path.replace("\\", "/")
                folder, _, name = norm_path.rpartition("/")
                new_name = texture_map.get(norm_path.casefold()) or texture_map.get(name, name)
                target = f"{folder}/{new_name}" if folder else new_name
                target = target.lower() if self.independent else target
                if target.casefold() in used_target_paths:
                    stem_part, _, ext_part = target.rpartition(".")
                    idx = 2
                    while f"{stem_part}_{idx}.{ext_part}".casefold() in used_target_paths:
                        idx += 1
                    target = f"{stem_part}_{idx}.{ext_part}"
                used_target_paths.add(target.casefold())
                texture_paths[path] = target
        donor = self._effect_donor()
        written: List[str] = []
        collision_physics, skipped_physics = "", ""
        strip_physics = self.spec.model_source is ModelSource.IMPORTED and not self.spec.keep_template_physics
        for item in family.files:
            role, new_path = renamed[item.path]
            if role == "icon":
                continue
            if not item.exists:
                self.warnings.append(f"The template has no {role} at {item.path}; the clone goes without one.")
                continue
            if role == "hkx" and strip_physics:
                # the template's cloth is stripped below; its collision shape names no
                # vertices, and the game asks for one per stem
                from cdmw.services.new_item_skinning import template_collision_copy
                payload = template_collision_copy(self, item.path)
                if payload is None:
                    skipped_physics = item.path
                    continue
                collision_physics = item.path
            elif role == "pac":
                payload = self.model.pac_data if item.path == old_pac else self.model.side_files.get(item.path, self.snapshot.payload(item.path))
                if strip_physics:
                    from cdmw.services.new_item_skinning import strip_template_vertex_physics
                    payload = strip_template_vertex_physics(payload)
                    self.summary.append(f"  {item.path}: template cloth and jiggle bindings removed from every LOD.")
                elif (self.spec.model_source is ModelSource.IMPORTED and not getattr(self.model, "cloth_painted", False)
                      and (item.path == old_pac or item.path in self.model.side_files)):
                    from cdmw.modding.pac_cloth import pac_cloth_lods
                    from cdmw.services.new_item_skinning import validate_imported_skin_physics
                    validate_imported_skin_physics(part for level in pac_cloth_lods(payload) for part in level.submeshes)
            elif role == "prefab":
                try:
                    result = rewrite_prefab_paths_any_length(self.prefab_source(item.path), pac_map)
                except ValueError as exc:
                    raise NewItemPlanError(f"Cannot copy prefab {item.path}: {exc}") from exc
                if not result.edits:
                    raise NewItemPlanError(f"{item.path} names none of the family's meshes, so it cannot be re-pathed")
                payload = result.data
                if donor is not None:
                    payload = self._graft_effect(payload, donor, new_path)
            elif role == "pac_xml":
                payload = self.model.side_files.get(item.path, self.snapshot.payload(item.path))
                cloth_profile = getattr(self.model, "cloth_profile", None)
                if cloth_profile is not None and not strip_physics:
                    from cdmw.services.new_item_cloth_guides import CATALOGUE_PATH, assign_cloth_profile
                    catalogue = self.snapshot.payload(CATALOGUE_PATH) if self.snapshot.has_entry(CATALOGUE_PATH) else None
                    try:
                        payload = assign_cloth_profile(payload, cloth_profile[0], cloth_profile[1], catalogue=catalogue)
                    except ValueError as exc:
                        raise NewItemPlanError(str(exc)) from exc
                if strip_physics:
                    from cdmw.services.new_item_skinning import strip_template_material_physics
                    payload = strip_template_material_physics(payload)
                if self.independent:
                    from cdmw.services.new_item_resource_copies import copy_material_textures
                    payload, copied = copy_material_textures(
                        self, payload, texture_paths,
                        stock=self.snapshot.payload(item.path) if self.snapshot.has_entry(item.path) else None)
                    written.extend(copied)
                else:
                    payload = self._rewrite_pac_xml_texture_paths(payload, texture_paths, texture_map)
                    if overrides:
                        from cdmw.services.new_item_texture_overrides import apply_texture_overrides
                        pre_rename_paths = {
                            new_p.replace("\\", "/").casefold(): old_p
                            for old_p, new_p in texture_paths.items()
                        }
                        before_additions = len(self.additions)
                        payload, applied = apply_texture_overrides(
                            self,
                            payload,
                            overrides,
                            pre_rename_paths=pre_rename_paths,
                            fallback_template=self._dds_template_entry(old_pac, family.files),
                        )
                        written.extend(request.path for request in self.additions[before_additions:])
                        overrides_applied |= applied
            else:
                payload = self.snapshot.payload(item.path)
            self.add(self.snapshot.entry(item.path), new_path, payload, f"{role}: {new_path}")
            written.append(new_path)
        missing = [f"{material} {parameter}" for material, parameter, _digest in overrides
                   if (material.strip().casefold(), parameter) not in overrides_applied]
        if missing:
            raise NewItemPlanError("The model no longer has the part a texture override names: "
                                   + ", ".join(missing) + ". Reset it under Appearance > Texture maps.")
        if collision_physics:
            self.summary.append(
                f"mesh physics: the template's collision shape {collision_physics.rsplit('/', 1)[-1]} is copied; its cloth is not"
            )
        if skipped_physics:
            self.summary.append(
                f"mesh physics: the template's {skipped_physics.rsplit('/', 1)[-1]} has a collision layout packages do not carry; "
                "the item goes without one"
            )
        for old_path, data in self.model.side_files.items():
            if not old_path.lower().endswith(".dds"):
                continue
            new_path = texture_paths[old_path]
            template_entry = (
                self.snapshot.entry(old_path)
                if self.snapshot.has_entry(old_path)
                else self._dds_template_entry(old_pac, family.files)
            )
            self.add(template_entry, new_path, data, f"texture: {new_path}")
            written.append(new_path)
        for old_stem, new_stem in self.sheathed_stem_map().items():
            part = next(p for p in self.sheathed_parts() if p.stem == old_stem)
            new_prefab = part.record.cloned(new_stem).prefab_path
            source = self.snapshot.payload(part.prefab_path)
            result = rewrite_prefab_paths_any_length(source, {part.pac_path: pac_map[old_pac]})
            if not result.edits:
                raise NewItemPlanError(f"{part.prefab_path} names no mesh to re-path to the imported model")
            payload = result.data
            if donor is not None:
                payload = self._graft_effect(payload, donor, new_prefab)
            self.add(self.snapshot.entry(part.prefab_path), new_prefab, payload, f"sheathed prefab: {new_prefab} (draws the imported mesh instead of {part.pac_path.rsplit('/', 1)[-1]})")
            written.append(new_prefab)
        self.manifest["model_files"] = written
        self.manifest["sheathed_model"] = self.spec.sheathed_model.value if self.spec.model_source is ModelSource.IMPORTED else None
        self.manifest["material_route"] = self.model.material_route or None
        if self.model.material_route:
            self.summary.append(f"materials: {self.model.material_route}")
        for note in self.model.notes:
            self.summary.append(f"  {note}")
        self.warnings.extend(self.model.warnings)

    def _dds_template_entry(self, old_pac: str, family_files: Sequence[object] = ()):
        """Prefer a real template DDS entry over a .pac entry when registering new .dds files."""
        from cdmw.core.pac_xml_standard_material import find_material_wrappers

        for item in family_files:
            item_path = str(getattr(item, "path", "") or "")
            if item_path.lower().endswith(".pac_xml") and getattr(item, "exists", False) and self.snapshot.has_entry(item_path):
                try:
                    raw = self.snapshot.payload(item_path).decode("utf-8-sig", errors="ignore")
                    for wrapper in find_material_wrappers(raw):
                        for tex_path in wrapper.textures.values():
                            if tex_path.lower().endswith(".dds") and self.snapshot.has_entry(tex_path):
                                return self.snapshot.entry(tex_path)
                except Exception:
                    pass
        for item in family_files:
            if getattr(item, "role", "") == "icon" and getattr(item, "exists", False) and self.snapshot.has_entry(item.path):
                return self.snapshot.entry(item.path)
        return self.snapshot.entry(old_pac)

    def _rewrite_pac_xml_texture_paths(
        self,
        payload: bytes,
        texture_paths: Mapping[str, str],
        texture_map: Mapping[str, str],
    ) -> bytes:
        """Single-pass case-insensitive rewrite of XML texture paths avoiding substring & basename collisions."""
        from cdmw.domain.pac_xml_editor import decode_pac_xml_payload, encode_pac_xml_text

        text, source_format = decode_pac_xml_payload(payload)
        by_full = {
            old_p.replace("\\", "/").casefold(): new_p.replace("\\", "/")
            for old_p, new_p in texture_paths.items()
        }
        full_by_base: dict[str, list[str]] = {}
        for old_p, new_p in texture_paths.items():
            norm_old = old_p.replace("\\", "/")
            base = norm_old.rsplit("/", 1)[-1].casefold()
            full_by_base.setdefault(base, []).append(new_p.replace("\\", "/"))
        unique_full_by_base = {base: vals[0] for base, vals in full_by_base.items() if len(vals) == 1}
        name_map = {k.casefold(): v for k, v in texture_map.items() if "/" not in k}

        def _rewrite_value(raw_val: str) -> str:
            norm_val = raw_val.replace("\\", "/").strip()
            folded = norm_val.casefold()
            if folded in by_full:
                return by_full[folded]
            base = folded.rsplit("/", 1)[-1]
            if base in unique_full_by_base:
                new_full = unique_full_by_base[base]
                if "/" not in norm_val:
                    return new_full.rsplit("/", 1)[-1]
                return new_full
            if base in name_map:
                prefix = norm_val.rsplit("/", 1)[0] + "/" if "/" in norm_val else ""
                return prefix + name_map[base]
            return raw_val

        def replace_attr(match: re.Match[str]) -> str:
            return match.group(1) + match.group(2) + _rewrite_value(match.group(3)) + match.group(4)

        def replace_texture_tag(match: re.Match[str]) -> str:
            return match.group(1) + _rewrite_value(match.group(2)) + match.group(3)

        rewritten = re.sub(
            r'(<ResourceReferencePath_ITexture\b[^>]*\b(?:_path|Path|path)=)(["\'])([^"\']*)(\2)',
            replace_attr,
            text,
            flags=re.IGNORECASE,
        )
        rewritten = re.sub(
            r'(<texture>)([^<]+)(</texture>)',
            replace_texture_tag,
            rewritten,
            flags=re.IGNORECASE,
        )
        return encode_pac_xml_text(rewritten, source_format)

    def _texture_renames(self) -> Mapping[str, str]:
        """texture file name (and full normalized key on collision) -> new file name."""

        stem = self.family.model_stem
        out: Dict[str, str] = {}
        if self.model is None:
            return out
        for old_path in self.model.side_files:
            if not old_path.lower().endswith(".dds"):
                continue
            norm_path = old_path.replace("\\", "/")
            name = norm_path.rsplit("/", 1)[-1]
            lower = name.lower()
            if lower.startswith(stem.lower()):
                new_name = self.new_stem + name[len(stem):]
            else:
                new_name = f"{self.new_stem}_{name}"
            out[norm_path.casefold()] = new_name
            out.setdefault(name, new_name)
        return out

    def plan_icon(self) -> None:
        if self.spec.icon is not IconSource.GENERATED:
            self.manifest["icon"] = None
            return
        if self.icon is None:
            raise NewItemPlanError("the spec asks for a generated icon but no icon was built")
        icon_files = self.family.files_for("icon")
        template_entry = self.snapshot.entry(icon_files[0].path) if icon_files and icon_files[0].exists else None
        if template_entry is None:
            raise NewItemPlanError(f"{self.template.string_key} has no icon file to shape the new one after")
        self.add(template_entry, self.icon.target_path, self.icon.payload_data, f"icon: {self.icon.target_path}")
        self.manifest["icon"] = {"string": self.icon.icon_string, "hash": f"0x{self.icon.icon_hash:08X}", "path": self.icon.target_path, "registered": False}
        # the UI finds an icon by name through ui/xml/texture/cd_item_icon.xml; without a line there the file draws as the bag
        if not self.snapshot.has_entry(ICON_REGISTRY_PATH):
            self.warnings.append(f"No icon registry ({ICON_REGISTRY_PATH}) in the archives; the generated icon will not draw until it is registered there.")
            return
        template_icon = self.family.icon_string or ""
        try:
            registry = add_icon_texture(self.snapshot.payload(ICON_REGISTRY_PATH), self.icon.icon_string, like=template_icon)
        except IconRegistryError as exc:
            raise NewItemPlanError(f"icon registry: {exc}") from exc
        self.patch(self.snapshot.entry(ICON_REGISTRY_PATH), registry, f"icon registry: {self.icon.icon_string} declared in {ICON_REGISTRY_PATH.rsplit('/', 1)[-1]}")
        self.manifest["icon"]["registered"] = True

    def plan_texture_registry(self) -> None:
        """Register every new `.dds` in `meta/0.pathc`: the game looks textures up there first.

        The icon is registered like the template's icon (same header, checked against
        the new file's own header); an imported model's textures under the shipped
        header their DDS header equals. Without a registry in the snapshot the plan
        still builds, with a warning, since a loose mod leaves this to the manager.
        """

        new_dds = [request for request in self.additions if request.path.lower().endswith(".dds")]
        self.manifest["texture_registry"] = []
        if not new_dds:
            return
        table = self.snapshot.pathc
        if table is None:
            for request in new_dds:
                try:
                    validate_dds_payload(request.payload_data)
                except PathcError as exc:
                    raise NewItemPlanError(f"texture {request.path}: {exc}") from exc
            self.warnings.append("No texture registry (meta/0.pathc) was found beside the archives; the new textures will not draw when installed directly until it is rebuilt.")
            return
        icon_files = self.family.files_for("icon")
        template_icon = icon_files[0].path if icon_files and icon_files[0].exists else ""
        registered = []
        for request in new_dds:
            try:
                if self.icon is not None and request.path == self.icon.target_path and template_icon:
                    table = register_texture(table, request.path, like=template_icon, dds_header=request.payload_data,
                                             reference_tables=self.snapshot.dlc_pathcs)
                else:
                    table = register_dds(table, request.path, request.payload_data)
            except PathcError as exc:
                raise NewItemPlanError(f"texture registry: {exc}") from exc
            registered.append(request.path)
        self.meta_files.append(MetaFileWrite(PATHC_RELATIVE_PATH, encode_pathc(table)))
        self.summary.append(f"texture registry: {len(registered)} new texture(s) registered in {PATHC_RELATIVE_PATH}")
        self.manifest["texture_registry"] = registered


def planned_icon_string(spec: NewItemSpec, snapshot: NewItemSnapshot) -> str:
    """The `ItemIcon_Prefab_*` string a generated icon for `spec` is named by."""

    if not spec.stem:
        raise NewItemPlanError("a generated icon needs the spec's stem to be allocated")
    family = snapshot.family(spec.template_key)
    return family.renamed_icon_string(str(spec.stem)) or icon_string_for_stem(str(spec.stem))


def _grow_levels(levels: List[EnchantLevel], level: int, *, what: str) -> List[EnchantLevel]:
    if level < 0:
        raise NewItemPlanError(f"enchant level {level} for {what} is negative")
    if level > len(levels):
        raise NewItemPlanError(f"enchant level {level} for {what} skips level {len(levels)}; levels are added one at a time")
    if level == len(levels):
        if not levels:
            raise NewItemPlanError(f"the template has no enchant level to copy for {what}")
        levels = levels + [next_level_like(levels[-1])]
    return levels


def build_plan(
    spec: NewItemSpec,
    snapshot: NewItemSnapshot,
    *,
    model: Optional[ModelFiles] = None,
    variant_models: Optional[Mapping[tuple, ModelFiles]] = None,
    icon: Optional[NewItemIcon] = None,
    issues: Sequence[ValidationIssue] = (),
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    reserved_item_keys: Sequence[int] = (),
    capture_independent: bool = False,
    identity_bindings: object = None,
) -> NewItemPlan:
    """Compose the plan for an allocated, validated spec."""

    for name in ("item_key", "name_key"):
        if getattr(spec, name) is None:
            raise NewItemPlanError(f"the spec's {name} is not allocated")
    dlc_parts = snapshot.dlc_only_owned_parts(spec.template_key)
    if (spec.needs_new_stem or dlc_parts) and not spec.stem:
        raise NewItemPlanError("the spec needs a stem and none is allocated")
    planner = _Planner(spec=spec, snapshot=snapshot, model=model, icon=icon, on_log=on_log, stop_event=stop_event)
    planner.dlc_parts = dlc_parts
    planner.reserved_item_keys = tuple(reserved_item_keys)
    planner.identity_bindings = identity_bindings
    planner.independent = capture_independent
    from cdmw.services.new_item_variants import prepare_variant_plan
    planner.variant_models = dict(variant_models or {})
    planner.variant_plan = prepare_variant_plan(planner)
    planner.manifest.update({
        "template_key": int(spec.template_key),
        "item_key": int(spec.item_key),
        "internal_name": spec.internal_name,
        "stem": spec.stem,
        "model_source": spec.model_source.value,
        "icon_source": spec.icon.value,
    })
    try:
        from cdmw.services.new_item_body_visibility import prepare_body_visibility
        try:
            planner.body_visibility_plan = prepare_body_visibility(planner)
        except ValueError as exc:
            raise NewItemPlanError(f"Cannot prepare equipment visibility rules: {exc}") from exc
        for step, label in (
            (planner.plan_strings, "strings"), (planner.plan_part_prefabs, "part prefabs"), (planner.plan_enhancements, "enhancement rows"),
            (planner.plan_acquisition, "reward acquisition"), (planner.plan_item_row, "item row"),
            (planner.plan_item_groups, "item groups"), (planner.plan_store, "store"), (planner.plan_names, "names"),
            (planner.plan_model_files, "model files"), (planner.plan_bone_offsets, "bone offsets"),
            (planner.plan_skeleton_edits, "skeleton edits"),
            (planner.plan_icon, "icon"), (planner.plan_texture_registry, "texture registry"),
            (planner.plan_table_edits, "game table edits"),
            (planner.plan_cdpatch_companions, ".cdpatch companions"),
        ):
            planner.check()
            planner.log(f"Planning {label}...")
            step()
        from cdmw.services.new_item_eye_cover_overlap import plan_eye_cover_overlap
        plan_eye_cover_overlap(planner)
    except NewItemSnapshotError as exc:
        raise NewItemPlanError(str(exc)) from exc
    loose: Dict[str, bytes] = dict(snapshot.base_payloads)
    loose.update({request.entry.path.replace("\\", "/"): bytes(request.payload_data) for request in planner.patches})
    for request in planner.additions:
        loose[request.path] = bytes(request.payload_data)
    planned = {request.entry.path.lower() for request in planner.patches} | {request.path.lower() for request in planner.additions}
    for path, data in snapshot.base_payloads.items():
        if path.lower() in planned:
            continue
        if path.lower() in snapshot.base_added_paths:
            planner.additions.append(ArchiveAddRequest.from_template(snapshot.entry(path), path, data))
        elif snapshot.has_entry(path):
            planner.patch(snapshot.entry(path), data, f"Preserve base payload: {path}")
        else:
            planner.add(snapshot.iteminfo.payload_entry, path, data, f"Preserve added base payload: {path}")
    revision = snapshot.provenance.capture() if snapshot.provenance else None
    planner.manifest["sources"] = revision.manifest() if revision else []
    planner.manifest["tables"] = {name: pair.descriptor for name, pair in (
        ("iteminfo", snapshot.iteminfo), ("stringinfo", snapshot.stringinfo),
        ("storeinfo", snapshot.storeinfo), ("itemgroupinfo", snapshot.itemgroupinfo),
        ("multichangeinfo", snapshot.multichange)) if pair is not None}
    for index in snapshot._authoring_indexes.values():
        for name,pair in getattr(index,"pairs",{}).items():
            planner.manifest["tables"][name] = pair.descriptor
        if getattr(index,"pair",None) is not None:
            planner.manifest["tables"]["partprefabdyeslotinfo"] = index.pair.descriptor
    planner.manifest["generation"] = "current" if snapshot.sources and snapshot.sources.static_layout else "legacy"
    planner.manifest["previous_items"] = list(snapshot.base_manifest.get("previous_items", ()))
    if snapshot.base_manifest.get("item_key"):
        planner.manifest["previous_items"].append(dict(snapshot.base_manifest, previous_items=[]))
    from cdmw.domain.new_item.allocation import DEFAULT_ITEM_KEY_RANGE

    inherited = tuple(
        f"{snapshot.item_display_names().get(key) or snapshot.rows[key].string_key} (item {key})"
        for key in sorted(snapshot.rows) if key in DEFAULT_ITEM_KEY_RANGE
    ) if not snapshot.base_payloads else ()
    if inherited:
        planner.warnings.append(
            "The source item table already contains custom items: " + ", ".join(inherited) + ". "
            "Their records would be included in the exported tables. To create a separate mod, "
            "unmount existing item mods and read the archives again before building the plan. "
            "To extend a mod folder, select it with Add to existing mod. "
            f"Source: {snapshot.iteminfo.payload_entry.pamt_path}"
        )
    result = NewItemPlan(
        spec=spec,
        patches=tuple(planner.patches),
        additions=tuple(planner.additions),
        loose_files=loose,
        new_paths=tuple(request.path for request in planner.additions),
        summary_lines=tuple(planner.summary),
        warnings=tuple(planner.warnings),
        manifest=dict(planner.manifest),
        issues=tuple(issues),
        meta_files=tuple(planner.meta_files),
        source_revision=revision,
        unselected_source_items=inherited,
        independent_inputs=(model, dict(variant_models or {}), bytes(icon.payload_data) if icon else None) if capture_independent else None,
    )
    if capture_independent:
        from cdmw.services.independent_item_package import audit_plan
        assessment = audit_plan(result, snapshot, stop_event=stop_event)
        from cdmw.services.independent_item_references import STOCK_DANGLING_NOTE
        # Say in the plan review (and through MCP) which shipped references the package leaves as they are.
        warnings = list(result.warnings)
        for note in getattr(assessment, "unresolved", ()):
            if note.startswith(STOCK_DANGLING_NOTE):
                missing = note[len(STOCK_DANGLING_NOTE) + 2:].split(" in ", 1)[0]
                if not any(missing in warning for warning in warnings):
                    warnings.append(note)
        result = replace(result, source_revision=snapshot.provenance.capture() if snapshot.provenance else None,
                         reference_assessment=assessment, warnings=tuple(warnings))
    return result


def model_files_from_import(result: object, *, family: ItemModelFamily) -> ModelFiles:
    """Read a Builder result (`MeshImportPreviewResult`) into :class:`ModelFiles`.

    `rebuilt_data` is the mesh; each supplemental spec is taken by its target path,
    from `payload_data` when the import carried the bytes and from `source_path`
    otherwise. Only the family's own sidecar and `.dds` textures are kept; anything
    else the import produced is reported through the returned object's side files
    being absent, and the planner warns about the sidecar it fell back on.
    """

    data = bytes(getattr(result, "rebuilt_data", b"") or b"")
    if not data:
        raise NewItemPlanError("the imported build carries no rebuilt mesh data")
    side: Dict[str, bytes] = {}
    pac_xml_paths = {item.path.lower() for item in family.files_for("pac_xml")}
    for spec in tuple(getattr(result, "supplemental_file_specs", ()) or ()):
        target = str(getattr(spec, "target_path", "") or "").replace("\\", "/").strip("/")
        if not target:
            continue
        lower = target.lower()
        if not (lower.endswith(".dds") or lower in pac_xml_paths):
            continue
        payload = bytes(getattr(spec, "payload_data", b"") or b"")
        if not payload:
            source = getattr(spec, "source_path", None)
            if source is not None and Path(source).is_file():
                payload = Path(source).read_bytes()
        if payload:
            side[target] = payload
    lines = tuple(str(line).strip() for line in getattr(result, "summary_lines", ()))
    cloth_profile = getattr(result, "cloth_profile_edit", None)
    if cloth_profile is not None:
        from cdmw.services.new_item_cloth_guides import assign_cloth_profile
        sidecars = [path for path in side if path.lower() in pac_xml_paths]
        if not sidecars:
            raise NewItemPlanError("the imported build carries no material file to give its new cloth a profile")
        try:
            for path in sidecars:
                side[path] = assign_cloth_profile(side[path], cloth_profile[0], cloth_profile[1])
        except ValueError as exc:
            raise NewItemPlanError(str(exc)) from exc
    return ModelFiles(
        pac_data=data, side_files=side,
        notes=tuple(line for line in lines if line.startswith(("Skin weights ", "Cloth paint:"))),
        warnings=tuple(line.removeprefix("Warning: ") for line in lines if line.startswith("Warning: skin weights ")),
        palette_extension=getattr(result, "palette_extension", None),
        skeleton_edit=getattr(result, "skeleton_edit", None),
        cloth_painted=getattr(result, "cloth_paint_report", None) is not None,
        cloth_profile=cloth_profile,
    )


__all__ = [
    "ModelFiles",
    "NewItemPlan",
    "NewItemPlanError",
    "build_plan",
    "model_files_from_import",
    "planned_icon_string",
]
