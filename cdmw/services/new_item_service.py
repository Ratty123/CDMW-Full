"""The New Item Studio's service: snapshot, validate, allocate, plan, export, install.

No Qt here and no direct archive writes: reading goes through
:mod:`cdmw.services.new_item_snapshot`, planning through
:mod:`cdmw.services.new_item_planning`, and installing through
:class:`~cdmw.services.archive_mutation_service.ArchiveMutationService`, which owns
the backup, the checksum chain and the restore. Long calls (the snapshot, a plan
with fourteen language tables, an install with its PAZ checksums) are meant to run
through :mod:`cdmw.workers.new_item_workers`.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from collections.abc import Mapping as ReadOnlyMapping
from types import MappingProxyType
from cdmw.domain.mesh.emission import GlowAnimation

from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Mapping, Optional, Sequence, Tuple

from cdmw.core.item_icon_addition import NewItemIcon, build_new_item_icon
from cdmw.domain.archives.mutation import ArchiveAddRequest, ArchivePatchResult
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.library.item_icons import ITEM_ICON_DEFAULT_BACKGROUND_MODE
from cdmw.domain.new_item.allocation import AllocationError, allocate_item_key, localization_keys, suggest_stem
from cdmw.domain.new_item.rules import NewItemContext, ValidationIssue, has_errors, validate_against_context, validate_spec
from cdmw.domain.new_item.spec import IconSource, NewItemSpec
from cdmw.domain.packages.export_policy import ModPackageExportOptions
from cdmw.models import ArchiveEntry, ModPackageInfo
from cdmw.services.new_item_materials import route_model_files
from cdmw.services.new_item_planning import (
    ModelFiles,
    NewItemPlan,
    NewItemPlanError,
    build_plan,
    model_files_from_import,
    needs_own_parts,
    planned_icon_string,
)
from cdmw.services.new_item_snapshot import NewItemSnapshot, build_context, build_snapshot
from cdmw.services.new_item_effect_targets import EffectTargetCompatibility, inspect_effect_targets

GAME_EXECUTABLE = "CrimsonDesert.exe"

#: The loose-mod layouts the Placement Studio's golden packages established, by manager.
LOOSE_EXPORT_PROFILES: Mapping[str, Mapping[str, object]] = {
    "CDUMM": {"manager_targets": ("cdumm",), "structure": "files_wrapper", "create_manifest_json": True, "create_modinfo_json": True, "create_no_encrypt_file": True, "create_mod_json": False, "kind": "archive_loose_mod"},
    # DMM needs a standalone archive group so it retains newly added paths as well
    # as whole replacement tables. Its group-replacement route drops additions.
    "DMM": {"manager_targets": ("dmm",), "structure": "archive_group", "create_manifest_json": True, "create_modinfo_json": False, "create_no_encrypt_file": False, "create_mod_json": False, "kind": "archive_override_mod"},
}


class NewItemInstallRefused(RuntimeError):
    """Raised when an install must not start: the game is running, or the plan was not confirmed."""


@dataclass(frozen=True, slots=True)
class NewItemExportResult:
    package_root: Path
    manager: str
    payload_paths: Tuple[str, ...]
    new_paths: Tuple[str, ...]
    metadata_files: Tuple[str, ...]
    zip_path: Optional[Path] = None


def game_is_running(image_name: str = GAME_EXECUTABLE) -> bool:
    """Whether the game's executable has a live process (Windows only; False elsewhere)."""

    if os.name != "nt":
        return False
    from cdmw.core.chainner import list_process_ids_by_image_name

    return bool(list_process_ids_by_image_name(image_name))


class _SnapshotEntries(ReadOnlyMapping):
    """Share a private catalogue and copy mutable entry records only on lookup."""

    def __init__(self, source):
        from cdmw.core.archive_resident_index import _SelectedEntries

        if isinstance(source, _SnapshotEntries):
            self._source = source._source
        elif isinstance(source, _SelectedEntries):
            # Keep the resident FAI3 view lazy instead of copying ~2M ArchiveEntry rows.
            self._source = source
        else:
            self._source = MappingProxyType(dict(source))
        self._issued = {}

    def __len__(self):
        return len(self._source)

    def __iter__(self):
        return iter(self._source)

    def __contains__(self, key):
        return key in self._source

    def __getitem__(self, key):
        if key not in self._issued:
            self._issued[key] = replace(self._source[key])
        return self._issued[key]


def _snapshot_view(snapshot, *, freeze=False):
    """Give a request private mutable state and preserve its parsed-source proof."""
    reader = snapshot.read_entry
    if snapshot.provenance is not None and getattr(reader, '__self__', None) is snapshot.provenance:
        reader = snapshot.provenance.reader
    tracker = snapshot.provenance.fork(reader, include_reads=True) if snapshot.provenance is not None else None
    # Tables read later belong to this request alone: another request that found them in a shared
    # map would write a mod that does not say which version of the table it was made from.
    changes = dict(read_entry=tracker.read if tracker is not None else reader, provenance=tracker,
                   _contexts={}, _families={}, _payloads={}, _authoring_indexes={},
                   metadata_pairs=dict(snapshot.metadata_pairs), row_sources=dict(snapshot.row_sources),
                   entries=_SnapshotEntries(snapshot.entries), _index_maps=None)
    for name in ('iteminfo', 'stringinfo', 'storeinfo', 'itemgroupinfo', 'multichange'):
        table = getattr(snapshot, name)
        if table is not None:
            changes[name] = replace(table, payload_entry=replace(table.payload_entry),
                                    header_entry=replace(table.header_entry))
    changes['pappt_entry'] = replace(snapshot.pappt_entry)
    changes['paloc_entries'] = MappingProxyType({key: replace(entry) for key, entry in snapshot.paloc_entries.items()})
    if snapshot.sources is not None:
        changes['sources'] = replace(snapshot.sources,
            tables=MappingProxyType({key: tuple(replace(entry) for entry in pair)
                                     for key, pair in snapshot.sources.tables.items()}),
            localizations=MappingProxyType({key: replace(entry) for key, entry in snapshot.sources.localizations.items()}),
            mount_priorities=MappingProxyType(dict(snapshot.sources.mount_priorities)))
        if getattr(snapshot, '_resident_catalogue', None) is not None:
            changes['_index_maps'] = snapshot._resident_catalogue.index_maps(changes['sources'])
    if freeze:
        for name in ('rows', 'keys_by_name', 'stringinfo_texts', 'status_names', 'equip_type_names',
                     'multichange_rows', '_status_ranges', '_socket_users', '_item_names',
                     '_item_display_names', '_item_localized_names', 'base_payloads', 'base_manifest'):
            value = getattr(snapshot, name)
            if value is not None:
                changes[name] = MappingProxyType(dict(value))
    return replace(snapshot, **changes)


def item_description(spec) -> str:
    """What an item's own mod says it adds; an export into a mod with more items names them all."""

    return f"Adds {spec.internal_name} (item {spec.item_key}) cloned from item {spec.template_key}."


def _every_item(plan: NewItemPlan) -> str:
    """The mod's description, with the items that were already in the mod this one is added to."""

    earlier = [item for item in plan.manifest.get("previous_items", ()) if item.get("internal_name")]
    if not earlier:
        return item_description(plan.spec)
    names = [f"{item['internal_name']} (item {item.get('item_key')})" for item in earlier]
    return "Adds " + ", ".join((*names, f"{plan.spec.internal_name} (item {plan.spec.item_key})")) + "."


@dataclass(slots=True)
class NewItemService:
    settings: object | None = None
    _snapshot_cache: tuple | None = field(default=None, init=False, repr=False)
    _snapshot_cache_lock: object = field(default_factory=threading.RLock, init=False, repr=False)

    # ------------------------------------------------------------------ reading

    def build_snapshot(
        self,
        entries: Iterable[ArchiveEntry],
        *,
        read_entry: Optional[Callable[[ArchiveEntry], bytes]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        entries_by_extension: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        resident_catalogue=None,
        known: Optional[NewItemSnapshot] = None,
    ) -> NewItemSnapshot:
        # Parsed rows belong to a catalogue generation, not a wizard draft.
        # Keep one generation per service and give each request fresh mutable
        # planning caches. SourceTracker still validates actual dependencies.
        cache_key = None
        if resident_catalogue is not None:
            resident_catalogue.validate_sources(stop_event)
            source = resident_catalogue.source
            cache_key = (1, source.index_path, source.fingerprint, read_entry)
            with self._snapshot_cache_lock:
                cached = self._snapshot_cache
            if cached is not None and cached[0] == cache_key and not cached[1].source_files_changed():
                # Equal filesystem stamps do not prove that the cached tables
                # still came from the index currently selecting their payloads.
                cached[1].provenance.validate_indexes(stop_event)
                raise_if_cancelled(stop_event, "New item snapshot cancelled.")
                if on_log is not None:
                    on_log("Reusing the parsed item tables from the current archive catalogue.")
                forked = cached[1].provenance.fork(cached[1].provenance.reader, include_reads=True)
                return replace(
                    cached[1],
                    provenance=forked,
                    read_entry=forked.read,
                    _contexts={},
                    _families={},
                    _payloads={},
                    _authoring_indexes={},
                    metadata_pairs=dict(cached[1].metadata_pairs),
                    row_sources=dict(cached[1].row_sources),
                )
        snapshot = build_snapshot(
            entries,
            read_entry=read_entry,
            on_log=on_log,
            stop_event=stop_event,
            entries_by_normalized_path=entries_by_normalized_path,
            entries_by_basename=entries_by_basename,
            entries_by_extension=entries_by_extension,
            resident_catalogue=resident_catalogue,
            known=known,
        )
        if cache_key is not None:
            cached_provenance = (
                snapshot.provenance.fork(snapshot.provenance.reader, include_reads=True)
                if snapshot.provenance is not None else None
            )
            with self._snapshot_cache_lock:
                self._snapshot_cache = (cache_key, replace(
                    snapshot,
                    provenance=cached_provenance,
                    read_entry=cached_provenance.read if cached_provenance is not None else snapshot.read_entry,
                    _contexts={}, _families={}, _payloads={}, _authoring_indexes={},
                    metadata_pairs=dict(snapshot.metadata_pairs), row_sources=dict(snapshot.row_sources),
                ))
        return snapshot

    def build_context(self, snapshot: NewItemSnapshot, template_key: int) -> NewItemContext:
        return build_context(snapshot, template_key)

    # ------------------------------------------------------------------ rules

    def validate(self, spec: NewItemSpec, snapshot: NewItemSnapshot) -> Tuple[ValidationIssue, ...]:
        """Offline shape rules, then the collision rules against the snapshot."""

        issues = list(validate_spec(spec))
        if not has_errors(issues) and spec.template_key in snapshot.rows:
            issues.extend(validate_against_context(spec, build_context(snapshot, spec.template_key)))
        manifest = snapshot.base_manifest or {}
        in_mod = {str(item.get("internal_name", "")).casefold() for item in (manifest, *manifest.get("previous_items", ()))}
        return tuple(
            replace(issue, message=f"{spec.internal_name} is already in the mod you are adding to. Turn off Add to existing mod "
                                   "to write it again on its own, or give this item another internal name.")
            if issue.code == "internal_name.taken" and str(spec.internal_name).casefold() in in_mod else issue
            for issue in issues)

    def inspect_effect_targets(self, spec: NewItemSpec, snapshot: NewItemSnapshot, *, stop_event=None) -> EffectTargetCompatibility:
        """Read-only compatibility for the prefabs this spec would own."""

        return inspect_effect_targets(snapshot, spec, stop_event=stop_event)

    def allocate(
        self,
        spec: NewItemSpec,
        snapshot: NewItemSnapshot,
        *,
        reserved_keys: Iterable[int] = (),
        reserved_stems: Iterable[str] = (),
        kept_identity: Tuple[Optional[int], str] = (None, ""),
    ) -> NewItemSpec:
        """The spec with item key, stem (when needed) and localisation keys filled in.

        `reserved_keys` and `reserved_stems` are identities the caller has already handed
        out but the snapshot cannot see yet: a plan built earlier in the session, or an
        item written as a loose mod rather than installed. Without them a second item
        would be allocated the first one's key and stem, and installing it would overwrite
        the first.

        `kept_identity` is the (item key, stem) this same item was given by an earlier
        build. It is given them again unless the snapshot has them in use by now.
        """

        try:
            used = set(snapshot.rows) | {int(value) for value in reserved_keys}
            kept_key, kept_stem = kept_identity
            preferred = spec.item_key if spec.item_key is not None or kept_key in used else kept_key
            item_key = allocate_item_key(used, preferred=preferred)
            stem = spec.stem
            if (spec.needs_new_stem or needs_own_parts(spec, snapshot)) and stem is None:
                family = snapshot.family(spec.template_key)
                taken = set(snapshot.pappt.index()) | set(snapshot.stringinfo_texts.values()) | set(snapshot.model_stems)
                taken |= {str(value) for value in reserved_stems if value}
                stem = kept_stem if kept_stem and kept_stem not in taken else suggest_stem(family.model_stem, taken)
        except AllocationError as exc:
            raise NewItemPlanError(str(exc)) from exc
        name_key, desc_key = localization_keys(item_key)
        template = snapshot.row(spec.template_key)
        return spec.with_allocations(
            item_key=item_key,
            stem=stem,
            name_key=name_key,
            desc_key=desc_key if template.desc_offset is not None else spec.desc_key,
        )

    # ------------------------------------------------------------------ planning

    def build_icon(
        self,
        spec: NewItemSpec,
        snapshot: NewItemSnapshot,
        source_path: Path,
        *,
        background_mode: str = ITEM_ICON_DEFAULT_BACKGROUND_MODE,
        on_log: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
    ) -> NewItemIcon:
        """Generate the new item's icon from an image, shaped like the template's icon."""

        family = snapshot.family(spec.template_key)
        icon_files = [item for item in family.files_for("icon") if item.exists]
        if not icon_files:
            raise NewItemPlanError(f"{snapshot.row(spec.template_key).string_key} has no icon file to shape the new one after")
        reference = snapshot.entry(icon_files[0].path)
        return build_new_item_icon(
            source_path=Path(source_path),
            reference_entry=reference,
            reference_payload=snapshot.payload(icon_files[0].path),
            icon_string=planned_icon_string(spec, snapshot),
            background_mode=background_mode,
            existing_paths=snapshot.has_entry,
            on_log=on_log,
            stop_event=stop_event,
        )

    def plan(
        self,
        spec: NewItemSpec,
        snapshot: NewItemSnapshot,
        *,
        model: object | None = None,
        scene: object | None = None,
        variant_models: Optional[Mapping[tuple, object]] = None,
        variant_scenes: Optional[Mapping[tuple, object]] = None,
        icon: Optional[NewItemIcon] = None,
        icon_source_path: Optional[Path] = None,
        icon_data: Optional[bytes] = None,
        reserved_keys: Iterable[int] = (),
        reserved_stems: Iterable[str] = (),
        kept_identity: Tuple[Optional[int], str] = (None, ""),
        on_log: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        capture_independent: bool = False,
    ) -> NewItemPlan:
        """Validate, allocate and compose. `model` is a Builder result or :class:`ModelFiles`.

        A Builder result's materials are written the way `spec.material_route` says;
        the plain-PBR route reads the source's own textures through `scene` (the
        scene import result the Builder ran from) when it is given, and falls back
        to the Builder's textures when it is not. `ModelFiles` retain their authored
        materials; an explicit translucency choice edits only its selected wrappers.

        A generated icon comes either pre-built (`icon`), as the finished icon bytes of an
        item package being continued (`icon_data`), or from `icon_source_path`, which this
        builds through the icon generator first.
        """

        def report(message):
            if on_log is not None:
                on_log(message)
            if on_progress is not None:
                on_progress(0, 0, message)

        raise_if_cancelled(stop_event, "New item plan cancelled.")
        report("Checking plan inputs and archive sources...")
        if model is not None and spec.variants is None and snapshot.sources and snapshot.sources.static_layout:
            from cdmw.domain.new_item.authoring import VariantAppearance
            from cdmw.services.new_item_variants import variant_bindings
            family = snapshot.family(spec.template_key)
            primary = next(((part,path) for part,path in variant_bindings(family)
                            if PurePosixPath(path).stem.casefold()==family.model_stem.casefold()),None)
            if primary is None:
                raise NewItemPlanError("The primary variant's exact model binding is unavailable.")
            part,path = primary
            glow = spec.glow
            appearance = VariantAppearance(part.prefab_path,path,custom_model=True,
                material_route=spec.material_route.value,keep_template_physics=spec.keep_template_physics,
                glow_parts=glow.parts if glow else (),glow_color=glow.color if glow else (1.0,1.0,1.0),
                glow_intensity=glow.intensity if glow else 4.0,
                glow_animation=glow.animation if glow else GlowAnimation(),glow_rgb=glow.rgb if glow else None,shader_controls=spec.shader_controls,
                translucency=spec.translucency, body_visibility=spec.body_visibility, surface_settings=spec.surface_settings)
            spec = replace(spec,variants=(appearance,))
        if snapshot.provenance:
            snapshot.provenance.capture().validate(stop_event)
        issues = self.validate(spec, snapshot)
        if has_errors(issues):
            raise NewItemPlanError("; ".join(issue.message for issue in issues if issue.is_error), issues)
        reserved_keys = tuple(reserved_keys)
        allocated = self.allocate(spec, snapshot, reserved_keys=reserved_keys, reserved_stems=reserved_stems,
                                  kept_identity=kept_identity)
        more = validate_against_context(allocated, build_context(snapshot, allocated.template_key))
        if has_errors(more):
            raise NewItemPlanError("; ".join(issue.message for issue in more if issue.is_error), more)
        files: Optional[ModelFiles] = None
        if allocated.variants is not None:
            # Each builder result must be interpreted against its own target.
            # Running the legacy conversion here would apply the primary rig twice.
            pass
        elif isinstance(model, ModelFiles) and model.baked_appearance is not None:
            from cdmw.services.new_item_planning import require_baked_appearance
            require_baked_appearance(model, allocated.translucency, allocated.surface_settings,
                                     allocated.shader_controls, "The item", glow=allocated.glow,
                                     material_route=allocated.material_route)
            files = model
        elif isinstance(model, ModelFiles):
            from cdmw.services.new_item_translucency import apply_prebuilt_translucency
            files = apply_prebuilt_translucency(model, allocated.material_route, allocated.translucency,
                                               on_log=report, stop_event=stop_event)
        elif model is not None:
            files = model_files_from_import(model, family=snapshot.family(allocated.template_key))
            raise_if_cancelled(stop_event, "New item plan cancelled.")
            files = route_model_files(files, allocated.material_route, result=model, scene=scene, glow=allocated.glow,
                                     translucency=allocated.translucency, on_log=report, stop_event=stop_event)
        elif (allocated.glow is not None or allocated.translucency is not None or allocated.shader_controls
              or allocated.template_transform or allocated.surface_settings):
            from cdmw.services.new_item_template_model import prepare_template_model

            family = snapshot.family(allocated.template_key)
            paths = [item.path for item in family.files_for("pac") if item.exists]
            paths.sort(key=lambda path: PurePosixPath(path).stem.casefold() != family.model_stem.casefold())
            files = prepare_template_model(snapshot, paths, glow=allocated.glow, translucency=allocated.translucency,
                                           shader_controls=allocated.shader_controls,
                                           transform=allocated.template_transform,
                                           surface_settings=allocated.surface_settings, on_log=report,
                                           on_progress=on_progress, stop_event=stop_event)
        if files is not None and model is not None and getattr(model, "baked_appearance", None) is None:
            from cdmw.services.new_item_surface import apply_surface_settings
            files = apply_surface_settings(files, allocated.surface_settings, result=model, scene=scene, stop_event=stop_event)
            from cdmw.services.new_item_shader_controls import apply_shader_controls
            files = apply_shader_controls(files, allocated.shader_controls, result=model, scene=scene, stop_event=stop_event, on_log=report)
        built = icon
        prepared_variants = {}
        if allocated.variants is not None:
            from cdmw.services.new_item_variants import prepare_variant_models
            from cdmw.services.new_item_skinning import resolve_hidden_variant_models
            # Components left out of the export arrive as requests; their hidden
            # geometry is generated here, on the planning worker.
            supplied = resolve_hidden_variant_models(dict(variant_models or {}), snapshot, stop_event=stop_event)
            scenes = dict(variant_scenes or {})
            if model is not None and variant_models is None:
                family = snapshot.family(allocated.template_key)
                primary = next((choice for choice in allocated.variants if choice.custom_model and choice.model_path.rsplit("/",1)[-1].casefold()==family.model_stem.casefold()+".pac"), None)
                if primary is not None and primary.identity not in supplied:
                    supplied[primary.identity] = model
                    if scene is not None:
                        scenes[primary.identity] = scene
            prepared_variants = prepare_variant_models(allocated,snapshot,supplied,scenes,
                on_log=report,on_progress=on_progress,stop_event=stop_event)
        if allocated.icon is IconSource.GENERATED and built is None and icon_data is not None and icon_source_path is None:
            from cdmw.core.item_icon_addition import icon_target_path
            from cdmw.core.stringinfo_table import stringinfo_key
            name = planned_icon_string(allocated, snapshot)
            built = NewItemIcon(name, stringinfo_key(name), icon_target_path(name), bytes(icon_data), None, None)
        if allocated.icon is IconSource.GENERATED and built is None:
            if icon_source_path is None:
                raise NewItemPlanError("the spec asks for a generated icon; give an icon or an image to build one from")
            report("Preparing the item icon...")
            built = self.build_icon(allocated, snapshot, icon_source_path, on_log=report, stop_event=stop_event)
        report("Composing item tables and files...")
        # Both passes read the same template, so most warnings come up in each.
        notes = tuple(dict.fromkeys((*issues, *more)))
        return build_plan(allocated, snapshot, model=files, variant_models=prepared_variants, icon=built, issues=notes, on_log=report, stop_event=stop_event, reserved_item_keys=tuple(reserved_keys), capture_independent=capture_independent)

    # ------------------------------------------------------------------ writing

    def export_loose(
        self,
        plan: NewItemPlan,
        package_root: Path,
        *,
        manager: str = "CDUMM",
        package_info: Optional[ModPackageInfo] = None,
        options: Optional[ModPackageExportOptions] = None,
        create_zip: bool = False,
        replace_existing: bool = True,
        approved_zip_revision: str | None = None,
        approved_revision: str | None = None,
        loose_files: bool = False,
        created_utc: Optional[str] = None,
        stop_event: Optional[threading.Event] = None,
    ) -> NewItemExportResult:
        """Write the plan as a loose mod under `package_root`, in one manager's layout.

        `replace_existing` adds to a mod already in that folder. `approved_revision` is the
        `output_revision` of a folder the user agreed to replace: the new mod takes its
        place and keeps nothing of it.
        """

        from cdmw.core.mod_package import finalize_mod_package_export
        import json

        if not replace_existing and plan.unselected_source_items:
            raise ValueError(
                "Cannot create a separate mod from source tables containing other custom items: "
                + ", ".join(plan.unselected_source_items) + ". "
                "Unmount existing item mods and read the archives again before building the plan, "
                "or rebuild with Add to existing mod."
            )
        if plan.source_revision is not None:
            plan.source_revision.validate(stop_event)

        profile = LOOSE_EXPORT_PROFILES.get(str(manager or "").upper())
        if profile is None and options is None:
            raise ValueError(f"Unknown loose-mod manager profile {manager!r}; one of {', '.join(LOOSE_EXPORT_PROFILES)}")
        root = Path(package_root).expanduser().resolve()

        def write(staging: Path) -> NewItemExportResult:
            (staging / "new-item.json").write_text(json.dumps(dict(plan.manifest), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if str((profile or {}).get("structure") or "") == "archive_group" and options is None:
                result = self._export_archive_group(
                    plan,
                    staging,
                    # A replaced folder hands nothing on: name one that is not there.
                    existing_root=staging / "earlier" if approved_revision else root,
                    manager=manager,
                    package_info=package_info,
                    loose_files=bool(loose_files),
                    created_utc=created_utc,
                    stop_event=stop_event,
                )
                return result
            from cdmw.core.mod_compatibility import capture_patch_compatibility
            try:
                game_root = _package_root_of(plan)
            except NewItemInstallRefused:
                game_root = None
            compatibility = plan.export_compatibility or capture_patch_compatibility(plan.patches, plan.additions,
                game_root=game_root, metadata_files=tuple((item.path, item.payload_data) for item in plan.meta_files),
                dependencies=tuple({"path": row["path"], "sha256": row["sha256"]}
                    for row in plan.manifest.get("sources", ())), stop_event=stop_event)
            payload_paths = []
            for game_path, data in sorted(plan.loose_files.items()):
                raise_if_cancelled(stop_event, "New item export cancelled.")
                target = staging.joinpath(*PurePosixPath(game_path).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                payload_paths.append(game_path)
            info = package_info or ModPackageInfo(
                title=f"New item {plan.spec.internal_name}",
                description=item_description(plan.spec),
            )
            resolved_options = options
            if resolved_options is None:
                resolved_options = ModPackageExportOptions(
                    manager_targets=tuple(profile["manager_targets"]),
                    structure=str(profile["structure"]),
                    create_manifest_json=bool(profile["create_manifest_json"]),
                    create_modinfo_json=bool(profile["create_modinfo_json"]),
                    create_mod_json=bool(profile["create_mod_json"]),
                    create_no_encrypt_file=bool(profile["create_no_encrypt_file"]),
                )
            kind = str((profile or {}).get("kind") or "archive_loose_mod")
            result = finalize_mod_package_export(
                staging,
                info,
                kind=kind,
                payload_paths=payload_paths,
                new_file_paths=list(plan.new_paths),
                options=resolved_options,
                created_utc=created_utc,
                compatibility=compatibility,
                stop_event=stop_event,
            )
            metadata = tuple(sorted(Path(path).name for path in getattr(result, "metadata_files", ()) or ()))
            exported = NewItemExportResult(
                package_root=staging,
                manager=str(manager or "").upper() or "custom",
                payload_paths=tuple(payload_paths),
                new_paths=tuple(plan.new_paths),
                metadata_files=metadata,
            )
            return exported

        return _publish_package_atomically(
            root, write, stop_event=stop_event,
            create_zip=create_zip, replace_existing=replace_existing,
            approved_zip_revision=approved_zip_revision, approved_revision=approved_revision,
            before_publish=(lambda: plan.source_revision.validate(stop_event)) if plan.source_revision is not None else None,
        )

    def _export_archive_group(
        self,
        plan: NewItemPlan,
        root: Path,
        *,
        existing_root: Optional[Path] = None,
        manager: str,
        package_info: Optional[ModPackageInfo] = None,
        loose_files: bool = False,
        created_utc: Optional[str] = None,
        stop_event: Optional[threading.Event] = None,
    ) -> NewItemExportResult:
        """Write the mod folder for DMM: standalone `0036/` archive group or loose files."""

        from cdmw.services.new_item_overlay_export import export_loose_dmm_mod, export_overlay_mod

        info = package_info or ModPackageInfo(
            title=f"New item {plan.spec.internal_name}",
            description=item_description(plan.spec),
        )
        try:
            game_root = _package_root_of(plan)
        except NewItemInstallRefused:
            game_root = None
        source_root = Path(existing_root) if existing_root is not None else root
        has_prior = bool(plan.manifest.get("previous_items") or plan.manifest.get("paintings"))
        if has_prior and (source_root / "manifest.json").is_file():
            # Adding an item or painting does not rename the mod it is added to unless the caller supplied a new title.
            from cdmw.services.dmm_send import existing_mod_title
            existing_title = existing_mod_title(source_root)
            if existing_title and (not plan.manifest.get("paintings") or info.title in ("", "Custom paintings")):
                info = replace(info, title=existing_title)
        if info.description == item_description(plan.spec):
            info = replace(info, description=_every_item(plan))
        group = _existing_archive_group(source_root)
        carried_plan, prior_loose_paths, retired_overlap = _carry_forward_mod_folder(
            plan, source_root, stop_event=stop_event
        )
        targets = None
        needs_dmm_tables = False
        if str(manager or "").upper() == "DMM" and game_root is not None:
            # DMM replaces whole shop and group rows from a mod's table copy, which
            # drops what the DLC adds there, and ignores a DLC table copy entirely, so
            # those additions go to DMM as operations instead of tables.
            from cdmw.services.dmm_dlc_tables import is_operation_table, plan_for_dmm
            needs_dmm_tables = (
                any(is_operation_table(item.entry.path) for item in carried_plan.patches)
                or any(is_operation_table(item.path) for item in carried_plan.additions)
                or any(is_operation_table(path) for path in carried_plan.loose_files)
            )
            if needs_dmm_tables:
                from cdmw.services.independent_item_package import stock_snapshot
                snapshot = stock_snapshot(game_root, stop_event=stop_event)
                read_game = lambda path: snapshot.payload(path) if snapshot.has_entry(path) else None  # noqa: E731
                carried_plan, targets = plan_for_dmm(carried_plan, read_game)
            else:
                targets = []
        dependencies = tuple({"path": row["path"], "sha256": row["sha256"]} for row in plan.manifest.get("sources", ()))
        if needs_dmm_tables and targets is not None:
            # DMM applies the operations to the game's own tables. A plan built on a DMM mod
            # base read those tables with the earlier items' operations applied, and that is
            # not what a later update check finds in the game; record the game's tables.
            import hashlib

            from cdmw.services.dmm_dlc_tables import is_operation_table
            dependencies = tuple(
                dict(row, sha256=hashlib.sha256(read_game(row["path"])).hexdigest())
                if is_operation_table(row["path"]) and row["path"] not in carried_plan.loose_files
                and read_game(row["path"]) is not None else row
                for row in dependencies)
        from cdmw.core.mod_compatibility import capture_patch_compatibility
        compatibility = plan.export_compatibility or capture_patch_compatibility(carried_plan.patches, carried_plan.additions,
            game_root=game_root, metadata_files=tuple((item.path, item.payload_data) for item in carried_plan.meta_files),
            dependencies=dependencies, stop_event=stop_event)
        raise_if_cancelled(stop_event, "New item export cancelled.")
        exporter = export_loose_dmm_mod if loose_files else export_overlay_mod
        written = exporter(
            carried_plan, root,
            title=str(getattr(info, "title", "") or ""),
            description=str(getattr(info, "description", "") or ""),
            author=str(getattr(info, "author", "") or ""),
            version=str(getattr(info, "version", "") or "1.0.0"),
            created_utc=str(created_utc or ""),
            game_root=game_root,
            compatibility=compatibility,
            stop_event=stop_event,
        )
        if targets is not None:
            # Adding to an existing mod keeps the earlier items' operations in its folder:
            # a DMM mod has no shop or group tables for the plan to have read them from,
            # so only this plan's own item is restated.
            from cdmw.services.dmm_dlc_tables import plan_item_keys
            from cdmw.services.dmm_send import write_operations
            write_operations(root, str(getattr(info, "title", "") or plan.spec.internal_name), targets,
                             owned_items=plan_item_keys(plan.manifest, own_only=True))
        from cdmw.domain.archives.safety import safe_archive_output_path
        cleaned_staging = False
        if loose_files:
            written_lower = {str(p).replace("\\", "/").strip("/").casefold() for p in written.paths}
            for rel_loose in sorted(prior_loose_paths):
                rel_norm = str(rel_loose).replace("\\", "/").strip("/").casefold()
                if rel_norm not in written_lower:
                    old_loose = safe_archive_output_path(
                        root, rel_loose,
                        error_message="The previous loose file escapes the mod package.",
                    )
                    if old_loose.is_file():
                        old_loose.unlink(missing_ok=True)
                        _prune_empty_dirs(old_loose.parent, stop_at=root)
                        cleaned_staging = True
            if retired_overlap:
                from cdmw.core.eye_cover_overlap import RENDERPASS_PATH
                stale_overlap = safe_archive_output_path(
                    root, RENDERPASS_PATH,
                    error_message="The previous overlap file escapes the mod package.",
                )
                if stale_overlap.is_file():
                    stale_overlap.unlink(missing_ok=True)
                    _prune_empty_dirs(stale_overlap.parent, stop_at=root)
                    cleaned_staging = True
        if not loose_files:
            if group and group != written.group:
                # Older exports used the next free game slot. Their contents have
                # been carried into the standalone group; retire only the copied
                # archive members in staging, before atomic package publication.
                for filename in ("0.pamt", "0.paz"):
                    old_file = safe_archive_output_path(root, f"{group}/{filename}",
                        error_message="The previous archive group escapes the mod package.")
                    old_file.unlink(missing_ok=True)
                if not any(old_file.parent.iterdir()):
                    old_file.parent.rmdir()
                cleaned_staging = True
            for rel_loose in sorted(prior_loose_paths):
                old_loose = safe_archive_output_path(root, rel_loose,
                    error_message="The previous loose file escapes the mod package.")
                if old_loose.is_file():
                    old_loose.unlink(missing_ok=True)
                    _prune_empty_dirs(old_loose.parent, stop_at=root)
                    cleaned_staging = True
        if cleaned_staging:
            # The record above was filed for staging that still held retired files;
            # file it again for the bytes that are published.
            from cdmw.core.mod_compatibility import write_compatibility

            retired_meta = {"meta/0.pathc", "meta/0.papgt"} if loose_files else {"meta/0.pathc"}
            write_compatibility(root, replace(compatibility,
                files=tuple(row for row in compatibility.files if str(row.get("path", "")).casefold() not in retired_meta),
                originals={path: data for path, data in compatibility.originals.items() if str(path).casefold() not in retired_meta}),
                stop_event=stop_event)
        return NewItemExportResult(
            package_root=root,
            manager=str(manager or "").upper() or "custom",
            payload_paths=written.paths,
            new_paths=tuple(plan.new_paths),
            metadata_files=tuple(sorted(written.metadata_files)),
        )

    def install(
        self,
        plan: NewItemPlan,
        *,
        mutation_service,
        confirmed: bool = False,
        on_log: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        game_running: Optional[Callable[[], bool]] = None,
    ) -> ArchivePatchResult:
        """Retained for compatibility; New Item installation is overlay-only."""
        raise NewItemInstallRefused(
            "Installing into the game is no longer available. Write a mod folder, or send the item to DMM."
        )


def _publish_package_atomically(
    package_root: Path,
    writer: Callable[[Path], NewItemExportResult],
    *,
    stop_event: Optional[threading.Event] = None,
    before_publish: Optional[Callable[[], None]] = None,
    create_zip: bool = False,
    replace_existing: bool = True,
    approved_zip_revision: str | None = None,
    approved_revision: str | None = None,
) -> NewItemExportResult:
    """Build beside the destination, then publish with a rollback rename."""

    from cdmw.core.atomic_file import atomic_publish_directory, atomic_publish_paths

    root = Path(package_root).expanduser().resolve()
    parent = root.parent
    if root == parent:
        raise ValueError(f"Loose root does not exist or is not a folder: {root}")
    if root.exists() and not root.is_dir():
        raise ValueError(f"Loose root does not exist or is not a folder: {root}")
    zip_path = root.with_name(f"{root.name}.zip") if create_zip else None

    def check_zip() -> None:
        if zip_path is None:
            return
        if approved_zip_revision is None:
            if zip_path.exists() or zip_path.is_symlink():
                raise FileExistsError(f"A ZIP already exists at {zip_path}. Choose a different name or export without a ZIP.")
        else:
            from cdmw.services.mod_output_revision import output_revision
            if not zip_path.is_file() or output_revision(zip_path, exists=True) != approved_zip_revision:
                raise ValueError(f"The ZIP changed since you chose to replace it. Check {zip_path} and try again.")

    def check_destination() -> None:
        if approved_revision:
            from cdmw.services.mod_output_revision import output_revision
            if output_revision(root, exists=True) != approved_revision:
                raise ValueError(f"The destination changed or is a link. Check {root} before exporting again.")
        elif not replace_existing and (root.exists() or root.is_symlink()):
            raise FileExistsError(f"A mod folder or ZIP already exists for {root.name}. Choose another mod name or add to the existing mod.")
        check_zip()

    check_destination()
    from cdmw.core.protected_roots import check_writable

    check_writable(root)  # never a mod folder inside the game folder (decision 46)
    parent.mkdir(parents=True, exist_ok=True)
    raise_if_cancelled(stop_event, "New item export cancelled.")
    staging = Path(tempfile.mkdtemp(prefix=f".{root.name}.cdmw-stage-", dir=parent))
    staged_zip = staging.with_name(f"{staging.name}.zip") if create_zip else None
    try:
        if root.is_dir() and not approved_revision:
            shutil.copytree(root, staging, dirs_exist_ok=True)
        raise_if_cancelled(stop_event, "New item export cancelled.")
        result = writer(staging)
        raise_if_cancelled(stop_event, "New item export cancelled.")
        # Every mod a manager reads leaves CDMW's authoring records in local history;
        # only CDMW's own semantic packages, imported back through CDMW, keep them.
        if result.manager.upper() != "CDMW":
            from cdmw.core.mod_export_history import retain_dmm_history

            removed = retain_dmm_history(staging, stop_event=stop_event)
            result = replace(result, metadata_files=tuple(
                name for name in result.metadata_files if name not in removed))
            raise_if_cancelled(stop_event, "New item export cancelled.")
        if staged_zip is not None:
            from cdmw.core.mod_package import _write_package_zip

            _write_package_zip(staging, zip_path=staged_zip, stop_event=stop_event)
        if before_publish is not None:
            before_publish()
        raise_if_cancelled(stop_event, "New item export cancelled.")
        check_destination()
        if staged_zip is not None:
            replace_only = [root] if replace_existing or approved_revision else []
            if approved_zip_revision is not None:
                replace_only.append(zip_path)
            def recheck() -> None:
                raise_if_cancelled(stop_event, "New item export cancelled.")
                # The folder moves first. A ZIP change during that move must
                # roll the folder back before replacing the archive.
                if staged_zip.exists():
                    check_zip()

            atomic_publish_paths(((staging, root), (staged_zip, zip_path)),
                                 replace_only=replace_only, check_cancelled=recheck)
        else:
            atomic_publish_directory(staging, root, replace_existing=bool(replace_existing or approved_revision))
        return replace(result, package_root=root, zip_path=zip_path)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if staged_zip is not None:
            staged_zip.unlink(missing_ok=True)


def _existing_archive_group(root: Path) -> str:
    """The first archive group an existing DMM package mounts, or an empty string."""

    package = Path(root)
    if not package.is_dir():
        return ""
    from cdmw.core.papgt_format import parse_papgt

    mount = package / "meta" / "0.papgt"
    if mount.is_file():
        for item in parse_papgt(mount.read_bytes()):
            name = str(item.name)
            if (package / name / "0.pamt").is_file() and (package / name / "0.paz").is_file():
                return name
    return next(
        (
            path.parent.name
            for path in sorted(package.glob("*/0.pamt"))
            if (path.parent / "0.paz").is_file()
        ),
        "",
    )


def _prune_empty_dirs(folder: Path, *, stop_at: Path) -> None:
    current = Path(folder)
    boundary = Path(stop_at)
    while current != boundary and current.is_dir():
        try:
            if any(current.iterdir()):
                break
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _carry_forward_mod_folder(
    plan: NewItemPlan,
    root: Path,
    *,
    stop_event: Optional[threading.Event] = None,
) -> tuple[NewItemPlan, frozenset[str], bool]:
    """Keep files from a prior DMM export (archive group or loose) not replaced by `plan`."""

    source = Path(root)
    if not source.is_dir():
        return plan, frozenset(), False
    from cdmw.core.eye_cover_overlap import RENDERPASS_PATH
    from cdmw.services.new_item_mod_base import item_mod_payloads

    payloads = item_mod_payloads(source, stop_event=stop_event, allow_staging=True)
    if not payloads:
        return plan, frozenset(), False

    changed = {
        str(request.entry.path).replace("\\", "/").strip("/").casefold()
        for request in plan.patches
    }
    changed.update(str(item.path).replace("\\", "/").strip("/").casefold() for item in plan.additions)
    prior_loose_paths: set[str] = set()
    carried: list[ArchiveAddRequest] = []
    retired_overlap = False

    for rel_lower, item in sorted(payloads.items()):
        raise_if_cancelled(stop_event, "New item export cancelled.")
        if item.path is not None:
            rel_on_disk = item.path.relative_to(source).as_posix()
            prior_loose_paths.add(rel_on_disk)
            parts = item.path.relative_to(source).parts
            game_path = PurePosixPath(*parts[1:]).as_posix() if parts and parts[0].lower() == "files" else rel_on_disk
        else:
            game_path = str(getattr(item.entry, "path", rel_lower)).replace("\\", "/").strip("/")
        if rel_lower in {"meta/0.pathc", "meta/0.papgt"} or rel_lower in changed:
            continue
        payload = item.read_bytes()
        if rel_lower == RENDERPASS_PATH:
            from cdmw.services.new_item_eye_cover_overlap import retire_exported_overlap_test
            if retire_exported_overlap_test(plan, source, payload, stop_event=stop_event):
                retired_overlap = True
                continue
        entry = item.entry
        from cdmw.services.dmm_send import _PLAIN_DDS_FLAGS
        default_flags = _PLAIN_DDS_FLAGS if game_path.lower().endswith(".dds") and payload[:4] == b"DDS " else 0
        carried.append(
            ArchiveAddRequest(
                pamt_path=Path(entry.pamt_path) if entry is not None else Path(),
                path=game_path,
                payload_data=bytes(payload),
                flags=int(entry.flags) if entry is not None else default_flags,
            )
        )
    updated_plan = replace(plan, additions=tuple(carried) + tuple(plan.additions)) if carried else plan
    return updated_plan, frozenset(prior_loose_paths), retired_overlap


def _carry_forward_archive_group(
    plan: NewItemPlan,
    root: Path,
    group: str,
    *,
    stop_event: Optional[threading.Event] = None,
) -> NewItemPlan:
    """Keep files from a prior DMM export that the new plan does not replace."""

    del group
    return _carry_forward_mod_folder(plan, root, stop_event=stop_event)[0]


def _package_root_of(plan: NewItemPlan) -> Path:
    """The install this plan was built against: the folder that holds `meta/0.papgt`."""

    for pamt_path in [Path(request.entry.pamt_path) for request in plan.patches] + [
            Path(addition.pamt_path) for addition in plan.additions]:
        if not str(pamt_path) or str(pamt_path) == ".":
            continue
        root = pamt_path.parent.parent
        # A DLC's table layers sit in `dlc/dlc_01/<group>`; the install is two levels up.
        return root.parent.parent if root.parent.name.casefold() == "dlc" else root
    raise NewItemInstallRefused("The plan names no archive to install into.")


__all__ = [
    "GAME_EXECUTABLE",
    "LOOSE_EXPORT_PROFILES",
    "NewItemExportResult",
    "NewItemInstallRefused",
    "NewItemService",
    "game_is_running",
]

