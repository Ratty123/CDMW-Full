"""Focused tests for standalone/non-vanilla local loose mesh loading, export, Drafts & Mods, and drag-and-drop."""

from __future__ import annotations

import hashlib
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from cdmw.modding.mesh_parser import parse_mesh
from cdmw.models import ArchiveEntry
from cdmw.services.local_mesh_source import (
    LOCAL_MESH_NOTE_PREFIX,
    has_inferred_game_path,
    infer_local_mesh_virtual_path,
    is_local_mesh_entry,
    prepare_local_mesh_source,
)
from cdmw.services.mesh_interchange_export import export_editable_mesh
from cdmw.services.mesh_saved_work_service import (
    STATUS_LOCAL_ONLY,
    add_built_mod_folder,
    list_saved_work,
    local_built_mod_mesh_path,
    saved_work_status,
)
from cdmw.services.mesh_service import MeshService
from cdmw.ui.mesh_editor import local_mesh_open, replacement_flow
from cdmw.ui.mesh_editor.local_mesh_commands import COMMAND_ID, install_local_mesh_commands
from cdmw.ui.mesh_editor.local_mesh_drop import (
    can_accept_drop_urls,
    drop_urls_to_paths,
    handle_mesh_editor_dropped_paths,
)
from cdmw.ui.mesh_editor.saved_work_bridge import MeshEditorSavedWorkBridgeMixin
from cdmw.ui.mesh_editor.saved_work_page import saved_work_status_text
from cdmw.ui.mesh_editor.tab import MeshEditorTab
from cdmw.workers.mesh_editor_workers import _game_original_reader
from tests.test_mesh_editor_pab_resolution import _pab
from tests.test_mesh_pac_topology_serializer import _pac_fixture
from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette

_BONES = tuple(0xA3000000 + index for index in range(8))


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _synthetic_pac_bytes() -> bytes:
    return _with_resolvable_bone_palette(_pac_fixture(skinned=True), _BONES)


def test_infer_local_mesh_virtual_path_bare_vs_structured(tmp_path: Path) -> None:
    bare = tmp_path / "downloads" / "custom_armor.pac"
    bare.parent.mkdir(parents=True)
    bare.write_bytes(b"PAR ")

    vpath, root, inferred = infer_local_mesh_virtual_path(bare)
    assert vpath == "local/custom_armor.pac"
    assert root == bare.parent.resolve()
    assert inferred is False

    structured = tmp_path / "my_mod" / "files" / "character" / "model" / "1_phm" / "custom_armor.pac"
    structured.parent.mkdir(parents=True)
    structured.write_bytes(b"PAR ")

    vpath2, root2, inferred2 = infer_local_mesh_virtual_path(structured)
    assert vpath2 == "character/model/1_phm/custom_armor.pac"
    assert root2 == (tmp_path / "my_mod" / "files").resolve()
    assert inferred2 is True

    vpath3, root3, inferred3 = infer_local_mesh_virtual_path(structured, mod_root=tmp_path / "my_mod")
    assert vpath3 == "character/model/1_phm/custom_armor.pac"
    assert root3 == (tmp_path / "my_mod").resolve()
    assert inferred3 is True


def test_prepare_local_mesh_source_discovers_companions_and_enforces_guards(tmp_path: Path) -> None:
    mod_root = tmp_path / "custom_mod"
    pac = mod_root / "character" / "model" / "1_phm" / "hero_custom.pac"
    sidecar = mod_root / "character" / "modelproperty" / "1_phm" / "hero_custom.pac_xml"
    local_tex = mod_root / "character" / "texture" / "hero_albedo.dds"
    local_pab = mod_root / "character" / "model" / "1_phm" / "phm_01.pab"
    for parent in (pac.parent, sidecar.parent, local_tex.parent):
        parent.mkdir(parents=True, exist_ok=True)
    pac_bytes = _synthetic_pac_bytes()
    pac.write_bytes(pac_bytes)
    sidecar.write_text(
        '<Material><Texture path="character/texture/hero_albedo.dds" />'
        '<Texture path="character/texture/vanilla_shared.dds" /></Material>',
        encoding="utf-8",
    )
    local_tex.write_bytes(b"DDS " + b"\x00" * 32)
    local_pab.write_bytes(_pab(_BONES))

    prepared = prepare_local_mesh_source(pac)
    assert is_local_mesh_entry(prepared.entry)
    assert has_inferred_game_path(prepared.entry)
    assert prepared.entry.path == "character/model/1_phm/hero_custom.pac"
    assert prepared.entry.prepared_sha256 == hashlib.sha256(pac_bytes).hexdigest()
    local_paths = {item.path.casefold(): item for item in prepared.local_entries}
    assert "character/modelproperty/1_phm/hero_custom.pac_xml" in local_paths
    assert "character/texture/hero_albedo.dds" in local_paths
    assert any(p.endswith(".pab") for p in local_paths)
    assert "character/texture/vanilla_shared.dds" in prepared.missing_vanilla_paths

    bad_ext = tmp_path / "not_a_mesh.txt"
    bad_ext.write_text("hi", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported local mesh format"):
        prepare_local_mesh_source(bad_ext)

    with pytest.raises(FileNotFoundError):
        prepare_local_mesh_source(tmp_path / "missing.pac")

    if sys.platform != "win32":
        link = tmp_path / "link.pac"
        link.symlink_to(pac)
        with pytest.raises(ValueError, match="symlink"):
            prepare_local_mesh_source(link)


def test_bare_local_pac_loads_offline_exports_glb_and_guards_outputs(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    pac = tmp_path / "custom_bare.pac"
    pac.write_bytes(_synthetic_pac_bytes())
    prepared = prepare_local_mesh_source(pac)
    assert not has_inferred_game_path(prepared.entry)
    assert prepared.entry.path == "local/custom_bare.pac"

    # `_game_original_reader` must treat local entries as having no vanilla original.
    reader = _game_original_reader(threading.Event())
    with pytest.raises(FileNotFoundError):
        reader(prepared.entry)

    # Load offline into MeshService + export to GLB/OBJ cleanly.
    service = MeshService()
    mesh = service.load_mesh_bytes(pac.read_bytes(), prepared.entry.path, run_roundtrip=False)
    view = service.open_edit_session(mesh, session_id="local-bare-test", mode="edit", load_layer_project=False)
    export_dir = tmp_path / "glb_out"
    exported = export_editable_mesh(service, view.session_id, export_dir, name="custom_bare", formats=("glb",))
    assert Path(exported["mesh_path"]).is_file()
    assert Path(exported["metadata_path"]).is_file()
    service.close_edit_session(view.session_id, force_without_saving=True)

    # Tab UI guards: Build Mod refuses bare local/ path; Export PAC As refuses overwriting source.
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    tab = MeshEditorTab(settings=settings)
    try:
        tab.current_archive_selection = prepared.entry
        tab.standalone_controller = SimpleNamespace(active_session_id="s1", mesh_service=service)
        tab.standalone_export_validation_ok = True
        tab.standalone_export_validation_revision = 0
        tab._standalone_export_validation_ok = lambda: True

        warnings: list[str] = []
        monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))

        # 1. Build Mod gated on bare synthetic local/ path
        tab._start_mesh_mod_build_requested()
        assert any("no game-relative path" in msg for msg in warnings)

        # 2. Export PAC As refuses overwriting original loose file
        warnings.clear()
        fake_session = SimpleNamespace(
            working_mesh=SimpleNamespace(path="local/custom_bare.pac", format="pac"),
            committed_texture_resources=(),
            material_generation=0,
            archive_refit_context=None,
            hair_state=None,
        )
        tab.standalone_controller = SimpleNamespace(
            active_session_id="s1",
            mesh_service=SimpleNamespace(_session=lambda _sid: fake_session),
        )
        tab._standalone_replacement_companions_required = lambda: False
        from cdmw.ui.mesh_editor import tab as tab_mod

        monkeypatch.setattr(
            tab_mod.QFileDialog,
            "getSaveFileName",
            lambda *_a, **_kw: (str(pac), "PAC files (*.pac)"),
        )
        tab._start_standalone_export_pac_requested()
        assert any("not overwritten" in msg for msg in warnings)
    finally:
        tab.close()


def test_archive_enrichment_keeps_local_entry_authoritative_and_cancels_stale(
    qapp, tmp_path: Path
) -> None:
    mod_root = tmp_path / "mod"
    pac = mod_root / "character" / "model" / "1_phm" / "custom.pac"
    sidecar = mod_root / "character" / "modelproperty" / "1_phm" / "custom.pac_xml"
    local_dds = mod_root / "character" / "texture" / "shared.dds"
    for parent in (pac.parent, sidecar.parent, local_dds.parent):
        parent.mkdir(parents=True, exist_ok=True)
    pac.write_bytes(_synthetic_pac_bytes())
    sidecar.write_text(
        '<Material><Texture path="character/texture/shared.dds" />'
        '<Texture path="character/texture/vanilla_only.dds" /></Material>',
        encoding="utf-8",
    )
    local_dds.write_bytes(b"DDS LOCAL_OVERRIDE")
    prepared = prepare_local_mesh_source(pac)

    launched: list[tuple[object, tuple[object, ...], bool]] = []

    class _FakeTab:
        def open_archive_session(self, entry, *, archive_dependencies=None):
            launched.append((entry, archive_dependencies.entries, archive_dependencies.remote))

        def has_active_standalone_session(self) -> bool:
            return False

        def _current_target_entry(self):
            return None

    fake_tab = _FakeTab()

    class _FakeShell:
        _shutting_down = False
        _local_mesh_open_generation = 0
        mesh_editor_tab = fake_tab
        archive = None

        def _mesh_editor_open_blocked(self):
            return False

        def _mesh_documents(self):
            return None

        def _prepare_mesh_editor_archive_launch(self, _entry):
            return True

        def _activate_tool_widget(self, _widget):
            pass

        def set_status_message(self, *_a, **_kw):
            pass

    shell = _FakeShell()
    # Offline launch with no archives loaded
    local_mesh_open._resolve_optional_archive_dependencies(
        shell,
        0,
        prepared,
        open_in_new_tab=False,
        on_error=None,
    )
    assert len(launched) == 1
    assert launched[0][2] is False
    # Stale generation is ignored cleanly
    setattr(shell, local_mesh_open._GENERATION_ATTR, 5)
    local_mesh_open._resolve_optional_archive_dependencies(
        shell,
        0,
        prepared,
        open_in_new_tab=False,
        on_error=None,
    )
    assert len(launched) == 1

    # Shutdown cancellation invalidates pending opens
    local_mesh_open.cancel_pending_local_mesh_open(shell)
    assert getattr(shell, local_mesh_open._GENERATION_ATTR) == 6


def test_drop_routing_handles_all_supported_types_and_rust_coalescing(
    qapp, tmp_path: Path, monkeypatch
) -> None:
    pac = tmp_path / "dropped.pac"
    pac.write_bytes(_synthetic_pac_bytes())
    glb = tmp_path / "custom.glb"
    glb.write_bytes(b"glTF")
    roundtrip_glb = tmp_path / "edited.glb"
    roundtrip_glb.write_bytes(b"glTF")
    roundtrip_meta = tmp_path / "edited.glb.meta.json"
    roundtrip_meta.write_text("{}", encoding="utf-8")
    paa = tmp_path / "clip.paa"
    paa.write_bytes(b"PAA ")
    png = tmp_path / "paint.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    bad = tmp_path / "notes.txt"
    bad.write_text("hello", encoding="utf-8")

    # URL helpers reject missing/symlink and accept real files
    assert can_accept_drop_urls([QUrl.fromLocalFile(str(pac))])
    assert drop_urls_to_paths([QUrl.fromLocalFile(str(pac)), QUrl.fromLocalFile(str(tmp_path / "missing.pac"))]) == (pac,)

    opened_local: list[tuple[Path, Path | None, bool]] = []
    monkeypatch.setattr(
        "cdmw.ui.mesh_editor.local_mesh_drop.open_local_mesh_file",
        lambda _shell, path, *, mod_root=None, open_in_new_tab=False, **_kw: opened_local.append(
            (Path(path), mod_root, open_in_new_tab)
        ),
    )

    statuses: list[tuple[str, bool]] = []
    rust_sent: list[dict] = []
    opened_textures: list[Path] = []

    class _FakeDoc:
        standalone_rust_ready = True
        standalone_rust_authoring_session = object()
        standalone_source_skeleton = object()

        def _rust_host_message(self, event_name, *, request_id=0, extra=None):
            return {"event": event_name, "request_id": request_id, **(extra or {})}

        def _send_rust_message(self, message):
            rust_sent.append(message)
            return True

    fake_doc = _FakeDoc()
    fake_shell = SimpleNamespace(
        _mesh_documents=lambda: None,
        set_status_message=lambda msg, error=False, **_kw: statuses.append((msg, error)),
        texture_editor_tab=SimpleNamespace(open_source_path=lambda p: opened_textures.append(Path(p))),
        _activate_tool_widget=lambda _w: None,
    )

    # 1. Native mesh drop
    assert handle_mesh_editor_dropped_paths(fake_shell, fake_doc, [pac]) is True
    assert opened_local == [(pac, None, False)]

    # 2. Interchange mesh with companion -> import_editable_package
    assert handle_mesh_editor_dropped_paths(fake_shell, fake_doc, [roundtrip_glb]) is True
    assert rust_sent[-1]["command"] == "import_editable_package"
    assert rust_sent[-1]["arguments"]["path"] == str(roundtrip_glb)

    # 3. Interchange mesh without companion -> replacement_choose + source_path_override
    replacement_flow.source_path_override = None
    assert handle_mesh_editor_dropped_paths(fake_shell, fake_doc, [glb]) is True
    assert replacement_flow.source_path_override == str(glb)
    assert rust_sent[-1]["command"] == "replacement_choose"
    replacement_flow.source_path_override = None

    # 4. .paa clip -> rig_clip_load
    assert handle_mesh_editor_dropped_paths(fake_shell, fake_doc, [paa]) is True
    assert rust_sent[-1]["command"] == "rig_clip_load"
    assert rust_sent[-1]["arguments"]["path"] == str(paa)

    # 5. Texture drop -> Textures > Edit
    assert handle_mesh_editor_dropped_paths(fake_shell, fake_doc, [png]) is True
    assert opened_textures == [png]

    # 6. Unsupported file -> clear status error
    assert handle_mesh_editor_dropped_paths(fake_shell, fake_doc, [bad]) is False
    assert statuses[-1][1] is True and "Unsupported dropped file" in statuses[-1][0]

    # 7. Interchange drop without active session -> helpful error
    empty_doc = SimpleNamespace(standalone_rust_ready=False, standalone_rust_authoring_session=None)
    assert handle_mesh_editor_dropped_paths(fake_shell, empty_doc, [glb]) is False
    assert statuses[-1][1] is True and "Open a target" in statuses[-1][0]

    # 8. Rust `dropped_file` event coalescing in MeshEditorTab
    settings = QSettings(str(tmp_path / "drop_settings.ini"), QSettings.Format.IniFormat)
    tab = MeshEditorTab(settings=settings)
    try:
        from cdmw.services.mesh_rust_contract import RUST_MESH_EDITOR_PROTOCOL

        batches: list[tuple] = []
        tab.dropped_paths_requested.connect(batches.append)
        tab.standalone_rust_authoring_session = SimpleNamespace(session_id="s-drop")
        tab.standalone_rust_process_generation = 2
        tab._handle_rust_protocol_event({
            "event": "dropped_file",
            "protocol": RUST_MESH_EDITOR_PROTOCOL,
            "session_id": "s-drop",
            "process_generation": 2,
            "path": str(pac),
        })
        tab._handle_rust_protocol_event({
            "event": "dropped_file",
            "protocol": RUST_MESH_EDITOR_PROTOCOL,
            "session_id": "s-drop",
            "process_generation": 2,
            "path": str(glb),
        })
        qapp.processEvents()
        tab._flush_rust_dropped_files()
        assert batches == [(str(pac), str(glb))]

        # Qt drop event on MeshEditorTab emits dropped_paths_requested
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(pac))])
        enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        tab.dragEnterEvent(enter)
        assert enter.isAccepted()
        drop = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        tab.dropEvent(drop)
        assert drop.isAccepted()
        assert batches[-1] == (pac,)
    finally:
        tab.close()


def test_command_palette_and_saved_work_non_vanilla_loose_mod(tmp_path: Path, monkeypatch) -> None:
    from cdmw.ui.commands.registry import CommandRegistry

    registry = CommandRegistry()
    monkeypatch.setattr("cdmw.ui.mesh_editor.local_mesh_commands.command_registry", lambda: registry)
    called: list[str] = []
    shell = SimpleNamespace(_shell_busy=False, _open_local_mesh_editor_file=lambda: called.append("open"))
    install_local_mesh_commands(shell)
    cmd = registry.get(COMMAND_ID)
    assert cmd is not None
    cmd.run()
    assert called == ["open"]

    # Drafts & Mods: Add Mod Folder with non-vanilla loose .pac
    draft_root = tmp_path / "drafts"
    mod_root = tmp_path / "custom_mod_folder"
    pac = mod_root / "character" / "model" / "1_phm" / "custom_non_vanilla.pac"
    pac.parent.mkdir(parents=True)
    pac.write_bytes(_synthetic_pac_bytes())

    add_built_mod_folder(draft_root, mod_root)
    rows = list_saved_work(draft_root)
    assert len(rows) == 1
    row = rows[0]
    assert local_built_mod_mesh_path(row) == pac.resolve()
    assert saved_work_status(row, found=False, local_file_exists=True) == STATUS_LOCAL_ONLY
    assert saved_work_status_text(STATUS_LOCAL_ONLY) == "Custom file (not in vanilla game)"

    # Continue Editing routes to open_local_mesh_file when vanilla archives lack the path
    routed: list[tuple[Path, Path | None, str]] = []
    monkeypatch.setattr(
        "cdmw.ui.mesh_editor.local_mesh_open.open_local_mesh_file",
        lambda _shell, path, *, mod_root=None, display_name="", **_kw: routed.append(
            (Path(path), mod_root, display_name)
        ),
    )

    class _FakeBridge(MeshEditorSavedWorkBridgeMixin):
        def __init__(self):
            self.statuses = []

        def set_status_message(self, message, *, error=False):
            self.statuses.append((message, error))

    bridge = _FakeBridge()
    bridge._reveal_mesh_saved_work_source(row, {})
    assert routed == [(pac.resolve(), mod_root.resolve(), row.display_name)]


def test_steamapps_common_path_is_never_classified_as_game_root_and_str_has_inferred_path(tmp_path: Path) -> None:
    steam_mesh = tmp_path / "steamapps" / "common" / "Crimson Desert" / "loose" / "custom_armor.pac"
    steam_mesh.parent.mkdir(parents=True)
    steam_mesh.write_bytes(b"PAR ")
    vpath, root, inferred = infer_local_mesh_virtual_path(steam_mesh)
    assert inferred is False
    assert vpath == "local/custom_armor.pac"
    assert root == steam_mesh.parent.resolve()
    assert has_inferred_game_path("character/model/1_pc/sword.pac") is True
    assert has_inferred_game_path("local/custom_armor.pac") is False


def test_bare_custom_pac_requests_player_pab_fallback_basenames(tmp_path: Path) -> None:
    from cdmw.modding.skeleton_parser import FALLBACK_PLAYER_PAB_BASENAMES

    pac = tmp_path / "my_custom_armor.pac"
    pac.write_bytes(_synthetic_pac_bytes())
    prepared = prepare_local_mesh_source(pac)
    assert prepared.entry.path == "local/my_custom_armor.pac"
    for basename in FALLBACK_PLAYER_PAB_BASENAMES:
        assert basename in prepared.missing_vanilla_basenames


def test_a_new_items_model_in_the_mods_own_archive_is_not_missing(tmp_path: Path) -> None:
    from cdmw.core.archive_overlay import OverlayFile, build_overlay_archive
    from cdmw.services.mesh_saved_work_service import mod_brings_its_model

    model = "character/model/1_pc/1_phm/weapon/new_sword.pac"
    built = build_overlay_archive([OverlayFile(model, b"PAR new model", 13)])
    group = tmp_path / "mod" / "0036"
    group.mkdir(parents=True)
    (group / "0.pamt").write_bytes(built.pamt_bytes)
    (group / "0.paz").write_bytes(built.paz_bytes)
    add_built_mod_folder(tmp_path / "drafts", tmp_path / "mod")
    row = list_saved_work(tmp_path / "drafts")[0]
    assert row.source_archive_path == model and local_built_mod_mesh_path(row) is None
    assert mod_brings_its_model(row)
    assert saved_work_status(row, found=False, local_file_exists=mod_brings_its_model(row)) == STATUS_LOCAL_ONLY
