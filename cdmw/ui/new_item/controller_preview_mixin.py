"""Template, material, character, and preview facts for New Item Studio."""
from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, QThread, Qt, QTimer, Signal

from cdmw.services.archive_workflow_service import archive_name_search_text_match, parse_archive_search_query
from cdmw.domain.cancellation import RunCancelled, raise_if_cancelled
from cdmw.domain.new_item.rules import ValidationIssue, has_errors
from cdmw.domain.new_item.spec import IconSource, MaterialRoute, ModelSource, NewItemSpec
from cdmw.models import ArchiveEntry
from cdmw.ui.new_item.blender_setting import blender_for_fbx
from cdmw.ui.new_item.model_import import (
    ModelImportSource,
    ModelPlacement,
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
from cdmw.services.new_item_planning import NewItemPlan, NewItemPlanError
from cdmw.services.new_item_service import NewItemInstallRefused, NewItemService
from cdmw.services.new_item_snapshot import NewItemSnapshot, NewItemSnapshotError
from cdmw.ui.new_item.effect_workspace_controller import NewItemEffectWorkspaceControllerMixin
from cdmw.ui.new_item.state import NewItemDraft, StatGrid, glow_choice, spec_from_draft, stat_grid_for, status_label, with_template
from cdmw.workers.effect_catalogue_worker import EffectCatalogueIndexLane
from cdmw.workers.new_item_cleanup_worker import ModelSourceCleanupLane
from cdmw.workers.new_item_workers import export_task, plan_task, snapshot_task
from cdmw.workers.utility_workers import UtilityWorker


def _progressive_preview_source(geometry, materials, acquire_usage=None, cached_materials=None, *, geometry_token=None):
    from cdmw.ui.new_item.item_preview import ProgressivePreviewSource

    return ProgressivePreviewSource(
        geometry,
        materials,
        acquire_usage,
        supports_fast_material_package=True,
        cached_materials=cached_materials,
        geometry_token=geometry_token,
    )


def _placement_progressive_source(
    source,
    template_build,
    geometry_build,
    placement,
    character_mesh,
    token,
    shader_controls=(), snapshot=None, *, plain_pbr=False, geometry_token=None, translucency=None, hide_template=False,
):
    from cdmw.ui.new_item.item_preview import PlacementScene

    def build_geometry_scene(stop_event):
        return PlacementScene(
            template=None if hide_template else geometry_build(stop_event),
            model=source.baked_scene_mesh(),
            placement=placement,
            model_bounds=source.baked_bounds(),
            model_origin=source.baked_origin(),
            character=character_mesh(stop_event),
        )

    def build_material_scene(stop_event, **preview_context):
        from cdmw.ui.new_item.item_preview_materials import compose_template_materials
        from cdmw.services.shader_controls_preview import shader_preview_mesh
        from cdmw.services.new_item_translucency import translucency_preview_mesh

        model = source.baked_preview_mesh()
        if translucency is not None and translucency.masks:
            model = translucency_preview_mesh(model, translucency, snapshot=snapshot, stop_event=stop_event)
        return compose_template_materials(
            template_build,
            lambda template: PlacementScene(
                template=None if hide_template else template,
                model=shader_preview_mesh(model, shader_controls, snapshot=snapshot,
                                          stop_event=stop_event, plain_pbr=plain_pbr),
                placement=placement,
                model_bounds=source.baked_bounds(),
                model_origin=source.baked_origin(),
                character=character_mesh(stop_event),
            ),
            stop_event, token, preview_context,
        )

    return _progressive_preview_source(
        build_geometry_scene,
        build_material_scene,
        source.acquire_usage,
        geometry_token=geometry_token,
    )


def _imported_model_progressive_source(model, shader_controls=(), snapshot=None, character_mesh=None, translucency=None):
    from cdmw.ui.new_item.item_preview_materials import as_parsed_mesh
    from cdmw.ui.new_item.item_preview import PlacementScene

    def scene(mesh, stop_event):
        return (PlacementScene(template=None, model=mesh, character=character_mesh(stop_event))
                if character_mesh is not None else mesh)

    def imported_geometry(stop_event):
        if stop_event.is_set():
            raise RunCancelled("Imported model preview cancelled")
        return scene(as_parsed_mesh(model), stop_event)

    def imported_materials(stop_event, **_preview_context):
        from cdmw.services.shader_controls_preview import shader_preview_mesh
        from cdmw.services.new_item_translucency import translucency_preview_mesh
        has_masks = translucency is not None and bool(translucency.masks)
        mesh = as_parsed_mesh(model) if has_masks or shader_controls else model
        if has_masks:
            mesh = translucency_preview_mesh(mesh, translucency, snapshot=snapshot, stop_event=stop_event)
        if shader_controls:
            mesh = shader_preview_mesh(mesh, shader_controls, snapshot=snapshot, stop_event=stop_event)
        return scene(mesh, stop_event)

    return _progressive_preview_source(imported_geometry, imported_materials)


def _template_progressive_source(
    token,
    template_key,
    geometry_build,
    material_build,
    include_character,
    character_mesh,
    glow=None,
    translucency=None,
    shader_controls=(), snapshot=None,
    placement_scene=False,
    surface_settings=(),
):
    geometry_token = ("template-scene", token, include_character)
    # The plain template package is read-only in the viewport; the gizmo moves only the
    # editable role of a placement scene, so Model & Placement asks for one.
    if (not placement_scene and not include_character and glow is None and translucency is None
            and not shader_controls and not surface_settings):
        from functools import partial

        return token, _progressive_preview_source(
            geometry_build, material_build,
            cached_materials=partial(material_build, cache_only=True),
            geometry_token=geometry_token,
        )
    from cdmw.ui.new_item.item_preview import PlacementScene
    from cdmw.services.new_item_materials import glow_preview_mesh
    from cdmw.services.new_item_surface import surface_preview_mesh
    from cdmw.services.new_item_translucency import translucency_preview_mesh

    # The composed material cache must name the same scene as its geometry and
    # worker request. Include character visibility and invalidate packages that
    # lost the template's wrapper names before applying appearance edits.
    token = (*token, "appearance-v4", include_character, repr(glow), repr(translucency), repr(shader_controls),
             repr(surface_settings))
    scene_token = ("template-character", template_key, token) if include_character else token

    def appearance(mesh, stop_event):
        from cdmw.services.shader_controls_preview import shader_preview_mesh
        edited = translucency_preview_mesh(glow_preview_mesh(mesh, glow), translucency,
                                           snapshot=snapshot, stop_event=stop_event)
        edited = surface_preview_mesh(edited, surface_settings)
        return shader_preview_mesh(edited, shader_controls, snapshot=snapshot, stop_event=stop_event)

    def build_geometry_character_scene(stop_event):
        return PlacementScene(
            template=None,
            model=geometry_build(stop_event),
            character=character_mesh(stop_event),
        )

    def build_material_character_scene(stop_event, **preview_context):
        from cdmw.ui.new_item.item_preview_materials import compose_template_materials

        return compose_template_materials(
            material_build,
            lambda template: PlacementScene(
                template=None,
                model=appearance(template, stop_event),
                character=character_mesh(stop_event),
            ),
            stop_event, scene_token, preview_context,
        )

    return (
        scene_token,
        _progressive_preview_source(
            build_geometry_character_scene,
            build_material_character_scene,
            geometry_token=geometry_token,
        ),
    )


class NewItemPreviewControllerMixin:
    def item_mesh_as_planned(self):
        """Compatibility accessor for the current planned item's preview mesh."""

        return self.item_effect_preview_source()(threading.Event())

    def item_effect_preview_source(self):
        """Capture the selected item before its Effects worker starts decoding."""

        from cdmw.ui.new_item.effect_item_source import PlannedEffectItemSource

        imported = self.draft.model_source is ModelSource.IMPORTED
        source = self.model_import if imported else None
        result = self.model_result if imported else None
        context = dict(getattr(self, "_template_preview_context", None) or {})
        template = (self._template_preview_build() if source is None and result is None
                    and context.get("native_preview_core_cache_root") is not None else None)
        return PlannedEffectItemSource(
            source=source,
            placement=self.model_placement,
            applied=result is not None,
            preview_model=getattr(result, "preview_model", None),
            rebuilt_data=bytes(getattr(result, "rebuilt_data", getattr(result, "pac_data", b"")) or b""),
            snapshot=self.snapshot,
            template_key=self.draft.template_key,
            glow=glow_choice(self.draft),
            translucency=self.draft.translucency, shader_controls=self.draft.shader_controls,
            surface_settings=self.draft.surface_settings,
            material_route=self.draft.material_route,
            template_build=template[1] if template else None,
            preview_context=context,
            template_transform=tuple(self.draft.template_transform),
        )

    def _textured_preview_mesh(self):
        """The applied import as a mesh that names its textures, or None.

        In memory already -- the Builder decoded it for the Model step -- so this is a
        conversion, not a read. The template's own textures are not here: those need an
        archive decode, which does not belong on the thread that opens a dialog.
        """

        model = getattr(self.model_result, "preview_model", None)
        if model is None or not getattr(model, "meshes", None):
            return None
        from cdmw.services.mesh_rust_preview_cache import parsed_mesh_from_model_preview

        try:
            mesh = parsed_mesh_from_model_preview(model)
        except Exception:  # noqa: BLE001 - the bare geometry still places an effect
            return None
        from cdmw.services.effect_placement_preview import mesh_names_textures

        return mesh if mesh_names_textures(mesh) else None

    def item_mesh_for_preview(self):
        """The item's mesh as it will be: the imported model, else the template's own.
        None when there is nothing to parse (no snapshot, no template, no mesh)."""

        from cdmw.services.mesh_workflow_service import parse_pac

        result = self.model_result if self.draft.model_source is ModelSource.IMPORTED else None
        data = bytes(getattr(result, "rebuilt_data", getattr(result, "pac_data", b"")) or b"")
        if data:
            try:
                return parse_pac(data, "imported model")
            except Exception:  # noqa: BLE001
                return None
        if self.snapshot is None or self.draft.template_key is None:
            return None
        entries = self.template_entries()
        primary = self.template_primary_entry()
        if primary is None:
            return None
        ordered = (primary, *(entry for entry in entries if entry.path != primary.path))
        merged = None
        for entry in ordered:
            try:
                parsed = parse_pac(self.snapshot.payload(entry.path), entry.path)
            except Exception:  # noqa: BLE001 - one absent component must not hide the primary
                continue
            if merged is None:
                merged = parsed
                continue
            from cdmw.ui.new_item.item_preview_materials import placement_reference_mesh

            merged = placement_reference_mesh(merged, parsed)
        return merged

    def item_preview_source(self, *, include_character: bool = False, editable_template: bool = False,
                            include_installed_reference: bool = False):
        reference = self.installed_reference if include_installed_reference else None
        result = self._item_preview_source(include_character=include_character,
            editable_template=editable_template, reference=reference)
        if reference is None or result is None:
            return result
        from dataclasses import replace
        from cdmw.ui.new_item.item_preview import ProgressivePreviewSource

        token, build = result
        acquire = getattr(build, 'acquire_usage', None)

        class ReferenceUsage:
            def __init__(self, leases):
                self.leases = leases

            def release(self):
                for lease in self.leases:
                    lease.release()
                self.leases = ()

        def acquire_usage():
            leases = []
            try:
                for owner in (reference.acquire_usage, acquire):
                    if owner is None:
                        continue
                    lease = owner()
                    if lease is None:
                        ReferenceUsage(leases).release()
                        return None
                    leases.append(lease)
            except BaseException:
                ReferenceUsage(leases).release()
                raise
            return ReferenceUsage(leases)

        if isinstance(build, ProgressivePreviewSource):
            build = replace(build, acquire_usage=acquire_usage)
        else:
            build = _progressive_preview_source(build, build, acquire_usage)
        return token, build

    def _item_preview_source(self, *, include_character=False, editable_template=False, reference=None):
        """What the Model and icon step's viewport shows, textured the way the Model
        Library and the Builder show it: a `(token, build)` pair, or None when there
        is nothing to show. The builders run off the UI thread and return preview data,
        a placement scene, or a ready native package path when the frame supplies its
        Preview Core context. `token` names the source, so a view already showing it is
        left alone. ``include_character`` adds the selected template's non-editable body
        in the template's own item frame; it never changes the model or build output.
        ``editable_template`` shows the template's own model as a placement scene, so
        the gizmo can move it about the item origin the template transform uses."""

        show_game_character = bool(include_character)
        include_character = (('installed-reference', reference.cache_identity, show_game_character)
                             if reference is not None else show_game_character)
        variant_binding = self._active_variant or ()
        character_lock = threading.Lock()
        character_cache: list = []

        def character_mesh(stop_event):
            if not include_character:
                return None
            with character_lock:
                if character_cache:
                    return character_cache[0]
                if reference is not None:
                    reference.dmm_source_revision.validate(stop_event)
                    reference_mesh = reference.baked_preview_mesh()
                    # Installed garments keep their authored frame. They never get
                    # the editable item's placement or material changes.
                    if not show_game_character:
                        character_cache.append(reference_mesh)
                        return reference_mesh
                held = (self.character_holding_the_item(stop_event=stop_event, variant_binding=variant_binding)
                        if variant_binding else self.character_holding_the_item(stop_event=stop_event))
                mesh = getattr(held, "mesh", None)
                rotation = tuple(getattr(held, "item_rotation", ()) or ())
                if mesh is not None and len(rotation) == 9:
                    # Effects keeps the person upright and turns the item into the hand.
                    # Model & Placement must keep its established item-space axes so the
                    # placement numbers and gizmo remain build-authoritative; transpose the
                    # rigid turn onto the body instead. Their relative fit is identical, and
                    # the viewport stands the whole scene upright again with the same turn.
                    inverse = (
                        rotation[0], rotation[3], rotation[6],
                        rotation[1], rotation[4], rotation[7],
                        rotation[2], rotation[5], rotation[8],
                    )
                    from cdmw.services.effect_character_reference import rotate_mesh

                    mesh = rotate_mesh(mesh, inverse)
                else:
                    rotation = None
                if mesh is None:
                    # No body in the archives: the bar figure still shows size and grip.
                    from cdmw.services.effect_placement_preview import character_reference_mesh

                    mesh = character_reference_mesh(bind_space=self.template_is_worn())
                from cdmw.services.mesh_workflow_service import clone_mesh_for_editing
                from cdmw.ui.new_item.item_preview_materials import (
                    PlacedCharacter, placement_reference_mesh, tint_character,
                )

                mesh = tint_character(clone_mesh_for_editing(mesh))
                body_parts = len(mesh.submeshes)
                if reference is not None:
                    mesh = placement_reference_mesh(mesh, reference_mesh)
                character_cache.append(PlacedCharacter(mesh, body_parts, rotation))
                return character_cache[0]

        source = self.model_import if self.draft.model_source is ModelSource.IMPORTED else None
        if source is not None:
            template = self._template_preview_build()
            template_geometry = self._template_geometry_build()
            if template is None or template_geometry is None:
                return None
            template_token, template_build = template
            _geometry_token, geometry_build = template_geometry
            placement = self.model_placement
            token = (
                "placement", source.cache_identity, source.bake, source.mesh_generation,
                template_token, include_character, self.draft.shader_controls, self.draft.material_route,
                self.draft.translucency.masks if self.draft.translucency else (),
            )
            build = _placement_progressive_source(
                source,
                template_build,
                geometry_build,
                placement,
                character_mesh,
                token, self.draft.shader_controls, self.snapshot,
                plain_pbr=self.draft.material_route is MaterialRoute.PLAIN_PBR,
                hide_template=reference is not None,
                translucency=self.draft.translucency,
                geometry_token=("placement-scene", source.cache_identity, source.bake,
                                source.mesh_generation, template_token, include_character),
            )
            return token, build
        result = self.model_result if self.draft.model_source is ModelSource.IMPORTED else None
        if getattr(result, "replacement_source", None):
            # Use the saved model's own material graph, including private DDS
            # edits. No preview job needs a live Mesh Editor session.
            snapshot, key = self.snapshot, self.draft.template_key
            path, _digest = result.replacement_source
            prefab_path, _target = self.current_variant_identity()

            def geometry(stop_event):
                from cdmw.services.mesh_workflow_service import parse_pac
                raise_if_cancelled(stop_event)
                return parse_pac(result.pac_data, path)

            def materials(stop_event, **context):
                from cdmw.ui.new_item.template_preview_cache import build_native_template_preview, staged_model_entries
                if context.get("cache_only"):
                    return None
                if context.get("output_root") is None or context.get("native_preview_core_cache_root") is None:
                    return geometry(stop_event)
                payloads = {path: result.pac_data, **result.side_files}
                with staged_model_entries(snapshot, snapshot.entry(path), payloads, stop_event) as entries:
                    prefab = snapshot.entry(prefab_path)
                    return build_native_template_preview(
                        entries[0], (*entries, prefab), (prefab,), (), key, snapshot, stop_event,
                        output_root=context["output_root"], native_preview_core_cache_root=context["native_preview_core_cache_root"],
                        render_settings=context.get("render_settings"), cache_mode="off",
                        fast_package_ready=context.get("fast_package_ready"),
                        consume_native_package=context.get("consume_native_package"))

            return _template_progressive_source(("replacement", id(result), key), key, geometry, materials,
                                                include_character, character_mesh, snapshot=snapshot)
        model = getattr(result, "preview_model", None)
        if result is not None and model is not None and getattr(model, "meshes", None):
            return (
                ("imported", id(result), self.draft.template_key, include_character, self.draft.shader_controls,
                 self.draft.translucency.masks if self.draft.translucency else ()),
                _imported_model_progressive_source(model, self.draft.shader_controls, self.snapshot,
                                                   character_mesh if include_character else None, self.draft.translucency),
            )
        if result is not None:
            data = getattr(result, "rebuilt_data", getattr(result, "pac_data", b""))
            fallback = self._template_geometry_build() if not data else None
            def build_imported(stop_event):
                from cdmw.services.mesh_workflow_service import parse_pac
                from cdmw.ui.new_item.item_preview import PlacementScene
                raise_if_cancelled(stop_event)
                try:
                    mesh = parse_pac(data, "imported model") if data else fallback[1](stop_event) if fallback else None
                except RunCancelled:
                    raise
                except Exception:  # noqa: BLE001 - preserve an unavailable bare preview
                    return None
                if mesh is not None and include_character:
                    return PlacementScene(template=None, model=mesh, character=character_mesh(stop_event))
                return mesh
            token = (("imported-bare-character", id(result), self.draft.template_key, include_character)
                     if include_character else ("imported-bare", id(result)))
            return token, build_imported
        template = self._template_preview_build()
        if template is None:
            return None
        geometry = self._template_geometry_build()
        if geometry is None:
            return template
        token, material_build = template
        _geometry_token, geometry_build = geometry
        return _template_progressive_source(
            token,
            self.draft.template_key,
            geometry_build,
            material_build,
            include_character,
            character_mesh,
            glow_choice(self.draft),
            self.draft.translucency,
            self.draft.shader_controls, self.snapshot,
            placement_scene=bool(editable_template),
            surface_settings=self.draft.surface_settings,
        )

    def _template_geometry_build(self):
        """A fast bare template mesh builder for the first progressive viewport stage."""

        snapshot = self.snapshot
        if snapshot is None or self.draft.template_key is None:
            return None
        entries = self.template_entries()
        if not entries:
            return None
        entry = self.template_primary_entry()
        if entry is None:
            return None
        template_key = int(self.draft.template_key)
        ordered_entries = (entry, *(item for item in entries if item.path != entry.path))

        def build(stop_event):
            from cdmw.domain.cancellation import RunCancelled
            from cdmw.services.mesh_workflow_service import parse_pac
            from cdmw.ui.new_item.item_preview_materials import placement_reference_mesh

            merged = None
            for component in ordered_entries:
                if stop_event.is_set():
                    raise RunCancelled("Template preview cancelled")
                parsed = parse_pac(snapshot.payload(component.path), component.path)
                merged = parsed if merged is None else placement_reference_mesh(merged, parsed)
            return merged

        entry_revisions = tuple(
            (
                component.path,
                str(getattr(component, "pamt_path", "") or ""),
                str(getattr(component, "paz_file", "") or ""),
                int(getattr(component, "offset", 0) or 0),
                int(getattr(component, "comp_size", 0) or 0),
            )
            for component in ordered_entries
        )
        return (("template-geometry", template_key, *entry_revisions[0], entry_revisions[1:]), build)

    def _template_preview_build(self):
        """`(token, build)` for the template's textured package or Python fallback."""
        snapshot = self.snapshot
        if snapshot is None or self.draft.template_key is None:
            return None
        entries = self.template_entries()
        if not entries:
            return None
        entry = self.template_primary_entry()
        if entry is None:
            return None
        template_key = int(self.draft.template_key)
        ordered_entries = (entry, *(item for item in entries if item.path != entry.path))
        prefab_entries = self.template_prefab_entries()
        dependencies_list = []
        dependency_identities = set()
        for dependency in (*ordered_entries, *prefab_entries):
            if dependency.identity in dependency_identities:
                continue
            dependency_identities.add(dependency.identity)
            dependencies_list.append(dependency)
        dependencies = tuple(dependencies_list)
        preparer = getattr(self, "_template_preview_dependencies", None)
        prepared_dependencies = preparer.capture(ordered_entries, prefab_entries) if preparer is not None else None
        component_paths = tuple(item.path for item in ordered_entries[1:])
        controller = self
        entry_revisions = tuple(
            (
                component.path,
                str(getattr(component, "pamt_path", "") or ""),
                str(getattr(component, "paz_file", "") or ""),
                int(getattr(component, "offset", 0) or 0),
                int(getattr(component, "comp_size", 0) or 0),
            )
            for component in ordered_entries
        )
        dependency_revisions = tuple(
            (
                dependency.path,
                str(getattr(dependency, "pamt_path", "") or ""),
                str(getattr(dependency, "paz_file", "") or ""),
                int(getattr(dependency, "offset", 0) or 0),
                int(getattr(dependency, "comp_size", 0) or 0),
            )
            for dependency in dependencies
        )
        cache_key = (id(snapshot), template_key, dependency_revisions)
        cache = self._template_models
        def build(
            stop_event,
            *,
            output_root=None,
            native_preview_core_cache_root=None,
            render_settings=None,
            cache_mode="off",
            fast_package_ready=None,
            cache_only=False,
            consume_native_package=None,
        ):
            if output_root is not None and native_preview_core_cache_root is not None:
                from cdmw.ui.new_item.template_preview_cache import build_native_template_preview

                package = build_native_template_preview(
                    entry, dependencies, prefab_entries, component_paths,
                    template_key, snapshot, stop_event,
                    output_root=output_root,
                    native_preview_core_cache_root=native_preview_core_cache_root,
                    render_settings=render_settings,
                    cache_mode=cache_mode,
                    fast_package_ready=fast_package_ready,
                    cache_only=cache_only,
                    consume_native_package=consume_native_package,
                    prepared_dependencies=prepared_dependencies,
                )
                if package is not None:
                    return package

            if cache_only:
                return None
            from cdmw.services.archive_preview_service import build_archive_preview_result

            cached = cache.get(cache_key)
            if cached is not None:
                return cached
            by_path, by_basename = snapshot.archive_index_maps()
            models = []
            for component in ordered_entries:
                try:
                    decoded = build_archive_preview_result(
                        component,
                        texture_entries_by_normalized_path=by_path,
                        texture_entries_by_basename=by_basename,
                        enable_hkx_visual_preview=False,
                        stop_event=stop_event,
                    )
                except Exception:  # noqa: BLE001 - the bare mesh still shows
                    decoded = None
                model = getattr(decoded, "preview_model", None) if decoded is not None else None
                if model is not None and getattr(decoded, "preferred_view", "") == "model" and getattr(model, "meshes", None):
                    models.append(model)
            if models:
                model = models[0]
                if len(models) > 1:
                    from cdmw.ui.new_item.item_preview_materials import as_parsed_mesh, placement_reference_mesh

                    merged = as_parsed_mesh(model)
                    for component_model in models[1:]:
                        merged = placement_reference_mesh(merged, as_parsed_mesh(component_model))
                    model = merged
                cache.clear()
                cache[cache_key] = model
                return model
            return controller.item_mesh_for_preview()

        return (("template", template_key, *entry_revisions[0], dependency_revisions[1:]), build)

    def character_reference(self, model_folder: str = "", *, rig_model: str = "", stop_event=None):
        """The matching rig's own character for the placement viewport, or None.

        Read once per player rig and kept: a rig, a socket file and a body out of the
        archives is about a second, and the dialog is opened again for every effect the
        reader tries. ``rig_model`` overrides the template only for preview. Call it off
        the UI thread; the placement dialog does.
        """

        raise_if_cancelled(stop_event, "Operation cancelled.")
        if self.snapshot is None:
            return None
        from cdmw.services.effect_character_reference import (
            character_reference_from_snapshot,
            character_rig_model,
        )

        requested_rig = str(rig_model or "").replace("\\", "/").strip("/").lower()
        requested_rig = requested_rig.rsplit("/", 1)[-1] if requested_rig else ""
        selected_rig = requested_rig or character_rig_model(model_folder)
        if selected_rig in self._character_references:
            return self._character_references[selected_rig]
        if requested_rig:
            reference, said = character_reference_from_snapshot(
                self.snapshot,
                model_folder=model_folder,
                rig_model=selected_rig,
                stop_event=stop_event,
            )
        else:
            # Preserve the established auto/template seam for existing synchronous callers.
            reference, said = character_reference_from_snapshot(
                self.snapshot,
                model_folder=model_folder,
                stop_event=stop_event,
            )
        self._character_references[selected_rig] = reference
        if said:
            self.log_message.emit(said)
        return reference

    def character_holding_the_item(self, *, rig_model: str = "", stop_event=None, variant_binding=None):
        """The character wearing or holding the current template's item, or None.

        Wearables stay in the matching rig's bind frame. For weapons, the frame the item
        mates by comes from the template's own prefab and is read per template, because
        weapons share socket files and only the prefab says which one an item uses.
        ``rig_model`` selects a preview-only body without changing the item or template.
        Call it off the UI thread.
        """

        raise_if_cancelled(stop_event, "Operation cancelled.")
        snapshot, template = self.snapshot, self.draft.template_key
        if snapshot is None:
            return None
        requested_rig = str(rig_model or "").replace("\\", "/").strip("/").lower()
        requested_rig = requested_rig.rsplit("/", 1)[-1] if requested_rig else ""
        selected = self._active_variant if variant_binding is None else variant_binding
        context = (requested_rig,selected) if selected else requested_rig
        if self._held_character and self._held_character[:2] == (template, context):
            return self._held_character[2]
        from cdmw.services.effect_character_reference import held_character_from_snapshot

        prefabs: tuple = ()
        folder = ""
        if template is not None:
            try:
                family = snapshot.family(int(template))
                prefabs = tuple(part.prefab_path for part in family.parts if part.prefab_path)
                folder = str(family.model_folder or "")
                if selected:
                    prefabs = (selected[0],)
                    folder = selected[1].removeprefix("character/model/").rsplit("/",1)[0]
            except Exception as exc:  # noqa: BLE001 - the convention frame stands in
                self.log_message.emit(f"The template's prefabs could not be read for the placement viewport: {exc}")
        reference = self.character_reference(
            folder,
            rig_model=requested_rig,
            stop_event=stop_event,
        )
        held, said = held_character_from_snapshot(
            snapshot,
            reference,
            prefab_paths=prefabs,
            model_folder=folder,
            template_key=template,
            stop_event=stop_event,
        )
        if said:
            self.log_message.emit(said)
        self._held_character = (template, context, held)
        return held

    def material_shader_options(self):
        """Template facts or the known Plain PBR contract of an external import."""
        if self.draft.model_source is ModelSource.IMPORTED and (self.model_import is not None or self.model_result is not None):
            if self.model_import is None or self.draft.material_route is not MaterialRoute.PLAIN_PBR:
                # Builder wrappers are not interchangeable with source materials.
                # Without a proven binding, do not advertise every shader family.
                return {}
            from cdmw.services.new_item_materials import appearance_preview_part_names
            mesh = getattr(getattr(self.model_import, "scene", None), "mesh", None)
            choice = self.draft.translucency
            glass = {name.casefold() for part in getattr(mesh, "submeshes", ())
                     if choice is not None and choice.matches(*appearance_preview_part_names(part))
                     for name in appearance_preview_part_names(part)}
            return {name.casefold(): (
                "SkinnedMeshTranslucent" if name.casefold() in glass else "SkinnedMeshStandard",
                ("SkinnedMeshTranslucent", "SkinnedMeshEyeCover") if name.casefold() in glass else
                ("SkinnedMeshWing", "SkinnedMeshTranslucent", "SkinnedMeshEyeCover"),
            ) for name, _label in self.material_parts()}
        identity = self.current_variant_identity()
        selected = identity[1].casefold() if identity else None
        options = {}
        for path, parts in self._template_shader_options.items():
            if selected is not None and path != selected:
                continue
            for name, (shader, supported) in parts.items():
                if name in options:
                    previous_shader, previous = options[name]
                    supported = tuple(value for value in supported if value in previous)
                    if shader != previous_shader:
                        shader = " / ".join(dict.fromkeys((previous_shader, shader)))
                options[name] = shader, supported
        return options

    def parts_without_glow(self) -> frozenset:
        """Folded names of the template parts whose own material cannot glow."""
        return self._parts_of_template(self._template_no_glow)

    def parts_without_colour(self) -> frozenset:
        """Folded names of the template parts that have no colour texture to make a new look from."""
        return self._parts_of_template(self._template_no_colour)

    def _parts_of_template(self, facts) -> frozenset:
        if self.draft.model_source is ModelSource.IMPORTED and (self.model_import is not None or self.model_result is not None):
            return frozenset()
        identity = self.current_variant_identity()
        selected = identity[1].casefold() if identity else None
        return frozenset(name for path, names in facts.items()
                         if selected is None or path == selected for name in names)

    def material_shader_authored(self):
        """Numbers the selected template's materials declare, by folded part name."""
        identity = self.current_variant_identity()
        selected = identity[1].casefold() if identity else None
        authored = {}
        for path, parts in self._template_shader_authored.items():
            if selected is not None and path != selected:
                continue
            for name, families in parts.items():
                authored.setdefault(name, families)
        return authored

    def material_authored_translucency(self):
        """Absorption already authored on SkinnedMeshTranslucent parts, by folded part name."""
        values = {}
        if self.draft.model_source is ModelSource.IMPORTED and self.model_import is not None:
            from cdmw.domain.mesh.translucency import authored_translucency
            from cdmw.services.new_item_materials import appearance_preview_part_names
            mesh = getattr(getattr(self.model_import, "scene", None), "mesh", None)
            for part in tuple(getattr(mesh, "submeshes", ()) or ()):
                pair = authored_translucency(part)
                if pair is not None:
                    for name in appearance_preview_part_names(part):
                        values.setdefault(name.casefold(), pair)
            return values
        identity = self.current_variant_identity()
        selected = identity[1].casefold() if identity else None
        for path, parts in self._template_translucency.items():
            if selected is None or path == selected:
                for name, pair in parts.items():
                    values.setdefault(name, pair)
        return values

    def material_texture_rows(self):
        """The template model's texture parameters per part (worker-read facts); () for an
        import, whose Builder materials are written at export."""

        if self.draft.model_source is ModelSource.IMPORTED and (self.model_import is not None or self.model_result is not None):
            return ()
        identity = self.current_variant_identity()
        selected = identity[1].casefold() if identity else None
        rows = {}
        for path, entries in getattr(self, "_template_textures", {}).items():
            if selected is None or path == selected:
                for row in entries:
                    rows.setdefault((row.material.casefold(), row.parameter), row)
        return tuple(rows.values())

    def material_parts(self) -> Tuple[Tuple[str, str], ...]:
        """Current imported materials or the template's worker-prepared bindings."""

        source = self.model_import if self.draft.model_source is ModelSource.IMPORTED else None
        if source is None:
            identity = self.current_variant_identity()
            selected = identity[1].casefold() if identity else None
            return tuple(dict.fromkeys(part for path, parts in self._template_parts.items()
                                       if selected is None or path == selected for part in parts))
        stamp = (id(source),)
        if self._material_parts and self._material_parts[0] == stamp:
            return self._material_parts[1]
        names: list = []
        try:
            for binding in tuple(getattr(getattr(source, "scene", None), "material_bindings", ()) or ()):
                name = str(getattr(binding, "material_name", "") or "").strip()
                if name and name not in names:
                    names.append(name)
            scene_mesh = getattr(getattr(source, "scene", None), "mesh", None)
            for submesh in tuple(getattr(scene_mesh, "submeshes", ()) or ()):
                if not hasattr(submesh, "cdmw_mesh_edit_topology_source_submesh_index"):
                    continue
                name = str(getattr(submesh, "name", "") or "").strip()
                if name and name not in names:
                    names.append(name)
        except Exception as exc:  # noqa: BLE001 - no list is a smaller loss than no step
            self.log_message.emit(f"The model's materials could not be read: {exc}")
            names = []
        parts = tuple((name, name) for name in names)
        self._material_parts = (stamp, parts)
        return parts

    def import_dependency_context(self):
        """A dependency context for importing a model over the template's mesh: the
        template's family files, everything under the family's model folder, and every
        entry whose basename starts with the family's model stem as the bounded member
        list, with the whole listing behind the path and basename maps (the texture
        resolver walks those, and a weapon's textures sit under `character/texture/`).
        Built from the studio's own listing, so the Archive Browser's selection plays
        no part."""

        from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext

        if self.snapshot is None or self.draft.template_key is None:
            return None
        try:
            family = self.snapshot.family(self.draft.template_key)
        except Exception:  # noqa: BLE001
            return None
        folder = str(family.model_folder or "").replace("\\", "/").strip("/").lower()
        stem = str(family.model_stem or "").lower()
        chosen: Dict[str, ArchiveEntry] = {}
        for item in family.files:
            if item.exists:
                key = str(item.path).replace("\\", "/").strip("/").lower()
                entry = self.snapshot.entries.get(key)
                if entry is not None:
                    chosen[key] = entry
        for key, entry in self.snapshot.entries.items():
            basename = key.rsplit("/", 1)[-1]
            if (folder and key.startswith(f"character/model/{folder}/")) or (stem and basename.startswith(stem)):
                chosen[key] = entry
        if not chosen:
            return None
        by_path, by_basename = self.snapshot.archive_index_maps()
        primary = self.template_entries()
        selected = primary[0] if primary else next(iter(chosen.values()))
        return ArchiveWorkflowDependencyContext(
            selected_entry=selected,
            entries=tuple(chosen.values()),
            entries_by_normalized_path=by_path,
            entries_by_basename=by_basename,
            remote=False,
        )

    def template_entries_for(self, template_key: int) -> Tuple[ArchiveEntry, ...]:
        """Every existing model file owned by one shipped template."""

        if self.snapshot is None:
            return ()
        try:
            family = self.snapshot.family(int(template_key))
        except Exception:  # noqa: BLE001
            return ()
        return tuple(self.snapshot.entry(item.path) for item in family.files_for("pac") if item.exists)

    def template_entries(self) -> Tuple[ArchiveEntry, ...]:
        """The selected template's complete model set, for preview and authoring."""

        if self.draft.template_key is None:
            return ()
        active = self._active_variant
        if active is None and self.draft.excluded_bindings and self.snapshot is not None:
            # A component ticked out before any row was selected: the list shows the
            # primary binding, and the plan will use it, so the preview does too.
            active = self.primary_variant_identity()
        if active is not None and self.snapshot is not None:
            family = self.snapshot.family(self.draft.template_key)
            prefab,path = active
            part = next((value for value in family.parts if value.prefab_path.casefold()==prefab),None)
            if part is None:
                return ()
            # Companions hidden in export are not part of the item; no preview
            # role (output or template reference) may draw them.
            hidden = self.hidden_component_paths(prefab)
            paths = (path,*(value for value in part.pac_paths
                            if value.casefold()!=path and value.casefold() not in hidden))
            return tuple(self.snapshot.entry(value) for value in paths if self.snapshot.has_entry(value))
        return self.template_entries_for(self.draft.template_key)

    def hidden_component_paths(self, prefab_path: str = "") -> frozenset:
        """Folded model paths of the other bindings left out of the export."""

        prefab = str(prefab_path or "").casefold()
        active = self._active_variant
        excluded = set(self.draft.excluded_bindings)
        excluded.update(identity for identity in self._variant_states if self._legacy_hidden(identity))
        return frozenset(identity[1] for identity in excluded
                         if identity != active and (not prefab or identity[0] == prefab))

    def template_primary_entry(self, template_key: Optional[int] = None) -> Optional[ArchiveEntry]:
        """The model file whose stem owns the template family, preserving the old primary."""

        key = self.draft.template_key if template_key is None else int(template_key)
        if self.snapshot is None or key is None:
            return None
        entries = self.template_entries() if key == self.draft.template_key else self.template_entries_for(key)
        if not entries:
            return None
        if self._active_variant is not None and key == self.draft.template_key:
            return self.snapshot.entry(self._active_variant[1])
        try:
            stem = self.snapshot.family(key).model_stem.casefold()
        except Exception:  # noqa: BLE001
            return entries[0]
        return next(
            (entry for entry in entries if entry.basename.casefold() == f"{stem}.pac"),
            entries[0],
        )

    def template_prefab_entries(self, template_key: Optional[int] = None) -> Tuple[ArchiveEntry, ...]:
        """Existing prefabs that establish the selected template's model dependencies."""

        key = self.draft.template_key if template_key is None else int(template_key)
        if self.snapshot is None or key is None:
            return ()
        if self._active_variant is not None and key == self.draft.template_key:
            return (self.snapshot.entry(self._active_variant[0]),)
        try:
            family = self.snapshot.family(key)
        except Exception:  # noqa: BLE001
            return ()
        return tuple(
            sorted(
                (
                    self.snapshot.entry(item.path)
                    for item in family.files_for("prefab")
                    if item.exists
                ),
                key=lambda entry: (
                    Path(entry.basename).stem.casefold()
                    != str(family.model_stem or "").casefold()
                ),
            )
        )
