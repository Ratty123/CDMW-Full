"""A leaked view mode (such as Vertices or Faces) left by an editor session is repaired once.

Before version 2, Mesh Editor published its in-session Viewport Display changes
(Vertices, Wire, Faces, X-Ray, etc.) into the shared preview/view_mode setting,
causing every viewport to stick on that mode across restarts.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from cdmw.domain.preview_view_modes import (
    LEGACY_VIEW_MODE_KEY,
    VIEW_MODE_KEY,
    VIEW_MODE_REPAIR_VERSION,
    VIEW_MODE_REPAIR_VERSION_KEY,
    read_view_mode,
    repair_leaked_view_mode,
)
from cdmw.services.mesh_rust_contract import RUST_MESH_EDITOR_PROTOCOL
from cdmw.ui.preview.preview_settings_hub import PreviewSettingsHub


def _settings(tmp_path: Path) -> QSettings:
    return QSettings(str(tmp_path / "CrimsonDesertModWorkbench.cfg"), QSettings.Format.IniFormat)


@pytest.mark.parametrize("stored", ["vertices", "wire", "faces", "faces_wire", "base_color", "xray"])
def test_a_stored_leaked_mode_moves_to_textured_once(tmp_path: Path, stored: str) -> None:
    settings = _settings(tmp_path)
    settings.setValue(VIEW_MODE_KEY, stored)
    assert VIEW_MODE_REPAIR_VERSION == 2
    assert repair_leaked_view_mode(settings) is True
    assert read_view_mode(settings) == "textured"
    assert int(settings.value(VIEW_MODE_REPAIR_VERSION_KEY)) == VIEW_MODE_REPAIR_VERSION
    # A mode picked explicitly afterwards (via Settings / Preview Settings) is kept.
    settings.setValue(VIEW_MODE_KEY, stored)
    assert repair_leaked_view_mode(settings) is False
    assert read_view_mode(settings) == stored


def test_the_repair_survives_a_restart(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.setValue(VIEW_MODE_KEY, "vertices")
    assert repair_leaked_view_mode(settings) is True
    assert read_view_mode(settings) == "textured"
    settings.setValue(VIEW_MODE_KEY, "wire")
    settings.sync()
    reloaded = _settings(tmp_path)
    assert repair_leaked_view_mode(reloaded) is False
    assert read_view_mode(reloaded) == "wire"


def test_textured_mode_is_kept(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.setValue(VIEW_MODE_KEY, "textured")
    assert repair_leaked_view_mode(settings) is False
    assert read_view_mode(settings) == "textured"
    assert int(settings.value(VIEW_MODE_REPAIR_VERSION_KEY)) == VIEW_MODE_REPAIR_VERSION


def test_a_profile_without_a_stored_mode_is_only_marked(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.setValue(LEGACY_VIEW_MODE_KEY, "lit")
    assert repair_leaked_view_mode(settings) is False
    assert read_view_mode(settings) == "textured"
    # The old key is still what is read: nothing was rewritten.
    assert settings.value(VIEW_MODE_KEY, None) in (None, "")
    assert settings.value(LEGACY_VIEW_MODE_KEY) == "lit"
    assert int(settings.value(VIEW_MODE_REPAIR_VERSION_KEY)) == VIEW_MODE_REPAIR_VERSION


@pytest.mark.parametrize("leaked", ["vertices", "faces"])
def test_no_viewport_starts_from_the_leaked_mode(tmp_path: Path, leaked: str) -> None:
    """The shared settings every viewport reads are repaired before their first read."""

    settings = _settings(tmp_path)
    settings.setValue(VIEW_MODE_KEY, leaked)
    hub = PreviewSettingsHub(settings)
    assert hub.values()["view_mode"] == "textured"
    assert read_view_mode(settings) == "textured"
    # A later deliberate choice in Settings / Preview Settings is stored and followed.
    assert hub.update(view_mode="faces") is True
    assert PreviewSettingsHub(settings).values()["view_mode"] == "faces"


def test_mesh_editor_viewport_changes_stay_local_and_do_not_overwrite_global_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    _app = QApplication.instance() or QApplication([])
    settings = _settings(tmp_path)
    settings.clear()
    hub = PreviewSettingsHub(settings)
    monkeypatch.setattr("cdmw.ui.preview.preview_settings_hub.preview_settings_hub", lambda: hub)

    tab = MeshEditorTab(settings=settings)
    try:
        sent: list[dict[str, object]] = []
        tab.standalone_rust_ready = True
        tab.standalone_rust_process = object()  # type: ignore[assignment]
        tab.standalone_rust_process_generation = 1
        tab.standalone_rust_authoring_session = SimpleNamespace(
            session_id="sess-1",
            closed=False,
            shadow_session_id="shadow-1",
            shadow_service=SimpleNamespace(session_revision=lambda _sid: 0),
        )
        tab._send_rust_message = lambda payload: sent.append(dict(payload)) or True  # type: ignore[method-assign]

        # Mesh Editor reporting its own Viewport change must stay local to that session.
        tab._handle_rust_protocol_event(
            {
                "event": "preview_settings_changed",
                "protocol": RUST_MESH_EDITOR_PROTOCOL,
                "session_id": "sess-1",
                "process_generation": 1,
                "settings": {
                    "view_mode": "vertices",
                    "lighting_preset": "dark",
                    "ground": False,
                },
            }
        )
        assert hub.values()["view_mode"] == "textured"
        assert hub.values()["lighting_preset"] == "studio_fixed"
        assert hub.values()["ground"] is True
        assert settings.value(VIEW_MODE_KEY, None) in (None, "")

        # Routine theme updates omit preview_settings so the open editor keeps its session display mode.
        assert tab._send_rust_theme_update() is True
        assert sent[-1]["event"] == "theme_update"
        assert "preview_settings" not in sent[-1]["payload"]

        # Explicit global updates from Settings / Preview Settings push preview_settings to the editor.
        sent.clear()
        hub.update(view_mode="wire")
        tab._shared_preview_settings_changed(hub.values())
        assert sent[-1]["event"] == "theme_update"
        assert sent[-1]["payload"]["preview_settings"]["view_mode"] == "wire"
    finally:
        tab.deleteLater()
        _app.processEvents()
