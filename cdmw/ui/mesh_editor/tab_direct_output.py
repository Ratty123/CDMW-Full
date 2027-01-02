"""Mesh Editor output requests and service-backed publication feedback."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING


from PySide6.QtCore import QThread, QTimer, Qt
from PySide6.QtWidgets import QProgressDialog

from cdmw.services.workspace_layout import workspace_paths
from cdmw.ui.mesh_editor.tab_compat import facade_globals as _tab

if TYPE_CHECKING:
    from cdmw.models import ModPackageInfo


def __getattr__(name: str):
    # MeshModExportDialog loads on first use, not with the Mesh Editor.
    if name == "MeshModExportDialog":
        from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog

        globals()["MeshModExportDialog"] = MeshModExportDialog
        return MeshModExportDialog
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _mod_export_dialog_class():
    return globals().get("MeshModExportDialog") or __getattr__("MeshModExportDialog")


def _restored_refit_source(asset):
    from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext

    entry = asset.entry
    return ArchiveWorkflowDependencyContext(
        entry, (entry,),
        {entry.path.replace("\\", "/").strip("/").casefold(): (entry,)},
        {entry.basename.casefold(): (entry,)},
        remote=False,
    )


class MeshEditorDirectOutputMixin:
    def _continue_editing_modified_mesh_requested(self) -> None:
        self._start_archive_browser_result_requested(continue_editing=True)

    def _start_archive_browser_result_requested(self, *, continue_editing: bool = False) -> None:
        entry = self._mesh_output_target()
        if entry is None:
            return
        if not self._standalone_export_validation_ok():
            self.status_message_requested.emit("Run validation successfully before adding an edited archive result.", True)
            return
        if self._mesh_direct_output_busy() or self._standalone_action_worker_active():
            self.status_message_requested.emit("Wait for the current Mesh Editor task to finish.", True)
            return
        dependencies = self.archive_session_dependencies
        if dependencies is None:
            self.status_message_requested.emit("Reopen this mesh from Browse Archives to retain its source dependencies.", True)
            return
        from cdmw.services.local_mesh_source import has_inferred_game_path, is_local_mesh_entry

        if is_local_mesh_entry(entry) and not has_inferred_game_path(entry):
            self.status_message_requested.emit(
                "This loose mesh has no game-relative path, so it cannot be added to Browse Archives Edited Results.",
                True,
            )
            return
        from cdmw.services.mesh_asset_context import asset_archive_dependencies, asset_preview_leases

        controller = self.standalone_controller
        sources = {entry.identity: dependencies}
        session = controller.mesh_service._session(controller.active_session_id)
        with session.export_lock:
            context = session.archive_refit_context
        for asset in getattr(context, "assets", ()):
            if asset.entry.identity == entry.identity:
                continue
            source = asset_archive_dependencies(asset)
            if source is None:
                if asset_preview_leases(asset):
                    self.status_message_requested.emit("Reopen every Refit source from Browse Archives to retain its dependencies.", True)
                    return
                # A resumed draft restores each source from its saved bytes, without the
                # archive context it was opened with. Its edited mesh is all the result
                # needs of it; shared files come from the target's own context.
                source = _restored_refit_source(asset)
            sources[asset.entry.identity] = source
        captured = tuple((identity, tuple(replace(candidate) for candidate in source.entries))
                         for identity, source in sources.items())
        from cdmw.services.mesh_archive_results import capture_mesh_archive_material_context
        materials = {material.source_identity: material
                     for source in sources.values() for material in source.material_contexts}
        try:
            if (self.archive_material_context_verified_for_rust
                    and self.archive_material_context_source_identity == entry.identity):
                material = capture_mesh_archive_material_context(entry,
                    self.standalone_archive_material_preview_model, self.archive_material_context_package_path)
                if material is not None:
                    materials[entry.identity] = material
            for asset in getattr(context, "assets", ()):
                if asset.entry.identity == entry.identity:
                    continue
                lease = next((held for owner in asset_preview_leases(asset)
                              if (held := getattr(owner, "lease", None)) is not None), None)
                material = capture_mesh_archive_material_context(asset.entry, asset.source.mesh,
                    getattr(lease, "package_dir", ""))
                if material is not None:
                    materials[asset.entry.identity] = material
        except (OSError, RuntimeError, ValueError) as exc:
            self.status_message_requested.emit(str(exc), True)
            return
        root = workspace_paths(Path(self.settings.fileName()).parent)["archive_cache_root"] / "mesh_editor_results"
        self._start_mesh_direct_output_worker("archive_result", entry, output_path=root,
            archive_dependency_sources=captured, archive_material_sources=tuple(materials.values()),
            continue_editing=continue_editing)

    def _mesh_output_target(self) -> _tab.ArchiveEntry | None:
        entry = self._current_target_entry()
        if not isinstance(entry, _tab.ArchiveEntry):
            self.status_message_requested.emit(
                "Open an archive mesh before creating a Mesh Editor output.",
                True,
            )
            return None
        return entry

    def _mesh_direct_output_busy(self) -> bool:
        return self.standalone_output_thread is not None or self.standalone_output_worker is not None

    def _session_has_no_mesh_changes(
        self,
        controller,
        session_id: str,
        *,
        keep_layers: tuple[str, ...] = (),
        jiggle_transfer: object | None = None,
        body_hiding: object | None = None,
    ) -> bool:
        """True when only live textures or baked PBR materials changed in this session."""
        if keep_layers or jiggle_transfer is not None or body_hiding is not None:
            return False
        from cdmw.services.mesh_archive_results import RESULT_NOTES

        dependencies = getattr(self, "archive_session_dependencies", None)
        if any(
            getattr(candidate, "prepared_note", "") in RESULT_NOTES
            for candidate in getattr(dependencies, "entries", ())
        ):
            return False
        try:
            mesh_service = getattr(controller, "mesh_service", None)
            session = mesh_service._session(session_id)
        except (AttributeError, KeyError, RuntimeError, TypeError):
            return False
        from cdmw.services.mesh_live_texture_output import can_build_textures_alone

        return can_build_textures_alone(mesh_service, session_id, session)

    def _start_mesh_mod_build_requested(self) -> None:
        entry = self._mesh_output_target()
        if entry is None:
            return
        from cdmw.services.local_mesh_source import has_inferred_game_path, is_local_mesh_entry

        if is_local_mesh_entry(entry) and not has_inferred_game_path(entry):
            controller = getattr(self, "standalone_controller", None)
            mesh_service = getattr(controller, "mesh_service", None)
            active_id = getattr(controller, "active_session_id", None)
            session_obj = None
            if mesh_service is not None and active_id:
                try:
                    session_obj = mesh_service._session(active_id)
                except KeyError:
                    session_obj = None
            fmt = str(
                getattr(getattr(session_obj, "working_mesh", None), "format", "")
                or Path(str(getattr(entry, "path", "") or "")).suffix.lstrip(".")
            ).strip().lower()
            alt_action = "Export PAC As…" if fmt == "pac" else "Export Mesh File"
            message = (
                "This loose mesh has no game-relative path, so Build Mod cannot place it in a DMM mod folder. "
                f"Use {alt_action} to save the edited file, or place the file inside a game-path folder structure."
            )
            self.status_message_requested.emit(message, True)
            _tab.QMessageBox.warning(self, "Build Mod", message)
            return
        textures_only = False
        if not self._standalone_export_validation_ok():
            # Edited textures or baked PBR materials alone still make a mod (step 8): with
            # no mesh change there is nothing to validate, and the mesh stays as it is.
            from cdmw.ui.mesh_editor.live_edit.end_edit_prompt import unfinished_editor_steps

            plan = self._live_texture_plan() if hasattr(self, "_live_texture_plan") else None
            baked_check = self._baked_pbr_plan(entry) if hasattr(self, "_baked_pbr_plan") else None
            if self._edited_textures_blocked(plan):
                return
            has_texture_outputs = bool(plan is not None and plan.outputs)
            has_baked_outputs = bool(baked_check is not None and (baked_check.outputs or baked_check.blocked))
            controller = self.standalone_controller
            textures_only = bool(
                (has_texture_outputs or has_baked_outputs)
                and not unfinished_editor_steps(self)
                and controller is not None
                and self._session_has_no_mesh_changes(controller, controller.active_session_id)
            )
            if not textures_only:
                self.status_message_requested.emit("Run validation successfully before building a mesh mod.", True)
                _tab.QMessageBox.warning(self, "Build Mod", "Run validation successfully before building a mesh mod.")
                return
        controller = self.standalone_controller
        if self._mesh_direct_output_busy() or self._standalone_action_worker_active():
            self.status_message_requested.emit("Wait for the current Mesh Editor task to finish.", True)
            return
        session_id = controller.active_session_id
        revision = self.standalone_export_validation_revision
        session = controller.mesh_service._session(controller.active_session_id)
        hair = session.hair_state
        if hair is not None:
            hair_texture_plan = self._live_texture_plan() if hasattr(self, "_live_texture_plan") else None
            if self._edited_textures_blocked(hair_texture_plan):
                return
            hair_baked_plan = self._baked_pbr_plan(entry) if hasattr(self, "_baked_pbr_plan") else None
            if self._baked_pbr_blocked(hair_baked_plan):
                return
            hair_payload = hair.payload
            template = hair_payload["template"]
            character = str(template.get("character") or "Damiane")
            style_name = str(hair_payload.get("style_name") or "Custom Hair")
            stem = str(template.get("target_stem") or "")
            from cdmw.services.dmm_send import DMM_FOLDER_SETTING, find_dmm
            from cdmw.services.archive_extraction_service import find_available_output_path

            dmm_install = find_dmm(str(self.settings.value(DMM_FOLDER_SETTING, "") or ""))
            MeshModExportDialog = _mod_export_dialog_class()
            dialog = MeshModExportDialog(
                self,
                title=f"{character} - {style_name}",
                description=f"Hair Tools mod for {character}. Not tested in game.",
                output_parent=str(self.settings.value("mesh_editor/last_mod_output_dir", "") or ""),
                output_choice=str(self.settings.value("mesh_editor/last_hair_output_choice", "hair_add") or "hair_add"),
                manager_profile="dmm",
                hair_mode=True,
                hair_stem=stem,
                hair_character=character,
                dmm_install=dmm_install,
            )
            try:
                if dialog.exec() != dialog.DialogCode.Accepted:
                    return
                output_choice, kind, manager_profile, _suffix = dialog.manager.currentData()
                package_info = dialog.package_info()
                output_path = dialog.output_path()
                create_zip = dialog.create_zip.isChecked()
                open_folder = dialog.open_folder.isChecked()
                hair_target_stem = dialog.target_stem()
                hair_custom_icon = dialog.custom_icon()
                send_to_dmm = dialog.send_to_dmm_enabled()
                dmm_mods = dialog.dmm_mods_dir()
            finally:
                dialog.deleteLater()
            hair_export_mode = {
                "hair_add": "add_additive",
                "hair_add_full": "add_full",
                "hair_replace_loose": "replace_loose",
            }.get(output_choice, "add_additive")
            is_hair_textures_only = bool(textures_only and hair_export_mode == "replace_loose")
            current_target = self._current_target_entry()
            if (
                self.standalone_controller is not controller
                or controller.active_session_id != session_id
                or current_target is None
                or current_target.identity != entry.identity
                or self.standalone_export_validation_revision != revision
                or not (is_hair_textures_only or self._standalone_export_validation_ok())
            ):
                self.status_message_requested.emit(
                    "The hairstyle changed while choosing output. Validate it again before building.", True,
                )
                return
            self.settings.setValue("mesh_editor/last_hair_output_choice", output_choice)
            if send_to_dmm and dmm_mods is not None:
                output_root = output_path
                send_to_dmm_mods = dmm_mods
                create_zip = False
            else:
                self.settings.setValue("mesh_editor/last_mod_output_dir", str(output_path.parent))
                output_root = find_available_output_path(output_path)
                reserved = set()
                while create_zip and output_root.with_name(output_root.name + ".zip").exists():
                    reserved.add(str(output_root).lower())
                    output_root = find_available_output_path(output_path, reserved)
                send_to_dmm_mods = None
            self._start_mesh_direct_output_worker(
                kind,
                entry,
                output_path=output_root,
                manager_profile=manager_profile,
                package_info=package_info,
                create_zip=create_zip,
                open_folder=open_folder,
                saved_work_root=self.mesh_editor_draft_root,
                hair_export_mode=hair_export_mode,
                hair_target_stem=hair_target_stem,
                hair_custom_icon_path=hair_custom_icon,
                send_to_dmm_mods=send_to_dmm_mods,
                texture_outputs=hair_texture_plan.outputs if hair_texture_plan is not None else (),
                baked_pbr_plan=hair_baked_plan,
                textures_only=is_hair_textures_only,
            )
            return
        bodies, named = self._mesh_mod_body_entries(controller, entry)
        texture_plan_with_body = self._live_texture_plan() if hasattr(self, "_live_texture_plan") else None
        # Include the body starts off, and the body's textures are left out with it.
        texture_plan = (self._live_texture_plan(include_body=False)
                        if bodies and texture_plan_with_body is not None else texture_plan_with_body)
        if self._edited_textures_blocked(texture_plan):
            return
        baked_plan_with_body = self._baked_pbr_plan(named, include_body=True) if hasattr(self, "_baked_pbr_plan") else None
        baked_plan = (self._baked_pbr_plan(named, include_body=False)
                      if bodies and baked_plan_with_body is not None else baked_plan_with_body)
        if self._baked_pbr_blocked(baked_plan):
            return
        combined_plan_lines = (
            (texture_plan.plan_lines if texture_plan is not None else ())
            + (baked_plan.plan_lines if baked_plan is not None else ())
        )
        combined_plan_lines_with_body = (
            (texture_plan_with_body.plan_lines if texture_plan_with_body is not None else ())
            + (baked_plan_with_body.plan_lines if baked_plan_with_body is not None else ())
        )
        stem = Path(str(named.basename or "mesh")).stem or "mesh"
        from cdmw.services.archive_extraction_service import find_available_output_path
        from cdmw.services.mesh_lod_output import broken_lod_parts, can_transfer_pac_shape, deletes_pac_faces
        offer_lods = not textures_only and can_transfer_pac_shape(session)
        broken_lods = () if textures_only else broken_lod_parts(session)
        offer_lod_trim = not textures_only and deletes_pac_faces(session)
        # Read through the module so a replaced MeshModExportDialog (AI tools and
        # automation answer the dialog that way) is the one shown.
        MeshModExportDialog = _mod_export_dialog_class()
        dialog = MeshModExportDialog(
            self,
            title=f"{stem} Mesh Mod",
            description=f"Mesh Editor replacement for {named.path}.",
            output_parent=str(self.settings.value("mesh_editor/last_mod_output_dir", "") or ""),
            output_choice=str(self.settings.value("mesh_editor/last_mod_output_choice", "") or ""),
            manager_profile=str(self.settings.value("mesh_editor/last_mod_manager_profile", "dmm") or "dmm"),
            body_files=tuple(item.basename for item in bodies),
            **({"offer_pac_shape_transfer": True} if offer_lods else {}),
            **({"broken_lod_parts": broken_lods} if broken_lods else {}),
            **({"offer_lod_trim": True} if offer_lod_trim else {}),
            texture_plan=combined_plan_lines,
            texture_plan_with_body=(combined_plan_lines_with_body if bodies and combined_plan_lines_with_body else None),
            **({"refit_panels": refit_panels} if (refit_panels := self._refit_output_panels(controller, session_id, entry, bodies)) else {}),
        )
        jiggle_transfer = body_hiding = jiggle_history = None
        send_to_new_item = False
        port_strict = None
        from cdmw.services.mesh_refit_body_sources import is_reference_body_entry

        from cdmw.services.mesh_asset_context import is_item_set

        editing_set = is_item_set(getattr(controller.mesh_service._session(session_id), "archive_refit_context", None))
        if bodies and (editing_set or all(is_reference_body_entry(item) for item in bodies)):
            # A DMM or local body is a read-only reference: Build Mod never ships it.
            dialog.include_body.setChecked(False)
            dialog.include_body.setEnabled(False)
            dialog.include_body_hint.setText(dialog.tr(
                "The body drives the fit and is never written into the mod (a body loaded into a worn set, "
                "or one from a DMM mod or a local file)."))
        try:
            if dialog.exec() != dialog.DialogCode.Accepted:
                return
            output_choice, kind, manager_profile, _suffix = dialog.manager.currentData()
            package_info = dialog.package_info()
            output_path = dialog.output_path()
            create_zip = dialog.create_zip.isChecked()
            open_folder = dialog.open_folder.isChecked()
            include_body = dialog.include_body.isChecked()
            keep_layers = dialog.kept_layers()
            shape_box = getattr(dialog, "transfer_pac_shape", None)
            transfer_pac_shape = bool(offer_lods and shape_box is not None and shape_box.isChecked())
            repair_lods = not broken_lods or dialog.repair_lods.isChecked()
            trim_lods = not offer_lod_trim or dialog.trim_lods.isChecked()
            if getattr(dialog, "jiggle_panel", None) is not None:
                jiggle_transfer = dialog.jiggle_transfer_settings()
                jiggle_history = dialog.jiggle_history()
                body_hiding = dialog.body_hiding_choice()
                send_to_new_item = dialog.send_to_new_item()
                port_strict = dialog.port_strict_palette()
        finally:
            dialog.deleteLater()
        if jiggle_history is not None:
            self._keep_refit_output_settings(controller, session_id, jiggle_history, body_hiding)
        if port_strict is not None:
            self._keep_port_strictness(controller, session_id, port_strict)
        self._pending_port_new_item = None
        if send_to_new_item and refit_panels and refit_panels.get("cross_body"):
            port = refit_panels["cross_body"]
            self._pending_port_new_item = (str(named.path), port["wearer"])
        current_target = self._current_target_entry()
        if (
            self.standalone_controller is not controller
            or controller.active_session_id != session_id
            or current_target is None
            or current_target.identity != entry.identity
            or self.standalone_export_validation_revision != revision
            or not (textures_only or self._standalone_export_validation_ok())
        ):
            self.status_message_requested.emit("Validation result ignored because the mesh changed; run validation again.", True)
            return
        if include_body and bodies:
            # The body is in the mod, so are the textures only it uses.
            texture_plan = texture_plan_with_body
            if self._edited_textures_blocked(texture_plan):
                return
            baked_plan = baked_plan_with_body
            if self._baked_pbr_blocked(baked_plan):
                return
        has_texture_or_baked_outputs = bool(
            (texture_plan is not None and texture_plan.outputs)
            or (baked_plan is not None and baked_plan.outputs)
        )
        if textures_only and not self._session_has_no_mesh_changes(
            controller, session_id, keep_layers=keep_layers,
            jiggle_transfer=jiggle_transfer, body_hiding=body_hiding,
        ):
            self.status_message_requested.emit("Run validation successfully before building a mesh mod.", True)
            return
        # A file whose broken LODs are rebuilt is written even when the mesh itself was not edited.
        rebuilds_lods = bool(broken_lods and repair_lods)
        if not textures_only and not rebuilds_lods and has_texture_or_baked_outputs and self._session_has_no_mesh_changes(
            controller,
            session_id,
            keep_layers=keep_layers,
            jiggle_transfer=jiggle_transfer,
            body_hiding=body_hiding,
        ):
            textures_only = True
        if textures_only and not has_texture_or_baked_outputs:
            message = "No part in this mod uses the edited textures, so there is nothing to build."
            self.status_message_requested.emit(message, True)
            _tab.QMessageBox.warning(self, "Build Mod", message)
            return
        self.settings.setValue("mesh_editor/last_mod_output_dir", str(output_path.parent))
        self.settings.setValue("mesh_editor/last_mod_manager_profile", manager_profile)
        self.settings.setValue("mesh_editor/last_mod_output_choice", output_choice)
        output_root = find_available_output_path(output_path)
        reserved = set()
        while create_zip and output_root.with_name(output_root.name + ".zip").exists():
            reserved.add(str(output_root).lower())
            output_root = find_available_output_path(output_path, reserved)
        self._start_mesh_direct_output_worker(
            kind,
            entry,
            output_path=output_root,
            manager_profile=manager_profile,
            package_info=package_info,
            create_zip=create_zip,
            open_folder=open_folder,
            saved_work_root=self.mesh_editor_draft_root,
            include_refit_body=include_body,
            keep_layers=keep_layers,
            **({"transfer_pac_shape": True} if transfer_pac_shape and not textures_only else {}),
            **({} if repair_lods else {"repair_lods": False}),
            **({} if trim_lods else {"trim_lods": False}),
            texture_outputs=texture_plan.outputs if texture_plan is not None else (),
            baked_pbr_plan=baked_plan,
            textures_only=textures_only,
            **({"jiggle_transfer": jiggle_transfer} if jiggle_transfer is not None else {}),
            **({"body_hiding": body_hiding} if body_hiding is not None else {}),
        )

    def _refit_output_panels(self, controller, session_id, entry, bodies):
        """Build Mod panels for a Morph & Refit outfit with a Fit body; None otherwise."""
        if not bodies:
            return None
        import copy

        from cdmw.services.mesh_refit_extensions import session_extension
        from cdmw.services.mesh_service_morph_jiggle import session_history
        from cdmw.domain.mesh.body_hiding import BODY_HIDING_KEY, BodyHidingChoice

        from cdmw.services.mesh_archive_refit import archive_refit_body_assets
        from cdmw.services.mesh_asset_context import is_item_set

        service = controller.mesh_service
        try:
            session = service._session(session_id)
            state = service.cached_morph_state(session_id)
            context = getattr(session, "archive_refit_context", None)
            garments = set(getattr(getattr(state, "refit", None), "garment_submesh_indices", ()) or ())
            # Only a Morph & Refit outfit or worn set with one Fit body and bound garments.
            if context is None or not garments or len(archive_refit_body_assets(context, state)) != 1:
                return None
            history = copy.deepcopy(session_history(service, session_id))
            names = tuple(dict.fromkeys(part.name for index, part in enumerate(session.working_mesh.submeshes)
                                        if index in garments))
            record = session_extension(service, session_id, BODY_HIDING_KEY)
            hiding = BodyHidingChoice.from_dict(record) if record else None
        except (AttributeError, KeyError, ValueError):
            return None
        game_entry = entry

        def load_descriptor(stop_event):
            from cdmw.core.archive_extraction import read_archive_entry_data
            from cdmw.core.equipment_visibility import SHRINK_PATH
            from cdmw.domain.archives.filters import archive_entry_game_root
            from cdmw.services.local_mesh_source import is_local_mesh_entry
            from cdmw.services.mesh_layer_visibility import mounted_entries

            if is_local_mesh_entry(game_entry):
                raise ValueError("Standalone local mesh entries have no game archive descriptor.")
            key = SHRINK_PATH.casefold()
            found = mounted_entries(archive_entry_game_root(game_entry), lambda path: path == key,
                                    stop_event=stop_event)
            if key not in found:
                raise ValueError(f"The mounted game has no {SHRINK_PATH}.")
            return read_archive_entry_data(found[key], stop_event)[0]

        panels = {"jiggle_history": history, "part_names": names, "load_descriptor": load_descriptor,
                  "body_hiding": hiding}
        from cdmw.services.mesh_refit_cross_body import port_wearer, session_cross_body
        from cdmw.ui.mesh_editor.port_outfit_dialog import rig_label

        try:
            cross = session_cross_body(context)
        except ValueError:
            cross = None
        if cross is not None:
            wearer = port_wearer(cross.target_rig)
            panels["cross_body"] = {
                "summary": self.tr("Cross-body port ({source} to {target}): weights stay on bones the body's "
                                   "skeleton has. Build Mod replaces the outfit's own file, so whoever wears it "
                                   "gets the ported shape; for a separate item, send it to Create New Item.").format(
                    source=rig_label(cross.source_rig), target=rig_label(cross.target_rig)),
                "strict": cross.strict_palette, "wearer": wearer, "wearer_label": rig_label(cross.target_rig).split(" (")[0] if wearer else ""}
        return panels

    def _open_port_in_new_item(self, result) -> None:
        """Send to Create New Item: the built outfit PAC, wearable by the port's target body."""
        pending, self._pending_port_new_item = getattr(self, "_pending_port_new_item", None), None
        if pending is None or not result.output_path:
            return
        model_path, wearer = pending
        model = Path(result.output_path) / model_path
        window = self.window()
        owner = getattr(window, "owner", window)
        opener = getattr(owner, "open_new_item_studio", None)
        if not model.is_file():
            # An archive-group package keeps the PAC inside its archive; Create New Item opens a loose file.
            self.status_message_requested.emit(
                f"The ported outfit was built, but this mod has no loose copy of {model.name} to open in Create "
                "New Item. Build it as a DMM loose mod to send it.", True)
            return
        if not callable(opener):
            self.status_message_requested.emit(
                "The ported outfit was built, but Create New Item could not be opened from here.", True)
            return
        from cdmw.services.mesh_port_handoff import offer_port_handoff

        offer_port_handoff(str(model), wearer)
        opener(model_path=model)

    def _keep_port_strictness(self, controller, session_id, strict: bool) -> None:
        from dataclasses import replace as replace_settings

        from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY
        from cdmw.services.mesh_refit_cross_body import session_cross_body
        from cdmw.services.mesh_refit_extensions import set_session_extension

        service = controller.mesh_service
        try:
            settings = session_cross_body(service._session(session_id).archive_refit_context)
            if settings is not None and settings.strict_palette != strict:
                set_session_extension(service, session_id, CROSS_BODY_KEY,
                                      replace_settings(settings, strict_palette=bool(strict)).to_dict())
        except (AttributeError, KeyError, ValueError) as exc:
            self.status_message_requested.emit(f"The port's palette check was not changed: {exc}", True)

    def _keep_refit_output_settings(self, controller, session_id, history, body_hiding) -> None:
        """Keep the accepted Build Mod settings on the session, so drafts carry them."""
        from cdmw.domain.mesh.body_hiding import BODY_HIDING_KEY
        from cdmw.domain.mesh.jiggle_transfer import JIGGLE_TRANSFER_KEY
        from cdmw.services.mesh_refit_extensions import set_session_extension

        service = controller.mesh_service
        try:
            session = service._session(session_id)
            session.jiggle_transfer_history = history
            set_session_extension(service, session_id, JIGGLE_TRANSFER_KEY,
                                  None if history.current is None else history.current.to_dict())
            set_session_extension(service, session_id, BODY_HIDING_KEY,
                                  None if body_hiding is None else body_hiding.to_dict())
        except (AttributeError, KeyError, ValueError) as exc:
            self.status_message_requested.emit(f"Morph & Refit output settings were not kept: {exc}", True)

    def _baked_pbr_blocked(self, baked_plan) -> bool:
        if baked_plan is None or not getattr(baked_plan, "blocked", ()):
            return False
        message = "Baked PBR material conversion cannot proceed:\n\n" + "\n".join(baked_plan.plan_lines)
        self.status_message_requested.emit(message, True)
        _tab.QMessageBox.warning(self, "Build Mod", message)
        return True

    def _edited_textures_blocked(self, texture_plan) -> bool:
        """Stop Build Mod, saying why, when an edited texture the mod holds cannot be written."""

        if texture_plan is None or not texture_plan.refusals:
            return False
        # Every edited texture with its status: the blocked ones say why.
        message = "Some edited textures cannot be written:\n\n" + "\n".join(texture_plan.plan_lines)
        self.status_message_requested.emit(message, True)
        _tab.QMessageBox.warning(self, "Build Mod", message)
        return True

    def _mesh_mod_body_entries(self, controller, entry) -> tuple[tuple, object]:
        """Return the body files Build Mod leaves out by default, and the file to name the mod after.

        They are the body a Fit in this session follows, or one an earlier
        pass's Fit followed and this pass carries forward.
        """
        from cdmw.services.mesh_archive_refit import archive_refit_body_assets
        from cdmw.services.mesh_archive_results import BODY_RESULT_NOTE

        service, session_id = controller.mesh_service, controller.active_session_id
        session = service._session(session_id)
        with session.export_lock:
            context = session.archive_refit_context
        assets = tuple(getattr(context, "assets", ()))
        if context is None:
            bodies = [entry] if getattr(entry, "prepared_note", "") == BODY_RESULT_NOTE else []
        else:
            bodies = [asset.entry for asset in archive_refit_body_assets(context, service.cached_morph_state(session_id))]
        loaded = {asset.entry.identity for asset in assets} | {entry.identity}
        dependencies = getattr(self, "archive_session_dependencies", None)
        bodies.extend(candidate for candidate in getattr(dependencies, "entries", ())
                      if candidate.prepared_note == BODY_RESULT_NOTE and candidate.identity not in loaded)
        body_identities = {item.identity for item in bodies}
        named = entry if entry.identity not in body_identities else next(
            (asset.entry for asset in assets if asset.entry.identity not in body_identities), entry)
        return tuple(bodies), named

    def _start_mesh_direct_output_worker(
        self,
        kind: str,
        entry: _tab.ArchiveEntry,
        *,
        output_path: Path | None = None,
        mutation_service: object | None = None,
        manager_profile: str = "dmm",
        package_info: ModPackageInfo | None = None,
        create_zip: bool = False,
        open_folder: bool = False,
        archive_dependency_sources: tuple = (),
        archive_material_sources: tuple = (),
        continue_editing: bool = False,
        saved_work_root: Path | None = None,
        include_refit_body: bool = False,
        keep_layers: tuple[str, ...] = (),
        transfer_pac_shape: bool = False,
        repair_lods: bool = True,
        trim_lods: bool = True,
        texture_outputs: tuple = (),
        baked_pbr_plan: object | None = None,
        textures_only: bool = False,
        hair_export_mode: str = "add_additive",
        hair_target_stem: str = "",
        hair_custom_icon_path: Path | None = None,
        send_to_dmm_mods: Path | None = None,
        jiggle_transfer: object | None = None,
        body_hiding: object | None = None,
    ) -> bool:
        controller = self.standalone_controller
        if controller is None or not controller.active_session_id:
            return False
        if self._mesh_direct_output_busy() or self._standalone_action_worker_active():
            self.status_message_requested.emit("Wait for the current Mesh Editor task to finish.", True)
            return False
        self.standalone_output_request_id += 1
        request_id = self.standalone_output_request_id
        extra = {"archive_dependency_sources": archive_dependency_sources,
                 "archive_material_sources": archive_material_sources} if kind == "archive_result" else {}
        if hair_export_mode and hair_export_mode != "add_additive":
            extra["hair_export_mode"] = str(hair_export_mode)
        if hair_target_stem:
            extra["hair_target_stem"] = str(hair_target_stem)
        if hair_custom_icon_path is not None:
            extra["hair_custom_icon_path"] = hair_custom_icon_path
        if send_to_dmm_mods is not None:
            extra["send_to_dmm_mods"] = send_to_dmm_mods
        if jiggle_transfer is not None:
            extra["jiggle_transfer"] = jiggle_transfer
        if body_hiding is not None:
            extra["body_hiding"] = body_hiding
        if transfer_pac_shape:
            extra["transfer_pac_shape"] = True
        if not repair_lods:
            extra["repair_lods"] = False
        if not trim_lods:
            extra["trim_lods"] = False
        has_baked_pbr = bool(baked_pbr_plan is not None and getattr(baked_pbr_plan, "outputs", ()))
        if texture_outputs or has_baked_pbr:
            from cdmw.app.app_folder import workspace_temp_folder

            # The editor session's folder is gone after Finish; encode in workspace\temp.
            extra["texture_outputs"] = tuple(texture_outputs)
            extra["texture_work_root"] = workspace_temp_folder() / "mesh-texture-output"
            extra["textures_only"] = bool(textures_only)
        if has_baked_pbr:
            extra["baked_pbr_plan"] = baked_pbr_plan
        if kind != "archive_result":
            from cdmw.services.mesh_archive_results import RESULT_NOTES
            dependencies = getattr(self, "archive_session_dependencies", None)
            inherited = tuple(replace(candidate) for candidate in getattr(dependencies, "entries", ())
                              if candidate.prepared_note in RESULT_NOTES)
            if inherited:
                extra["inherited_archive_outputs"] = inherited
        worker = _tab.MeshDirectOutputWorker(
            request_id,
            controller.mesh_service,
            controller.active_session_id,
            replace(entry) if kind == "archive_result" else entry,
            kind=kind,
            output_path=output_path,
            manager_profile=manager_profile,
            package_info=package_info,
            create_zip=create_zip,
            expected_mesh_revision=self.standalone_export_validation_revision,
            texture_updates_waiter=self._wait_for_dotnet_export_updates,
            saved_work_root=saved_work_root,
            include_refit_body=include_refit_body,
            keep_layers=keep_layers,
            **extra,
        )
        thread = QThread(self)
        progress = QProgressDialog("Preparing mesh-only output...", "Cancel", 0, 100, self)
        progress.setWindowTitle("Mesh Editor")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(250)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.canceled.connect(self._cancel_mesh_direct_output_worker)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress_changed.connect(self._handle_mesh_direct_output_progress)
        worker.completed.connect(
            lambda target_id, result, service=mutation_service, reveal=open_folder, resume=continue_editing: QTimer.singleShot(
                0,
                self,
                lambda: self._handle_mesh_direct_output_completed(
                    target_id, result, mutation_service=service, open_folder=reveal, continue_editing=resume,
                ),
            )
        )
        worker.cancelled.connect(self._handle_mesh_direct_output_cancelled)
        worker.error.connect(self._handle_mesh_direct_output_error)
        worker.finished.connect(
            lambda target_worker=worker: self._finish_mesh_direct_output_worker_thread(target_worker),
            Qt.DirectConnection,
        )
        thread.finished.connect(
            lambda target_thread=thread, target_worker=worker: self._cleanup_mesh_direct_output_worker(
                target_thread,
                target_worker,
            )
        )
        self.standalone_output_thread = thread
        self.standalone_output_worker = worker
        self.standalone_output_progress = progress
        self.standalone_output_kind = kind
        thread.start(QThread.LowPriority)
        return True

    def _handle_mesh_direct_output_progress(self, request_id: int, percent: int, message: str) -> None:
        if int(request_id) != int(self.standalone_output_request_id):
            return
        progress = self.standalone_output_progress
        # After Cancel the worker still reports until it reaches its next check, and a
        # cancelled QProgressDialog shows itself again on the next setValue: the build
        # looked as if Cancel had not been taken. A cancelled dialog stays closed.
        if progress is not None and not progress.wasCanceled():
            progress.setValue(max(0, min(100, int(percent))))
            progress.setLabelText(str(message or "Preparing mesh-only output..."))

    def _handle_mesh_direct_output_completed(
        self,
        request_id: int,
        result: object,
        *,
        mutation_service: object | None = None,
        open_folder: bool = False,
        continue_editing: bool = False,
    ) -> None:
        if int(request_id) != int(self.standalone_output_request_id):
            return
        if not isinstance(result, _tab.MeshDirectOutputResult):
            self._handle_mesh_direct_output_error(request_id, "Mesh output returned an invalid result.")
            return
        if result.kind == "archive_result":
            from cdmw.services.mesh_archive_results import MeshArchiveResult
            prepared = result.archive_result
            controller = self.standalone_controller
            if not isinstance(prepared, MeshArchiveResult) or controller is None:
                return
            try:
                session = controller.mesh_service._session(controller.active_session_id)
                current = (session.session_id, session.revision, session.material_generation)
            except (KeyError, RuntimeError):
                return
            if current != (prepared.session_id, prepared.mesh_revision, prepared.material_generation):
                self.status_message_requested.emit("Edited archive result ignored because the mesh changed; validate it again.", True)
                return
            if continue_editing:
                self._continue_from_prepared_archive_result(request_id, prepared)
                return
            self.archive_result_ready.emit(replace(prepared, draft_lineage=dict(self.mesh_editor_draft_lineage or {})))
            self.status_message_requested.emit("Edited meshes added to Browse Archives with their source dependencies.", False)
            return
        output = str(result.output_path or "")
        self.status_message_requested.emit(
            f"Mesh Editor {result.kind.replace('_', ' ')} output ready: {output}",
            False,
        )
        self._open_port_in_new_item(result)
        if result.saved_work_record is not None:
            self.status_message_requested.emit(
                "The mod and its editing state are saved. Continue Earlier Work reopens them.", False,
            )
        elif result.saved_work_error:
            self.status_message_requested.emit(
                f"The mod was built, but its editing state was not saved: {result.saved_work_error}", True,
            )
        for note in getattr(result, "notes", ()):
            self.status_message_requested.emit(note, True)
        if result.zip_path is not None:
            self.status_message_requested.emit(f"ZIP written to {result.zip_path}", False)
        if open_folder and result.output_path is not None:
            _tab.QDesktopServices.openUrl(_tab.QUrl.fromLocalFile(str(result.output_path)))

    def _continue_from_prepared_archive_result(self, request_id: int, prepared: object) -> None:
        if int(request_id) != int(self.standalone_output_request_id):
            return
        controller = self.standalone_controller
        if controller is None:
            return
        try:
            session = controller.mesh_service._session(controller.active_session_id)
        except (KeyError, RuntimeError):
            return
        if (session.session_id, session.revision, session.material_generation) != (
                prepared.session_id, prepared.mesh_revision, prepared.material_generation):
            self.status_message_requested.emit("The mesh changed before continuing; validate it again.", True)
            return
        if self._mesh_direct_output_busy():
            QTimer.singleShot(10, self, lambda: self._continue_from_prepared_archive_result(request_id, prepared))
            return
        from cdmw.ui.archive_browser.workflow_dependencies import archive_result_dependency_context
        from cdmw.ui.mesh_editor.saved_work_launch import next_pass_draft_request
        dependencies = archive_result_dependency_context(prepared)
        # Computed before the open, which closes this session and its lineage.
        draft_request = next_pass_draft_request(self.mesh_editor_draft_lineage, prepared)
        material_context = {}
        saved_materials = dependencies.material_context_for(dependencies.selected_entry)
        if saved_materials is not None:
            try:
                material_context = saved_materials.open_arguments()
            except (OSError, RuntimeError, ValueError) as exc:
                self.status_message_requested.emit(str(exc), True)
                return
        self.open_archive_session(
            dependencies.selected_entry, archive_dependencies=dependencies,
            draft_request=draft_request, **material_context,
        )

    def _handle_mesh_direct_output_cancelled(self, request_id: int, message: str) -> None:
        if int(request_id) == int(self.standalone_output_request_id):
            self.status_message_requested.emit(str(message or "Mesh output cancelled."), False)

    def _handle_mesh_direct_output_error(self, request_id: int, message: str) -> None:
        if int(request_id) == int(self.standalone_output_request_id):
            self.status_message_requested.emit(f"Mesh output failed: {message}", True)
            # Build Mod closes its progress dialog with no mod on disk; a status
            # line alone is easy to miss, so say why the mod was not written.
            if self.standalone_output_kind in {"loose_mod", "overlay_package"}:
                _tab.QMessageBox.warning(self, "Build Mod", f"The mod was not built.\n\n{message}")

    def _cleanup_mesh_direct_output_worker(self, thread: QThread, worker: object) -> None:
        if not thread.wait(0):
            QTimer.singleShot(
                0,
                lambda target_thread=thread, target_worker=worker: self._cleanup_mesh_direct_output_worker(
                    target_thread,
                    target_worker,
                ),
            )
            return
        if self.standalone_output_thread is not thread or self.standalone_output_worker is not worker:
            worker.deleteLater()
            thread.deleteLater()
            return
        self.standalone_output_thread = None
        self.standalone_output_worker = None
        self.standalone_output_kind = ""
        progress = self.standalone_output_progress
        if progress is not None:
            progress.close()
            progress.deleteLater()
            self.standalone_output_progress = None
        worker.deleteLater()
        thread.deleteLater()

    def _finish_mesh_direct_output_worker_thread(self, worker: object) -> None:
        """Return a Python worker to Qt's UI thread before its native thread exits."""

        current = QThread.currentThread()
        worker_thread = getattr(worker, "thread", None)
        move_to_thread = getattr(worker, "moveToThread", None)
        if callable(worker_thread) and callable(move_to_thread) and worker_thread() is current:
            move_to_thread(self.thread())
        current.quit()

    def _cancel_mesh_direct_output_worker(self, *, invalidate_result: bool = False) -> None:
        if invalidate_result:
            self.standalone_output_request_id += 1
        worker = self.standalone_output_worker
        stop = getattr(worker, "stop", None)
        if callable(stop):
            try:
                stop()
            except RuntimeError:
                pass
