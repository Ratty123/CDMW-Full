"""Lazy optional-helper discovery for the Settings Setup page."""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import Qt, QThread, QTimer

from cdmw.workers.utility_workers import UtilityWorker


def asset_authoring_helper_status_text(report: Mapping[str, object]) -> str:
    helpers = report.get("helpers", {})
    if not isinstance(helpers, Mapping) or not helpers:
        return "No asset authoring helpers reported."
    lines: list[str] = []
    for helper in helpers.values():
        if not isinstance(helper, Mapping):
            continue
        label = str(helper.get("label") or helper.get("key") or "Helper")
        status = str(helper.get("status") or "unknown")
        version_status = str(helper.get("version_status") or "")
        version = str(helper.get("version") or "").strip()
        if version:
            version_text = version
        elif version_status == "not_checked":
            version_text = "version not checked"
        elif version_status:
            version_text = f"version {version_status}"
        else:
            version_text = "version unavailable"
        path = str(helper.get("path") or "").strip()
        path_text = f" | {path}" if path else ""
        lines.append(f"{label}: {status} | {version_text}{path_text}")
    return "\n".join(lines) if lines else "No asset authoring helpers reported."


class SettingsHelperDiscoveryMixin:
    def _resolve_asset_authoring_service(self):
        service = self.asset_authoring_service
        if service is None:
            factory = self._asset_authoring_service_factory
            if factory is None:
                from cdmw.services.asset_authoring_service import AssetAuthoringService

                service = AssetAuthoringService(settings=self.settings)
            else:
                service = factory()
            self.asset_authoring_service = service
        return service

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._schedule_asset_authoring_helper_discovery()

    def _handle_settings_section_changed(self, _row: int) -> None:
        if self.isVisible():
            self._schedule_asset_authoring_helper_discovery()

    def _current_settings_section_key(self) -> str:
        item = self.section_nav_list.currentItem()
        return str(item.data(Qt.UserRole) or "") if item is not None else ""

    def _schedule_asset_authoring_helper_discovery(self) -> None:
        if (
            self._asset_authoring_helpers_loaded
            or self._asset_authoring_helper_discovery_scheduled
            or self._current_settings_section_key() != "setup"
        ):
            return
        self._asset_authoring_helper_discovery_scheduled = True
        QTimer.singleShot(0, self._ensure_asset_authoring_helper_status_loaded)

    def _ensure_asset_authoring_helper_status_loaded(self) -> None:
        self._asset_authoring_helper_discovery_scheduled = False
        if (
            self._asset_authoring_helpers_loaded
            or not self.isVisible()
            or self._current_settings_section_key() != "setup"
        ):
            return
        self._refresh_asset_authoring_helper_status(include_versions=False)

    def iter_shutdown_workers(self) -> tuple[tuple[str, QThread | None, object | None], ...]:
        workers = [("asset_authoring_helper_versions", self._asset_authoring_helper_thread, self._asset_authoring_helper_worker)]
        bridge_thread = getattr(self, "_blender_bridge_install_thread", None)
        bridge_worker = getattr(self, "_blender_bridge_install_worker", None)
        if bridge_thread is not None or bridge_worker is not None:
            workers.append(("blender_bridge_install", bridge_thread, bridge_worker))
        return tuple(workers)

    def request_shutdown(self) -> None:
        worker = self._asset_authoring_helper_worker
        if worker is not None and hasattr(worker, "stop"):
            worker.stop()
        thread = self._asset_authoring_helper_thread
        if thread is not None and thread.isRunning():
            thread.quit()
        bridge_worker = getattr(self, "_blender_bridge_install_worker", None)
        if bridge_worker is not None and hasattr(bridge_worker, "stop"):
            bridge_worker.stop()
        bridge_thread = getattr(self, "_blender_bridge_install_thread", None)
        if bridge_thread is not None and bridge_thread.isRunning():
            bridge_thread.quit()

    def refresh_blender_bridge_setup(self) -> None:
        from cdmw.services.blender_bridge import launcher
        from cdmw.services.blender_bridge.link import default_workspace
        from cdmw.ui.new_item.blender_setting import blender_for_fbx

        path_label = getattr(self, "blender_executable_path_label", None)
        status_label = getattr(self, "blender_bridge_status_label", None)
        blender = blender_for_fbx()
        if path_label is not None:
            path_label.setText(
                f"Blender executable: {blender}" if blender else "Blender executable: Not set"
            )
        if status_label is not None:
            files = launcher.addon_files()
            bundled_ver = launcher.addon_version()
            installed_ver = launcher.installed_addon_version(default_workspace() / "blender_bridge_install")
            if not files:
                status_label.setText("Bundled Blender Bridge add-on files could not be found.")
            elif installed_ver and installed_ver != bundled_ver:
                status_label.setText(
                    f"Update available (installed v{installed_ver} -> bundled v{bundled_ver}). Click Install / Update Bridge in Blender."
                )
            else:
                ver_note = f"v{bundled_ver} installed" if installed_ver == bundled_ver else f"v{bundled_ver}"
                status_label.setText(
                    f"Bundled add-on ready ({ver_note}, {len(files)} files). Click Install / Update Bridge in Blender when ready."
                )

    def _choose_blender_executable(self) -> None:
        from cdmw.ui.new_item.blender_setting import prompt_for_blender_executable

        chosen = prompt_for_blender_executable(self)
        self.refresh_blender_bridge_setup()
        status_label = getattr(self, "blender_bridge_status_label", None)
        if chosen and status_label is not None:
            status_label.setText(f"Saved Blender path: {chosen}. You can now install or update the Bridge.")

    def _start_blender_bridge_install(self) -> None:
        from PySide6.QtWidgets import QApplication
        from cdmw.services.blender_bridge import launcher
        from cdmw.services.blender_bridge.link import bridge_roots, default_workspace
        from cdmw.ui.new_item.blender_setting import blender_for_fbx, prompt_for_blender_executable

        thread = getattr(self, "_blender_bridge_install_thread", None)
        if thread is not None and thread.isRunning():
            return
        blender = blender_for_fbx()
        if not blender and QApplication.platformName() != "offscreen":
            blender = prompt_for_blender_executable(self)
            self.refresh_blender_bridge_setup()
        if not blender:
            status_label = getattr(self, "blender_bridge_status_label", None)
            if status_label is not None:
                status_label.setText("Choose Blender's program first before installing the Bridge.")
            return
        install_button = getattr(self, "install_blender_bridge_button", None)
        status_label = getattr(self, "blender_bridge_status_label", None)
        if install_button is not None:
            install_button.setEnabled(False)
        if status_label is not None:
            status_label.setText("Building and installing CDMW Bridge into Blender…")
        workspace = default_workspace()
        bridge_root, _private = bridge_roots(workspace)
        bridge_root.mkdir(parents=True, exist_ok=True)
        thread = QThread(self)
        worker = UtilityWorker(
            lambda _log, stop_event: launcher.install_or_update(
                blender,
                workspace / "blender_bridge_install",
                bridge_root=bridge_root,
                stop_event=stop_event,
            ),
            task_accepts_cancel=True,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_blender_bridge_install_done, Qt.ConnectionType.QueuedConnection)
        worker.error.connect(self._handle_blender_bridge_install_error, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda: self._finish_blender_bridge_install(thread, worker))
        self._blender_bridge_install_thread = thread
        self._blender_bridge_install_worker = worker
        thread.start(QThread.LowPriority)

    def _handle_blender_bridge_install_done(self, result: object) -> None:
        status_label = getattr(self, "blender_bridge_status_label", None)
        if status_label is not None:
            archive = result.get("archive", "") if isinstance(result, Mapping) else ""
            status_label.setText(
                f"Installed CDMW Bridge in Blender ({archive}). Restart Blender if it is open."
                if archive else "Installed CDMW Bridge in Blender. Restart Blender if it is open."
            )

    def _handle_blender_bridge_install_error(self, message: str) -> None:
        status_label = getattr(self, "blender_bridge_status_label", None)
        if status_label is not None:
            status_label.setText(f"Blender Bridge installation failed: {message}")

    def _finish_blender_bridge_install(self, thread: QThread, worker: object) -> None:
        if getattr(self, "_blender_bridge_install_thread", None) is thread:
            self._blender_bridge_install_thread = None
        if getattr(self, "_blender_bridge_install_worker", None) is worker:
            self._blender_bridge_install_worker = None
        install_button = getattr(self, "install_blender_bridge_button", None)
        if install_button is not None:
            install_button.setEnabled(True)

    def _refresh_asset_authoring_helper_status(self, *, include_versions: bool) -> None:
        self._asset_authoring_helpers_loaded = True
        try:
            report = self._resolve_asset_authoring_service().discovery_report(include_versions=include_versions)
        except Exception as exc:
            self.asset_authoring_helper_status_label.setText(f"Asset authoring helper discovery failed: {exc}")
            return
        self._apply_asset_authoring_helper_report(report)

    def _start_asset_authoring_helper_version_refresh(self) -> None:
        self._asset_authoring_helpers_loaded = True
        thread = self._asset_authoring_helper_thread
        if thread is not None and thread.isRunning():
            return
        self.asset_authoring_helper_refresh_button.setEnabled(False)
        self.asset_authoring_helper_status_label.setText("Checking asset authoring helper versions...")
        # Resolve the service and read its settings here, on the GUI thread: the
        # worker must not create the service or read the app's QSettings object.
        service = self._resolve_asset_authoring_service()
        snapshot = getattr(service, "with_settings_snapshot", None)
        worker_service = snapshot() if callable(snapshot) else service
        thread = QThread(self)
        worker = UtilityWorker(lambda _log: worker_service.discovery_report(include_versions=True))
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_asset_authoring_helper_report, Qt.ConnectionType.QueuedConnection)
        worker.error.connect(self._handle_asset_authoring_helper_error, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda: self._finish_asset_authoring_helper_version_refresh(thread, worker))
        self._asset_authoring_helper_thread = thread
        self._asset_authoring_helper_worker = worker
        thread.start(QThread.LowPriority)

    def _handle_asset_authoring_helper_report(self, report: object) -> None:
        if isinstance(report, Mapping):
            self._apply_asset_authoring_helper_report(report)
            return
        self.asset_authoring_helper_status_label.setText("Asset authoring helper discovery returned an invalid report.")

    def _handle_asset_authoring_helper_error(self, message: str) -> None:
        self.asset_authoring_helper_status_label.setText(f"Asset authoring helper version check failed: {message}")

    def _finish_asset_authoring_helper_version_refresh(self, thread: QThread, worker: object) -> None:
        if self._asset_authoring_helper_thread is thread:
            self._asset_authoring_helper_thread = None
        if self._asset_authoring_helper_worker is worker:
            self._asset_authoring_helper_worker = None
        self.asset_authoring_helper_refresh_button.setEnabled(True)

    def _apply_asset_authoring_helper_report(self, report: Mapping[str, object]) -> None:
        self.asset_authoring_helper_status_label.setText(asset_authoring_helper_status_text(report))


__all__ = ["SettingsHelperDiscoveryMixin", "asset_authoring_helper_status_text"]
