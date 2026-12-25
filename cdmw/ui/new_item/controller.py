"""The New Item Studio's controller: holds the draft, talks to the service, owns the worker.

The panels never touch the service or the archives. They edit the draft and ask the
controller for facts about the template; the controller runs the snapshot, the plan,
the export and the install through :mod:`cdmw.workers.new_item_workers` on one owned
thread at a time, and reports back through signals. Nothing here writes to the game
except `start_install`, which goes through `ArchiveMutationService`.
"""

from __future__ import annotations

import copy
import threading
from dataclasses import replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, QThread, Qt, QTimer, Signal

from cdmw.services.new_item_snapshot import LocalizationEntry, LocalizationTable
from cdmw.services.new_item_template_search import search_template_options
from cdmw.domain.cancellation import RunCancelled, raise_if_cancelled
from cdmw.domain.new_item.rules import ValidationIssue, has_errors
from cdmw.domain.new_item.spec import IconSource, ItemGroupsChoice, ModelSource, NewItemSpec
from cdmw.models import ArchiveEntry
from cdmw.ui.new_item.blender_setting import blender_for_fbx
from cdmw.ui.new_item.model_import import (
    ModelImportSource,
    ModelPlacement,
    bake_mesh,
    build_placed_import,
    fbx_needing_blender,
    fbx_needs_blender_message,
    fitted_placement,
    load_model_import_source,
    mesh_bounds,
    mesh_centroid,
    prepare_model_import_mesh_edit,
)
from cdmw.services.effect_catalogue import EffectCatalogue
from cdmw.services.new_item_baseline import baseline_facts, baseline_lines
from cdmw.services.new_item_materials import glow_preview_mesh
from cdmw.services.new_item_planning import NewItemPlan, NewItemPlanError
from cdmw.services.new_item_service import NewItemInstallRefused, NewItemService
from cdmw.services.new_item_snapshot import NewItemSnapshot, NewItemSnapshotError
from cdmw.ui.new_item.controller_model_mixin import NewItemModelControllerMixin
from cdmw.ui.new_item.controller_preview_mixin import NewItemPreviewControllerMixin
from cdmw.ui.new_item.controller_task_mixin import NewItemTaskControllerMixin
from cdmw.ui.new_item.controller_variant_mixin import NewItemVariantControllerMixin
from cdmw.ui.new_item.controller_continue_mixin import NewItemContinueControllerMixin
from cdmw.ui.new_item.effect_workspace_controller import NewItemEffectWorkspaceControllerMixin
from cdmw.ui.new_item.state import (
    NewItemDraft, StatGrid, copied_draft, glow_choice, has_item_work, has_template_work, spec_from_draft, stat_grid_for,
    status_label, with_template,
)
from cdmw.workers.effect_catalogue_worker import EffectCatalogueIndexLane
from cdmw.workers.new_item_cleanup_worker import ModelSourceCleanupLane
from cdmw.workers.new_item_template_search import TemplateSearchLane
from cdmw.workers.new_item_template_selection import TemplateSelectionLane
from cdmw.workers.new_item_lookup import NewItemLookupLane
from cdmw.workers.new_item_workers import export_task, plan_task, snapshot_task
from cdmw.workers.utility_workers import UtilityWorker

class NewItemStudioController(
    NewItemContinueControllerMixin,
    NewItemVariantControllerMixin,
    NewItemPreviewControllerMixin,
    NewItemModelControllerMixin,
    NewItemTaskControllerMixin,
    NewItemEffectWorkspaceControllerMixin,
    QObject,
):
    busy_changed = Signal(bool)
    operation_progress = Signal(str, int, int, str)
    log_message = Signal(str)
    status_message = Signal(str, bool)
    snapshot_ready = Signal()
    snapshot_failed = Signal(str)
    template_changed = Signal(object)
    #: the latest template request could not be prepared (the message says why)
    template_failed = Signal(str)
    template_search_ready = Signal(object)
    plan_ready = Signal(object)
    plan_failed = Signal(str, object)
    plan_invalidated = Signal()
    export_finished = Signal(object)
    model_changed = Signal(object)
    #: a model file was read for the studio (a ModelImportSource), or discarded (None)
    model_import_changed = Signal(object)
    installed_reference_changed = Signal(object)
    installed_reference_failed = Signal(str)
    #: a model file was not read, with the reason: the step says so where the reader is,
    #: since the window's status line is not where they are looking
    model_import_failed = Signal(str)
    #: the skeleton edits imports weight against changed (a tuple of recipes, one per rig)
    skeleton_edit_changed = Signal(object)
    #: the current variant's skeleton was read for the Add Bones dialog: (pab bytes, pab path)
    rig_source_ready = Signal(object)
    #: placement conversion failed; keep the reason beside Apply placement
    model_apply_failed = Signal(str)
    #: an imported model accepted one stable Mesh Editor revision
    model_part_edit_finished = Signal(object)
    #: the Mesh Editor revision could not be captured or prepared
    model_part_edit_failed = Signal(str)
    #: the imported model's placement over the template moved (a ModelPlacement)
    model_placement_changed = Signal(object)
    effect_catalogue_ready = Signal()
    effect_catalogue_progress = Signal(int, int, str)
    effect_catalogue_failed = Signal(str)
    effect_changed = Signal(object)
    effect_compatibility_ready = Signal()
    preview_lighting_changed = Signal(str)
    authoring_index_ready = Signal(str, object)
    authoring_index_failed = Signal(str, str)
    variant_about_to_change = Signal(object)
    variant_changed = Signal(object)
    transparency_mask_changed = Signal()

    def __init__(
        self,
        *,
        service: Optional[NewItemService] = None,
        read_entry: Optional[Callable[[ArchiveEntry], bytes]] = None,
        synchronous: bool = False,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.service = service or NewItemService()
        self._read_entry = read_entry
        self._synchronous = bool(synchronous)
        self.snapshot: Optional[NewItemSnapshot] = None
        self._snapshot_error = ""
        self._perk_texts: tuple[LocalizationTable, Mapping[str, LocalizationEntry]] | None = None
        #: A mod folder to plan on top of, so a second item joins the first one's tables
        #: instead of replacing them. None plans against the archives.
        self.mod_base_folder: Optional[Path] = None
        #: The game's own character for the placement viewport, read once per player rig.
        #: A cached None means that rig was absent and the placement service uses a stand-in.
        self._character_references: Dict[str, object] = {}
        #: (template key, explicit preview rig or "", held character), so opening the
        #: placement workspace again does not re-read the prefab
        self._held_character: tuple = ()
        #: (template key, its material part names), read once per template
        self._material_parts: tuple = ()
        self.draft = NewItemDraft()
        self.independent_mode = False
        self.plan: Optional[NewItemPlan] = None
        self._draft_revision = 0
        self._plan_revision = -1
        self.model_result: object | None = None
        self.model_entry: Optional[ArchiveEntry] = None
        self.model_scene: object | None = None
        #: the model file read for the studio's own placement, and where it sits
        self.model_import: Optional[ModelImportSource] = None
        self.installed_reference: Optional[ModelImportSource] = None
        #: bones appended to the template's rigs for imported weights (SkeletonEditRecipe, one per rig)
        self.skeleton_edits: tuple = ()
        self.model_placement: ModelPlacement = ModelPlacement()
        self._active_variant = None
        self._variant_states = {}
        #: variant identity -> (id of the snapshot read, clothing layers its shrink rule cuts)
        self._visibility_layers = {}
        #: identity -> the component's state before Hide in export, for Show in export
        self._hidden_restore = {}
        #: template key -> {model path: (component name, shrink tag)} read from its prefabs
        self._component_facts = {}
        self._task_source_leases = []
        #: a skeleton edit changed while a task ran; weight the import again once idle
        self._reweight_pending = False
        self.busy_changed.connect(self._run_pending_reweight)
        #: (import, transform) whose placement is applied once its weights are sampled there
        self._apply_after_skinning = None
        self.busy_changed.connect(self._run_pending_model_apply)
        from cdmw.ui.preview.preview_settings_hub import preview_settings_hub
        hub = preview_settings_hub()
        self.preview_lighting_preset = str((hub.values() if hub is not None else {}).get(
            "lighting_preset", "neutral_studio"))
        #: the template's decoded preview (textures resolved), kept for the current template so
        #: a re-fit or an import does not decode it again (the worker fills it)
        self._template_models: Dict[tuple, object] = {}
        self._template_parts = {}
        self._template_shader_options = {}
        self._template_no_glow = {}
        self._template_no_colour = {}
        self._template_shader_authored = {}
        self._template_translucency = {}
        self._template_textures = {}
        self._template_request = None
        self._template_selection_lane = TemplateSelectionLane(synchronous=self._synchronous, parent=self)
        self._template_selection_lane.completed.connect(self._template_prepared)
        self._template_selection_lane.failed.connect(self._template_failed)
        self._thread: Optional[QThread] = None
        self._worker: Optional[UtilityWorker] = None
        self._on_done: Optional[Callable[[object], None]] = None
        self._on_error: Optional[Callable[[str], None]] = None
        self._on_cancel: Optional[Callable[[], None]] = None
        self._lane: str = ""
        self._cancel_requested_lane: str = ""
        self._shutdown_requested = False
        self._lookup_lanes = []
        self._model_cleanup_lane = ModelSourceCleanupLane(synchronous=self._synchronous, parent=self)
        #: What every shipped effect is made of, once indexed (a minute, cached on disk).
        self.effect_catalogue: Optional[EffectCatalogue] = None
        self._effect_target_compatibility_cache: Dict[tuple, object] = {}
        self._effect_compatibility_pending = {}
        self._effect_compatibility_lane = NewItemLookupLane(parent=self)
        self._effect_compatibility_lane.completed.connect(self._effect_compatibilities_ready)
        self._effect_compatibility_lane.failed.connect(self._effect_compatibilities_failed)
        #: Where the catalogue cache lives; None keeps it in memory only.
        self.effect_cache_path: Optional[Path] = None
        self._effect_lane = EffectCatalogueIndexLane(synchronous=self._synchronous, parent=self)
        self._effect_lane.log_message.connect(self.log_message.emit)
        self._effect_lane.progress.connect(self.effect_catalogue_progress.emit)
        self._effect_lane.failed.connect(self.effect_catalogue_failed.emit)
        self._effect_lane.completed.connect(self._publish_effect_catalogue)
        self._template_search_lane = TemplateSearchLane(synchronous=self._synchronous, parent=self)
        self._template_search_lane.completed.connect(self._publish_template_search)
        self._template_search_lane.failed.connect(self.log_message.emit)
        #: The draft and model as this item was started or opened, to tell what was changed since.
        self._work_start = NewItemDraft()
        self._work_start_model: object | None = None
        #: Identities this studio has already handed out but the snapshot may not see: a
        #: plan built earlier, or an item written as a loose mod rather than installed.
        #: Without them a second item would take the first one's key and stem, and
        #: installing it would overwrite the first. Kept across sessions in the settings.
        self.issued_keys: set = set()
        self.issued_stems: set = set()
        #: whether those identities are kept across sessions; the app turns it on, so a
        #: test never reads or writes the user's settings
        self._persist_identities = False

    # ------------------------------------------------------------------ facts

    @property
    def busy(self) -> bool:
        return self._thread is not None

    def create_lookup_lane(self):
        from shiboken6 import isValid

        self._lookup_lanes = [existing for existing in self._lookup_lanes if isValid(existing)]
        lane = NewItemLookupLane(synchronous=self._synchronous, parent=self)
        self._lookup_lanes.append(lane)
        return lane

    @property
    def ready(self) -> bool:
        return self.snapshot is not None

    @property
    def has_current_plan(self) -> bool:
        return self.plan is not None and self._plan_revision == self._draft_revision

    def _mark_work_start(self) -> None:
        self._work_start, self._work_start_model = copied_draft(self.draft), self.model_result

    def _has_model_work(self) -> bool:
        return self.model_import is not None or self.model_result is not self._work_start_model or bool(self.skeleton_edits)

    @property
    def has_template_work(self) -> bool:
        """Whether choosing another template would clear something the user made."""

        return self.draft.template_key is not None and (
            self._has_model_work() or has_template_work(self.draft, self._work_start))

    @property
    def has_item_work(self) -> bool:
        """Whether opening another item would lose something the user made."""

        return self._has_model_work() or has_item_work(self.draft, self._work_start)

    def invalidate_plan(self) -> None:
        """Advance draft authority and make every older or in-flight plan unusable."""

        if self._lane == "transparency_mask":
            self.cancel_operation("transparency_mask")
        self._draft_revision += 1
        self._plan_revision = -1
        self.plan = None
        self._sync_variant_state()
        self.plan_invalidated.emit()

    def set_preview_lighting_preset(self, preset: object) -> None:
        """Share a renderer-only lighting choice across this Studio session."""

        from cdmw.models import normalize_lighting_preset

        normalized = normalize_lighting_preset(preset)
        if normalized == self.preview_lighting_preset:
            return
        self.preview_lighting_preset = normalized
        # Stored with every other viewport's lighting, not only for this session.
        from cdmw.ui.preview.preview_settings_hub import preview_settings_hub
        hub = preview_settings_hub()
        if hub is not None:
            hub.update(lighting_preset=normalized)
        self.preview_lighting_changed.emit(normalized)

    def _cleanup_model_source(self, source: Optional[ModelImportSource]) -> None:
        self._model_cleanup_lane.retire(source)

    def template_options(self, text: str = "", *, limit: Optional[int] = 60) -> List[Tuple[int, str, str, str]]:
        """(key, internal name, item name, equip type) for matching equipment."""

        if self.snapshot is None:
            return []
        return search_template_options(self.snapshot.template_search_catalogue(), text, limit=limit)

    def request_template_search(self, text: str, *, group_key=None, sort_column=-1, descending=False, debounce=True,
                                wearer_kinds=None) -> None:
        if self._shutdown_requested:
            return
        if self.snapshot is None:
            self._template_search_lane.cancel()
            self.template_search_ready.emit([])
            return
        self._template_search_lane.request(
            self.snapshot.template_search_catalogue(), text,
            group_key=group_key, sort_column=sort_column, descending=descending,
            debounce_ms=150 if debounce else 0, wearer_kinds=wearer_kinds,
        )

    def _publish_template_search(self, catalogue, options) -> None:
        if self.snapshot is not None and catalogue is self.snapshot.template_search_catalogue():
            self.template_search_ready.emit(options)

    def template_name(self) -> str:
        """The template's internal name, or "" before one is chosen."""

        if self.snapshot is None or self.draft.template_key is None:
            return ""
        row = self.snapshot.rows.get(int(self.draft.template_key))
        return row.string_key if row is not None else ""

    def template_has_sheathed_variant(self) -> bool:
        """Whether the chosen template exposes an alternate ``_IN`` visual part.

        The Model option that clones an imported model into that part is useful
        only for templates that actually have one. Armour, accessories and equipment
        without a sheathed/holstered state should not be shown a no-op weapon control.
        """

        if self.snapshot is None or self.draft.template_key is None:
            return False
        try:
            family = self.snapshot.family(self.draft.template_key)
        except Exception:  # noqa: BLE001 - an unresolved family has no usable variant
            return False
        from cdmw.services.new_item_effect_targets import is_sheathed_family_part

        return any(is_sheathed_family_part(part) for part in family.borrowed_parts)

    def template_has_model_physics(self) -> bool:
        """Whether the chosen model family has cloth/collision data to preserve."""

        if self.snapshot is None or self.draft.template_key is None:
            return False
        try:
            family = self.snapshot.family(self.draft.template_key)
        except Exception:  # noqa: BLE001 - an unresolved family exposes no option
            return False
        return any(item.exists for item in family.files_for("hkx"))

    def suggest_internal_name(self) -> str:
        """`<Template>_New`, or `_New2`, `_New3`... until no shipped item has the name."""

        template = self.template_name()
        if not template or self.snapshot is None:
            return ""
        taken = {row.string_key.casefold() for row in self.snapshot.rows.values()}
        for index in range(1, 100):
            candidate = f"{template}_New" if index == 1 else f"{template}_New{index}"
            if candidate.casefold() not in taken:
                return candidate
        return ""

    def suggest_identity_allocations(self) -> Tuple[Optional[int], Optional[str]]:
        """The key and, when needed, stem automatic planning would choose now.

        Identity controls use this only to seed an explicit manual override. The
        allocation remains owned by :class:`NewItemService`, including the identities
        reserved by earlier plans that the archive snapshot cannot see yet.
        """

        if self.snapshot is None or self.draft.template_key is None:
            return None, None
        try:
            unallocated = replace(
                self.current_spec(),
                item_key=None,
                stem=None,
                name_key=None,
                desc_key=None,
            )
            kept_key, kept_stem, _perks = self.kept_identity()
            allocated = self.service.allocate(
                unallocated,
                self.snapshot,
                reserved_keys=self.issued_keys - {kept_key},
                reserved_stems=self.issued_stems - {kept_stem},
                kept_identity=(kept_key, kept_stem),
            )
        except (NewItemPlanError, ValueError):
            return None, None
        return allocated.item_key, allocated.stem

    def template_summary(self) -> Tuple[str, ...]:
        if self.snapshot is None or self.draft.template_key is None:
            return ()
        row = self.snapshot.row(self.draft.template_key)
        facts = self.service.build_context(self.snapshot, row.key).template
        lines = [
            f"{row.string_key} (item {row.key}), {facts.equip_type_name or 'no equip type'}, item type {row.item_type}",
            f"{len(row.enchant_levels)} enchant level(s), {len(row.price_list)} price entr(ies), stack {row.max_stack_count}",
        ]
        if self.ship_template_key() is not None:
            from cdmw.services.new_item_ship_parts import SHIP_ROUTE_REFUSAL

            lines.append(SHIP_ROUTE_REFUSAL)
            return tuple(lines)
        try:
            family = self.snapshot.family(row.key)
            lines.append(f"model {family.model_stem}: owns {', '.join(family.owned_stems) or 'nothing'}; borrows {', '.join(family.borrowed_stems) or 'nothing'}")
            missing = [item.path for item in family.missing_files]
            if missing:
                lines.append(f"missing family files: {', '.join(missing)}")
            lines.extend(baseline_lines(baseline_facts(family, self.snapshot.payload)))
        except Exception as exc:  # noqa: BLE001 - shown, not raised
            lines.append(f"model family: {exc}")
        groups = facts.item_group_keys
        lines.append(f"in {len(groups)} item group(s)")
        return tuple(lines)

    def stat_grid(self, draft: Optional[NewItemDraft] = None) -> Optional[StatGrid]:
        draft = self.draft if draft is None else draft
        if self.snapshot is None or draft.template_key is None:
            return None
        row = self.snapshot.row(draft.template_key)
        return stat_grid_for(
            row,
            self.snapshot.status_names,
            self.snapshot.item_names(),
            extra_status_keys=draft.extra_stat_keys,
            extra_price_keys=tuple(sorted(draft.price_values)),
        )

    def status_choices(self) -> Tuple[Tuple[int, str, bool], ...]:
        """Every StatusInfo entry as (key, label, carried by shipped equipment): the ones
        some shipped weapon or armour ladder carries first, then the rest by name."""

        if self.snapshot is None:
            return ()
        carried = self._equipment_status_keys()
        out = [(int(key), status_label(name), int(key) in carried) for key, name in self.snapshot.status_names.items()]
        return tuple(sorted(out, key=lambda item: (not item[2], item[1].casefold())))

    def _equipment_status_keys(self) -> frozenset:
        source, cached = getattr(self, "_equipment_status_cache", (None, frozenset()))
        if self.snapshot is not None and source is self.snapshot:
            return cached
        keys = set()
        if self.snapshot is not None:
            for row in self.snapshot.rows.values():
                if not self.snapshot.equip_type_name(row):
                    continue
                for level in row.enchant_levels:
                    for stat in level.stats:
                        keys.add(int(stat.status_key))
        cached = frozenset(keys)
        self._equipment_status_cache = (self.snapshot, cached)
        return cached

    def status_value_range(self, status_key: int):
        """What shipped equipment carries for one stat: `(entries, low, median, high)`,
        or None when no shipped row carries it.

        The studio will happily write any i32 into a stat it adds, and a value the game
        never sees on that stat is where an item goes strange in play: `AttackSpeedRate`
        runs 30,000,000 to 90,000,000 on the five shipped rows that carry it, so the
        1,000 the spin box used to start at is three orders of magnitude out. The whole
        corpus is measured in about half a second, so this is read from the rows rather
        than guessed.
        """

        if self.snapshot is None:
            return None
        return self.snapshot.status_value_ranges().get(int(status_key))

    def store_names(self) -> Tuple[str, ...]:
        return tuple(sorted(store.name for store in self.snapshot.stores)) if self.snapshot else ()

    def store_choices(self) -> Tuple[Tuple[str, str, int, bool], ...]:
        """Every store as (name, label, buyable line count, is the player's camp), the camp
        first, then the rest by name; a label reads "Store_Del_Equipment  (Equipment, 41 lines)"."""

        if self.snapshot is None:
            return ()
        out = []
        for store in self.snapshot.stores:
            name = str(store.name)
            parts = name.split("_")
            camp = len(parts) > 1 and parts[1].lower() == "camp"
            kind = parts[-1] if len(parts) > 2 else (parts[1] if len(parts) > 1 else name)
            count = len(store.buyable_entries)
            place = "your camp (base)" if camp else (parts[1] if len(parts) > 2 else "")
            lines = f"{count} line(s)" if count else "no lines yet"
            label = f"{name}  ({', '.join(item for item in (place, kind) if item)}, {lines})"
            out.append((name, label, count, camp))
        return tuple(sorted(out, key=lambda item: (not item[3], item[0].casefold())))

    def shop_choices(self) -> Tuple[object, ...]:
        """Every store that sells something as a :class:`~cdmw.ui.new_item.shop_picker.ShopChoice`.

        A new line copies one the store has and a replaced one must exist, so the 37 stores
        with nothing to buy (contact offices, the camp's barber) cannot take an item.
        """

        from cdmw.ui.new_item.shop_picker import describe_shop

        if self.snapshot is None:
            return ()
        choices = []
        for store in self.snapshot.stores:
            if not store.buyable_entries:
                continue
            names = tuple(name for _key, name, _requirement in self.store_stock(str(store.name)))
            choices.append(describe_shop(str(store.name), len(store.buyable_entries), names))
        return tuple(choices)

    def has_store(self, store_name: str) -> bool:
        if self.snapshot is None or not store_name:
            return False
        return any(store.name == store_name for store in self.snapshot.stores)

    def store_stock(self, store_name: str) -> Tuple[Tuple[int, str, str], ...]:
        """(item key, internal name, unlock requirement item name or "") per buyable line."""

        if self.snapshot is None:
            return ()
        try:
            store = self.snapshot.store(store_name)
        except NewItemSnapshotError:
            return ()
        names = []
        for entry in store.entries:
            if not entry.is_buyable:
                continue
            row = self.snapshot.rows.get(entry.item_key)
            requirement = ""
            if entry.requirement_item_key is not None:
                unlock = self.snapshot.rows.get(entry.requirement_item_key)
                requirement = unlock.string_key if unlock is not None else str(entry.requirement_item_key)
            names.append((entry.item_key, row.string_key if row is not None else str(entry.item_key), requirement))
        return tuple(names)

    def line_requirement(self, store_name: str, old_item_name: str) -> str:
        for _key, name, requirement in self.store_stock(store_name):
            if name == old_item_name:
                return requirement
        return ""

    def item_groups(self, text: str = "", *, limit: int = 200) -> Tuple[Tuple[int, str], ...]:
        if self.snapshot is None:
            return ()
        needle = str(text or "").strip().casefold()
        out = [(g.key, g.name) for g in self.snapshot.item_groups if not needle or needle in g.name.casefold()]
        return tuple(sorted(out, key=lambda item: item[1].casefold())[:limit])

    def template_group_names(self) -> Tuple[str, ...]:
        if self.snapshot is None or self.draft.template_key is None:
            return ()
        key = self.draft.template_key
        return tuple(g.name for g in self.snapshot.item_groups if key in g.members)

    def applied_item_groups(self) -> Tuple[object, ...]:
        """The groups the new item joins with the draft's current choice."""

        if self.snapshot is None:
            return ()
        choice = self.draft.item_groups
        if choice is ItemGroupsChoice.EXPLICIT:
            wanted = set(self.draft.explicit_item_groups)
            return tuple(group for group in self.snapshot.item_groups if group.key in wanted)
        from cdmw.domain.new_item.groups import ordinary_group

        key = self.draft.template_key
        return tuple(group for group in self.snapshot.item_groups if key in group.members
                     and (choice is ItemGroupsChoice.TEMPLATE or ordinary_group(group)))

    def languages(self) -> Tuple[str, ...]:
        return self.snapshot.languages if self.snapshot else ("eng",)

    def _perk_text_index(self) -> Mapping[str, LocalizationEntry]:
        if self.snapshot is None:
            return {}
        table = self.snapshot.english
        # LocalizationTable is immutable. Reuse its lookup across the catalogue and
        # every tooltip, while a newly loaded table immediately replaces the cache.
        if self._perk_texts is None or self._perk_texts[0] is not table:
            self._perk_texts = (table, table.index())
        return self._perk_texts[1]

    def perk_catalogue(self, text: str = "", *, limit: int = 400) -> Tuple[Tuple[int, str], ...]:
        """(item key, label) for every gem the archives know (embedded socket items and every
        item of their type), by English name."""

        if self.snapshot is None:
            return ()
        needle = str(text or "").strip().casefold()
        english = self._perk_text_index()
        users = self.snapshot.socket_item_users()
        out = []
        for key in self.snapshot.perk_item_keys:
            row = self.snapshot.rows.get(key)
            if row is None:
                continue
            label = self._perk_label(key, row, english, users)
            description_entry = english.get(row.desc_key) if row.desc_key else None
            search_text = " ".join((label, str(row.string_key or ""), str(getattr(description_entry, "text", "") or ""), str(key))).casefold()
            if needle and needle not in search_text:
                continue
            out.append((key, label))
        return tuple(sorted(out, key=lambda item: item[1].casefold())[:limit])

    def perk_label(self, key: int) -> str:
        """One gem's label, read from the row rather than from the (truncated) catalogue."""

        if self.snapshot is None:
            return str(key)
        row = self.snapshot.rows.get(int(key))
        if row is None:
            return str(key)
        return self._perk_label(int(key), row, self._perk_text_index(), self.snapshot.socket_item_users())

    @staticmethod
    def _perk_label(key: int, row, english, users) -> str:
        entry = english.get(row.name_key) if row.name_key else None
        label = str(entry.text) if entry is not None else str(row.string_key)
        return label

    def perk_details(self, key: int) -> str:
        """One perk's localized meaning, category, shipped use and internal identity."""

        if self.snapshot is None:
            return ""
        row = self.snapshot.rows.get(int(key))
        if row is None:
            return ""
        english = self._perk_text_index()
        description_entry = english.get(row.desc_key) if row.desc_key else None
        description = str(getattr(description_entry, "text", "") or "").strip()
        internal = str(row.string_key or "")
        lowered = internal.casefold()
        kind = "Ability" if "item_skill" in lowered else "Stat perk" if "item_stat" in lowered else "Perk"
        users = int(self.snapshot.socket_item_users().get(int(key), 0))
        evidence = f"Used by {users} shipped item(s)." if users else "No shipped item embeds it; treat it as experimental."
        meaning = description or "No localized description is available."
        return f"{kind}. {meaning} {evidence} Internal ID: {internal} ({int(key)})."

    def template_socket_items(self) -> Tuple[int, ...]:
        if self.snapshot is None or self.draft.template_key is None:
            return ()
        return tuple(self.snapshot.row(self.draft.template_key).socket_items)


    def current_spec(self) -> NewItemSpec:
        self._sync_variant_state()
        draft = self.draft
        if self.independent_mode:
            from uuid import uuid4
            if not draft.independent_identity:
                draft.independent_identity = uuid4().hex
            draft = replace(draft, internal_name="CDI_" + draft.independent_identity, item_key=None, stem="")
        return spec_from_draft(draft, self.stat_grid())

    def validate(self) -> Tuple[ValidationIssue, ...]:
        if self.snapshot is None:
            return ()
        try:
            spec = self.current_spec()
        except ValueError:
            return tuple(ValidationIssue(code="authoring.invalid",field=field,message=message)
                         for field,message in self.draft.authoring_errors.items())
        issues = tuple(self.service.validate(spec, self.snapshot))
        if self.item_key_reused():
            issues += (ValidationIssue("item_key.reused", "item_key",
                "CDMW gave this item key to an item it built before. Use it again only for the same item.", "warning"),)
        # A component left out of the export writes hidden geometry, so its import
        # needs no applied placement.
        excluded = set(self.draft.excluded_bindings)
        if (self.draft.model_source is ModelSource.IMPORTED and self.model_import is not None and self.model_result is None
                and self.current_variant_identity() not in excluded):
            issues += (ValidationIssue(
                code="model_placement_not_applied",
                field="model",
                message=f"{self.model_import.label} is imported but its placement is not applied yet: step 3, Apply the placement.",
            ),)
        for identity,state in self._variant_states.items():
            if (state.appearance.custom_model and state.result is None and identity != self.current_variant_identity()
                    and identity not in excluded):
                issues += (ValidationIssue(code="variant_placement_not_applied",field="model",
                    message=f"Apply the imported placement for {state.appearance.model_path} in step 3."),)
        return issues

    def ship_template_key(self) -> Optional[int]:
        """The current template's key when it is a DLC ship part, else None."""

        from cdmw.services.new_item_ship_parts import is_ship_template

        key = getattr(getattr(self, "draft", None), "template_key", None)
        if self.snapshot is None or key is None:
            return None
        return int(key) if is_ship_template(self.snapshot, int(key)) else None

    def refuse_ship_package(self) -> bool:
        """True (and says why) when the current template is a ship part, which never becomes a `.cdmw`."""

        if self.ship_template_key() is None:
            return False
        from cdmw.domain.ship_parts.delivery import CDMW_PACKAGE_REFUSAL

        self.status_message.emit(CDMW_PACKAGE_REFUSAL, True)
        return True
