"""Preview, placement, import, and icon interactions for the New Item model panel."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog

from cdmw.services.settings_service import app_settings
from cdmw.domain.new_item.spec import IconSource, ModelSource
from cdmw.ui.new_item.model_import import ModelPlacement
from cdmw.ui.new_item.ui_kit import EDIT, OK, WARN

IMPORT_FILE_FILTER = (
    "Model files (*.gltf *.glb *.obj *.dae *.fbx *.zip);;glTF / GLB (*.gltf *.glb);;Wavefront OBJ (*.obj);;"
    "Collada DAE (*.dae);;FBX, converted with Blender (*.fbx);;Zip with a model inside (*.zip);;All files (*)"
)
IMPORT_DIR_SETTING = "ui/new_item_import_dir"
NO_MODEL = "This template has no model that can be changed. The new item looks like the template."


class ModelPanelPreviewMixin:
    def _installed_model_loaded(self):
        self.show_installed_reference.setChecked(True)
        self.view_mode.setCurrentIndex(self.view_mode.findData('side_by_side'))
        self._installed_reference_changed()

    def _installed_reference_changed(self, *_args):
        source = self._controller.installed_reference
        self.show_installed_reference.setEnabled(source is not None)
        self.clear_reference_button.setEnabled(source is not None and not self._controller.busy)
        self.reference_name.setText(source.chosen_path.name if source is not None else '')
        self._preview_mesh_token = None
        self.refresh_preview()

    def _clear_icon_thumbnail(self) -> None:
        thumb = getattr(self, "icon_thumbnail", None)
        if thumb is not None:
            thumb.clear()
            thumb.setVisible(False)

    def _icon_source_changed(self, keep: bool) -> None:
        self._controller.draft.icon = IconSource.TEMPLATE if keep else IconSource.GENERATED
        for widget in (self.icon_source, self.icon_file_button, self.icon_folder_button):
            widget.setEnabled(not keep)
        if keep:
            self._clear_icon_thumbnail()
        self._controller.invalidate_plan()

    def _character_preview_changed(self, _checked: bool) -> None:
        """Rebuild only the preview reference; item placement and output stay untouched."""

        self._preview_mesh_token = None
        self.refresh_preview()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        super().showEvent(event)
        self._show_preview_timer.start()

    @contextmanager
    def deferred_preview(self):
        """Component selection/inclusion edits: mark the viewport out of date instead of
        rebuilding it for every click. Refresh preview applies them in one rebuild."""

        self._preview_hold += 1
        try:
            yield
        finally:
            self._preview_hold -= 1

    def mark_preview_stale(self) -> None:
        if self._preview_stale:
            return
        self._preview_stale = True
        self.preview_stale_label.setVisible(True)
        self.preview_status.setText("")
        self.capture_inline_button.setEnabled(False)
        # The scene on screen belongs to the previous selection: no gizmo or numbers on it.
        self.preview.set_gizmo_enabled(False)
        self._refresh_placement_enabled()

    def _clear_preview_stale(self) -> None:
        if not self._preview_stale:
            return
        self._preview_stale = False
        self.preview_stale_label.setVisible(False)
        self._refresh_placement_enabled()

    def refresh_preview(self, *, force: bool = False) -> None:
        """Show the selected item source in the inline resident viewport."""

        if self._controller._shutdown_requested:
            return
        if self._preview_hold and not force:
            self.mark_preview_stale()
            return
        self._appearance_preview_timer.stop()
        window = self.window()
        if not (self.isVisible() or (window is not None and window.isVisible())):
            return
        if hasattr(self,"dyes") and self.dyes.isChecked() and self.dyes.preview.isChecked():
            from cdmw.ui.new_item.dye_preview import variant_dye_preview_source
            try:
                token,build=variant_dye_preview_source(self._controller)
            except ValueError as exc:
                self.dyes.state.setText(str(exc))
                return
            self._preview_mesh_token=token
            self.preview.show(build, token=token, framing_key=self._controller.draft.template_key)
            return
        self._clear_preview_stale()
        # Only Model & Placement has the box: the steps that borrow the viewport show the item alone.
        # Their camera would otherwise stay where the character's feet are now.
        editable = self.preview.placement_editable
        show_character = editable and self.show_character.isChecked()
        template_key = self._controller.draft.template_key
        framing_key = template_key if show_character or not self.show_character.isChecked() else (template_key, "alone")
        show_reference = self.show_installed_reference.isChecked() and self._controller.installed_reference is not None
        imported = self._controller.model_import
        template_model = imported is None and self._controller.model_result is None
        source = self._controller.item_preview_source(
            include_character=show_character,
            include_installed_reference=show_reference,
            editable_template=template_model and editable,
        )
        if source is None:
            self.preview.show(None)
            if self._controller.draft.template_key is not None and not self._has_model():
                self.preview.placeholder.setText(NO_MODEL)
            self.capture_inline_button.setEnabled(False)
            self._preview_mesh_token = None
            return
        token, build = source
        if imported is not None or show_character or show_reference or template_model:
            if token != self._preview_mesh_token:
                self.capture_inline_button.setEnabled(False)
            self._preview_mesh_token = token
            placement = self._controller.model_placement if imported is not None or template_model else ModelPlacement()
            model_bounds = getattr(imported, "cached_baked_bounds", None)
            self.preview.show_placement(
                build,
                token=token,
                placement=placement,
                model_bounds=model_bounds,
                grid_bounds=(
                    imported.fit_template_bounds
                    if imported is not None
                    else None
                ),
                gizmo_enabled=imported is not None or template_model,
                framing_key=framing_key,
            )
            self._refresh_placement_enabled()
            return
        if token == self._preview_mesh_token and self.preview.is_ready:
            return
        self._preview_mesh_token = token
        self.capture_inline_button.setEnabled(False)
        self.preview.show(build, token=token, framing_key=framing_key)

    def _pick_replacement_draft(self) -> None:
        from cdmw.services.new_item_replacement import replacement_drafts

        controller = self._controller
        root = controller.saved_work_root
        self._replacement_lookup.request(controller.current_variant_identity(),
                                         lambda stop: replacement_drafts(root, stop_event=stop))

    def _choose_replacement_draft(self, identity, choices) -> None:
        from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QLabel, QVBoxLayout

        controller = self._controller
        if controller.busy or controller.current_variant_identity() != identity:
            return
        if not choices:
            self._import_failed("No finished single-piece gear replacements found. "
                                "Use Import Replacement in Mesh Editor, then Finish and save the draft.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Use saved replacement (experimental)")
        layout = QVBoxLayout(dialog)
        label = QLabel("Replace the selected component with a copy of this draft")
        layout.addWidget(label)
        drafts = QComboBox()
        drafts.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        drafts.setMinimumContentsLength(50)
        drafts.addItems([f"{item.name} — {item.path} ({item.row_id})" for item in choices])
        drafts.setToolTip(drafts.currentText())
        drafts.currentTextChanged.connect(drafts.setToolTip)
        label.setBuddy(drafts)
        layout.addWidget(drafts)
        shape = QCheckBox("Apply shape edits to all LODs (experimental)")
        shape.setToolTip("Use this if you chose it in Mesh Editor. Requires an unchanged mesh topology.")
        layout.addWidget(shape)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        accepted = dialog.exec()
        selected, shape_lods = drafts.currentIndex(), shape.isChecked()
        dialog.deleteLater()
        if accepted and selected >= 0 and controller.current_variant_identity() == identity:
            try:
                controller.start_replacement_draft(choices[selected], shape_lods=shape_lods)
            except ValueError as exc:
                self._import_failed(str(exc))

    def _pick_model_file(self) -> None:
        settings = app_settings()
        start_dir = str(settings.value(IMPORT_DIR_SETTING, "") or "")
        if not start_dir or not Path(start_dir).is_dir():
            start_dir = str(Path.home())
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "Import a model file",
            start_dir,
            IMPORT_FILE_FILTER,
        )
        if not path:
            return
        settings.setValue(IMPORT_DIR_SETTING, str(Path(path).parent))
        self.import_model.setChecked(True)
        self._start_import(Path(path), self.import_skin_policy.currentData())

    def _start_import(self, path: Path, policy: object) -> None:
        self._last_import_path = Path(path)
        self._showing_unskinned_warning = False
        self.import_problem.setVisible(False)
        self._controller.start_model_import(Path(path), skin_policy=policy)

    def _retry_import_with_transfer(self) -> None:
        path = getattr(self, "_last_import_path", None)
        if path is None:
            return
        index = self.import_skin_policy.findData("transfer")
        if index >= 0:
            self.import_skin_policy.setCurrentIndex(index)
        self._start_import(path, "transfer")

    def _refresh_apply_status(self) -> None:
        imported = self._controller.draft.model_source is ModelSource.IMPORTED
        self.apply_button.setVisible(imported and self._controller.model_import is not None)
        self.apply_status.setToolTip("")
        if imported and getattr(self._controller.model_result, "replacement_source", None):
            self.apply_status.set_note("Saved replacement applied. Placement and skin weights are fixed.", OK)
            return
        if not imported or self._controller.model_import is None:
            self.apply_status.set_note("Included in Build plan." if self._controller.draft.template_key else "", None)
            self.apply_status.setToolTip("Template edits are included when you build the plan.")
            return
        if getattr(self, "_apply_error", ""):
            self.apply_status.set_note(self._apply_error, WARN)
        elif self._controller.busy and self._controller._lane == "model_apply":
            self.apply_status.set_note("Building the item's mesh at this placement...", EDIT)
        elif self._controller.model_result is not None:
            self.apply_status.set_note("Applied: the plan will write this mesh.", OK)
        else:
            self.apply_status.set_note("Placement not applied yet. Apply placement builds the mesh the item exports.", WARN)

    def _fit_to_template(self) -> None:
        self._controller.fit_model_placement()

    def _quick_turn(self, axis: int, degrees: float) -> None:
        if not self.placement_group.isEnabled():
            return
        placement = self._controller.model_placement
        rotation = list(placement.rotation)
        rotation[axis] = (rotation[axis] + degrees + 180.0) % 360.0 - 180.0
        self._controller.set_model_placement(placement.with_values(rotation=rotation))
        self._refresh_apply_status()

    def _reset_rotation(self) -> None:
        if not self.placement_group.isEnabled():
            return
        self._controller.set_model_placement(
            self._controller.model_placement.with_values(rotation=(0.0, 0.0, 0.0))
        )
        self._refresh_apply_status()

    def _placement_changed(self, placement: object) -> None:
        if isinstance(placement, ModelPlacement):
            self._apply_error = ""
            self._sync_placement_numbers(placement)
            if not self._preview_stale and (self._controller.model_import is not None
                                            or getattr(self.preview, "showing_placement", False)):
                self.preview.set_placement(placement)
            if self._controller.model_import is None and self._controller.draft.template_key is not None:
                self.refresh_preview()
            self._refresh_apply_status()

    def _sync_placement_numbers(self, placement: ModelPlacement) -> None:
        self._syncing_numbers = True
        try:
            groups = (
                (self.offset_spins, placement.offset),
                (self.rotation_spins, placement.rotation),
                (self.scale_spins, placement.scale),
            )
            for spins, values in groups:
                for spin, value in zip(spins, values):
                    if abs(spin.value() - float(value)) > 0.5 * 10 ** (-spin.decimals()):
                        spin.setValue(float(value))
        finally:
            self._syncing_numbers = False

    def _numbers_changed(self, _value: float) -> None:
        if self._syncing_numbers or self._controller.draft.template_key is None:
            return
        changed = self.sender()
        placement = self._controller.model_placement
        if self.uniform_scale.isChecked() and changed in self.scale_spins:
            axis = self.scale_spins.index(changed)
            previous = placement.scale
            factor = changed.value() / previous[axis]
            # Limit the common factor, so reaching a field's limit never stretches
            # just one axis. Publish once; the controller synchronizes all fields.
            minimum = max(spin.minimum() / value for spin, value in zip(self.scale_spins, previous))
            maximum = min(spin.maximum() / value for spin, value in zip(self.scale_spins, previous))
            factor = max(minimum, min(maximum, factor))
            self._controller.set_model_placement(
                placement.with_values(scale=tuple(value * factor for value in previous))
            )
            return
        # Only the edited number changes. The fields show rounded values, so reading the
        # others back would move the model by the rounding.
        for name, spins in (("offset", self.offset_spins), ("rotation", self.rotation_spins), ("scale", self.scale_spins)):
            if changed in spins:
                values = list(getattr(placement, name))
                values[spins.index(changed)] = changed.value()
                self._controller.set_model_placement(placement.with_values(**{name: tuple(values)}))
                return

    def _gizmo_moved(self, placement: object, finished: bool) -> None:
        if not isinstance(placement, ModelPlacement):
            return
        self._sync_placement_numbers(placement)
        if finished:
            self._controller.set_model_placement(placement)

    def _import_failed(self, message: object) -> None:
        self._showing_unskinned_warning = False
        text = str(message or "The model could not be read.")
        # Keep or Reduce refuses a rig that does not fit the template's skeleton.
        bones = text != getattr(self._controller, "replacement_error", "") and self.import_skin_policy.currentData() != "transfer" and any(
            word in text for word in ("bone", "rig", "skeleton", "palette"))
        if bones:
            self.import_problem_note.set_note(
                text + "\n\nThe model is weighted to bones the template's skeleton does not have, so Keep imported "
                "weights cannot use it. Import it again with Move weights to parent bones or Transfer from template, "
                "or weight it to the template's rig in Blender (Model > Rig > Export rig GLB…).", WARN)
        else:
            self.import_problem_note.set_note(text, WARN)
        self.retry_transfer_button.setVisible(bones and getattr(self, "_last_import_path", None) is not None)
        self.import_problem.setVisible(True)
        self.model_status.set_note(text, WARN)
        self.import_details.toggle.setChecked(True)
        if "Blender" in str(message):
            self.blender_details.toggle.setChecked(True)
        self.busy_bar.setVisible(False)

    def _has_model(self) -> bool:
        """Whether there is a mesh to place: the import's, or one the template owns."""

        controller = self._controller
        return controller.model_import is not None or controller.template_primary_entry() is not None

    def _refresh_model_actions(self) -> None:
        """Nothing can be imported over, or rigged for, a template that owns no mesh."""

        owned = self._controller.draft.template_key is None or self._controller.template_primary_entry() is not None
        self.import_button.setEnabled(owned and not self._controller.busy)
        self.replacement_button.setEnabled(owned and self._controller.draft.template_key is not None
                                           and not self._controller.busy)
        self.add_bones_button.setEnabled(owned)
        self.export_rig_button.setEnabled(owned)

    def _apply_failed(self, message: str) -> None:
        self._apply_error = message
        self._refresh_apply_status()

    def _busy_changed(self, busy: bool) -> None:
        lane = getattr(self._controller, "_lane", "")
        for widget in (
            self.import_button,
            self.replacement_button,
            self.installed_model_button,
            self.clear_reference_button,
            self.apply_button,
            self.fit_button,
            self.import_skin_policy,
            self.open_part_editor_button,
            self.use_part_editor_button,
            self.translucency_editor.paint_mask,
            self.shader_controls_editor.paint_mask,
        ):
            widget.setEnabled(not busy)
        self._refresh_model_actions()
        source = self._controller.model_import
        self.clear_reference_button.setEnabled(not busy and self._controller.installed_reference is not None)
        self.skinning_button.setEnabled(bool(not busy and source is not None and source.skinning_target
            and source.mesh_generation == source.skinning_generation))
        model_busy = bool(busy) and lane in {"model_import", "replacement_draft", "model_apply", "model_part_edit", "model_skinning", "model_hide", "transparency_mask"}
        self._set_placement_visible(self._has_model() or model_busy)
        self.operation_banner.setVisible(model_busy or self._preview_busy)
        self.operation_spinner.set_running(model_busy or self._preview_busy)
        self.cancel_operation_button.setVisible(model_busy)
        self.cancel_operation_button.setEnabled(model_busy)
        if model_busy:
            self.busy_bar.setRange(0, 0)
            self.busy_bar.setVisible(True)
        elif not self._preview_busy:
            self.busy_bar.setVisible(False)
        if busy and lane == "replacement_draft":
            self.operation_label.setText("Rebuilding the saved replacement…")
        elif busy and lane == "model_import":
            self.model_status.set_note("Reading the model file...", EDIT)
            self.operation_label.setText("Reading the model file…")
        elif busy and lane == "model_apply":
            self._apply_error = ""
            self.apply_status.set_note("Building the item's mesh at this placement...", EDIT)
            self.operation_label.setText("Building the item's mesh…")
        elif busy and lane == "model_part_edit":
            self.part_editor_status.setVisible(True)
            self.part_editor_message = "Preparing the Mesh Editor changes..."
            self.part_editor_status.set_note("Preparing the Mesh Editor changes...", EDIT)
            self.operation_label.setText("Preparing Mesh Editor changes…")
        elif busy and lane == "model_skinning":
            self.operation_label.setText("Checking imported skin weights…")
        elif busy and lane == "model_hide":
            self.operation_label.setText("Hiding the selected variant…")
        elif busy and lane == "transparency_mask":
            self.operation_label.setText("Preparing the transparency painter…")
        self.operation_label.setToolTip(self.operation_label.text())
        self._refresh_placement_enabled()
        if not busy:
            self._refresh_apply_status()

    def _operation_progress(self, lane: str, current: int, total: int, detail: str) -> None:
        if str(lane) not in {"model_import", "replacement_draft", "model_apply", "model_part_edit", "model_skinning", "model_hide", "transparency_mask"}:
            return
        self.operation_label.setText(str(detail or "Working…"))
        self.operation_label.setToolTip(self.operation_label.text())
        if int(total) > 0:
            self.busy_bar.setRange(0, int(total))
            self.busy_bar.setValue(max(0, min(int(total), int(current))))
        else:
            self.busy_bar.setRange(0, 0)

    def _cancel_operation(self) -> None:
        lane = str(getattr(self._controller, "_lane", "") or "")
        if self._controller.cancel_operation(lane):
            self.operation_label.setText("Cancelling…")
            self.operation_label.setToolTip(self.operation_label.text())
            self.cancel_operation_button.setEnabled(False)

    def _preview_status(self, text: str) -> None:
        message = str(text or "")
        self._preview_busy = message in {
            "Building the preview...",
            "Loading the viewport...",
            "Loading model textures…",
            "Fast textures are visible; loading full textures…",
        }
        self.preview_status.setText("" if self._preview_busy or self._preview_stale else message)
        if hasattr(self, "_fitting_preview_options"):
            self._fit_preview_options()
        if not self._controller.busy:
            self.operation_banner.setVisible(self._preview_busy)
            self.operation_spinner.set_running(self._preview_busy)
            self.cancel_operation_button.setVisible(False)
            self.busy_bar.setRange(0, 0)
            self.busy_bar.setVisible(self._preview_busy)
            if self._preview_busy:
                self.operation_label.setText(message.replace("...", "…"))
                self.operation_label.setToolTip(self.operation_label.text())
        self._refresh_placement_enabled()

    def _refresh_placement_enabled(self) -> None:
        ready = (bool(getattr(self.preview, "showing_placement", False)) and not self._controller.busy
                 and not (self._controller.draft.model_source is ModelSource.IMPORTED
                          and getattr(self._controller.model_result, "replacement_source", None))
                 and not getattr(self, "_preview_stale", False))
        self.placement_group.setEnabled(ready)
        self.placement_actions.setEnabled(ready)
        widgets = (
            *self.offset_spins,
            *self.rotation_spins,
            *self.scale_spins,
            *self.gizmo_buttons.values(),
            self.view_mode,
            self.grid_visible,
            self.frame_view_button,
        )
        for widget in widgets:
            widget.setEnabled(ready)
        building = self._controller.model_import is not None and not ready
        if building and not self._controller.busy and self._controller.model_result is None and not getattr(self, "_apply_error", ""):
            self.apply_status.set_note("Building the preview with your model...", EDIT)

    def _replay_dye_test(self) -> None:
        if getattr(self, "_capture_suspended_dyes", False):
            return
        test_dyes = getattr(getattr(self, "dyes", None), "test_dyes", None)
        if test_dyes is not None and test_dyes.isVisible():
            state = test_dyes.state
            if state.enabled or state.highlight:
                test_dyes._send(state)

    def _restore_capture_dyes(self) -> None:
        if not getattr(self, "_capture_suspended_dyes", False):
            return
        self._capture_suspended_dyes = False
        test_dyes = getattr(getattr(self, "dyes", None), "test_dyes", None)
        if test_dyes is not None and test_dyes.isVisible():
            test_dyes._send(test_dyes.state)

    def _capture_inline(self) -> None:
        test_dyes = getattr(getattr(self, "dyes", None), "test_dyes", None)
        if test_dyes is not None and (test_dyes.state.enabled or test_dyes.state.highlight):
            from cdmw.domain.new_item.appearance import DyeTestState

            self._capture_suspended_dyes = True
            test_dyes._send(DyeTestState())
        if not self.preview.capture():
            self._restore_capture_dyes()
            self.preview_status.setText(
                "The viewport is not showing the item yet; wait for it, then capture."
            )

    @staticmethod
    def icon_region_dialog_factory(parent, image):
        from cdmw.ui.archive_browser.static_replacement_icon_selection import AlignmentIconSelectionDialog

        return AlignmentIconSelectionDialog(image, parent)

    def _inline_capture_done(self, path: object, image: object) -> None:
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QDialog

        from cdmw.ui.archive_browser.static_replacement_custom_icon import custom_item_icon_selected_preview_image

        self._restore_capture_dyes()
        captured = image if isinstance(image, QImage) and not image.isNull() else QImage(str(path))
        if captured.isNull():
            self.preview_status.setText("The capture came back empty.")
            return
        dialog = self.icon_region_dialog_factory(self, captured)
        if dialog.exec() != QDialog.Accepted:
            self.preview_status.setText("Capture dropped; the icon is unchanged.")
            return
        try:
            icon = custom_item_icon_selected_preview_image(
                captured,
                dialog.selected_source_rect(),
                size=512,
            )
            target = Path(str(path)).with_name(f"icon_{Path(str(path)).stem}_selected.png")
            if not icon.save(str(target)):
                raise ValueError(f"the icon could not be written to {target}")
        except Exception as exc:  # noqa: BLE001
            self.preview_status.setText(f"The icon could not be made from that selection: {exc}")
            return
        self.generate_icon.setChecked(True)
        self._setting_captured_icon = True
        try:
            self.icon_source.setText(str(target))
        finally:
            self._setting_captured_icon = False
        self.preview_status.setText(f"Icon taken from the view: {icon.width()} x {icon.height()}.")
        try:
            pixmap = QPixmap.fromImage(icon).scaled(
                self.icon_thumbnail.size(),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            self.icon_thumbnail.setPixmap(pixmap)
            self.icon_thumbnail.setVisible(True)
        except Exception:  # noqa: BLE001
            pass

    def shutdown_preview(self) -> None:
        self._show_preview_timer.stop()
        self._appearance_preview_timer.stop()
        self.operation_spinner.set_running(False)
        thumbs = getattr(self, "texture_thumbnails", None)
        if thumbs is not None:
            thumbs.cancel()
        self._restore_capture_dyes()
        try:
            self.preview.shutdown()
        except Exception:  # noqa: BLE001
            pass

    def request_shutdown_preview(self) -> None:
        self._show_preview_timer.stop()
        self._appearance_preview_timer.stop()
        self.operation_spinner.set_running(False)
        thumbs = getattr(self, "texture_thumbnails", None)
        if thumbs is not None:
            thumbs.cancel()
        self._restore_capture_dyes()
        try:
            self.preview.request_shutdown()
        except Exception:  # noqa: BLE001
            pass

    def iter_shutdown_workers(self):
        try:
            return self.preview.iter_shutdown_workers()
        except Exception:  # noqa: BLE001
            return ()

    def _store_icon_source(self, text: str) -> None:
        self._controller.draft.icon_source_path = str(text)
        if not getattr(self, "_setting_captured_icon", False):
            self._clear_icon_thumbnail()
        self._controller.invalidate_plan()

    def _pick_icon_file(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "Choose an icon source image",
            self.icon_source.text() or "",
            "Images (*.png *.jpg *.jpeg *.bmp *.tga *.dds *.webp);;All files (*)",
        )
        if path:
            self.icon_source.setText(path)

    def _pick_icon_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "Choose a folder of icon source images",
            self.icon_source.text() or "",
        )
        if path:
            self.icon_source.setText(path)


__all__ = [
    "IMPORT_DIR_SETTING",
    "IMPORT_FILE_FILTER",
    "ModelPanelPreviewMixin",
]
