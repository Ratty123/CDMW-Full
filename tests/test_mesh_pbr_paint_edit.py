"""3D PBR Paint layers kept in a Mesh Editor draft (the ``pbr_paint_edit`` component).

The fixture under ``tests/fixtures/pbr_paint_edit_session`` was written by the Mesh
Editor helper itself (``cdmw_pbr_paint_persist::write_pbr_paint_edit_fixture``) and a
Rust test reads it back, so a change of format on either side fails a test.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from cdmw.models import ArchiveEntry
from cdmw.services import crash_draft_recovery
from cdmw.services.mesh_pbr_paint_edit import (
    CACHE_DIRNAME,
    COMPONENT_FILENAME,
    EDIT_DIRNAME,
    LOCAL_DIRNAME,
    TILES_DIRNAME,
    PbrPaintEditError,
    clear_pbr_paint_edit,
    keep_session_edit,
    pbr_paint_edit_hooks,
    portable_component_files,
    read_kept_parts,
    seed_session_edit,
    session_has_unkept_edit,
    summarize_pbr_paint_edit,
    validate_session_entry,
)
from cdmw.services.mesh_saved_work_service import (
    MeshDraftRequest,
    duplicate_saved_draft,
    ensure_session_draft_workspace,
    list_saved_work,
    plan_session_draft,
)

FIXTURE = Path(__file__).parent / "fixtures" / "pbr_paint_edit_session"
PART_FILE = "edit-l0-p1-full-pbr.json"
CACHE_NAME = "l0-p1-full-pbr-0123456789abcdef.bkm"


def _draft(drafts: Path, *, now: float) -> Path:
    data = b"PAC fixture bytes"
    entry = ArchiveEntry("character/model/gauntlet.pac", drafts / "0.pamt", drafts / "0.paz", 0, 64, 64, 0, 0)
    plan = plan_session_draft(drafts, entry, source_sha256=hashlib.sha256(data).hexdigest(),
                              request=MeshDraftRequest(display_name="Gauntlet paint"), now=now)
    ensure_session_draft_workspace(plan, data)
    plan.project_path.parent.mkdir(parents=True)
    plan.project_path.write_text('{"format":"mesh_layer_project_v1"}', encoding="utf-8")
    manifest = json.loads(plan.manifest_path.read_text(encoding="utf-8"))
    manifest["updated_at"] = now
    plan.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return plan.manifest_path.parent


def _session(tmp_path: Path, name: str = "session") -> Path:
    """A session folder as the helper leaves it after painting and baking."""

    root = tmp_path / name
    shutil.copytree(FIXTURE, root)
    (root / CACHE_DIRNAME).mkdir()
    (root / CACHE_DIRNAME / CACHE_NAME).write_bytes(b"CDMWBKM\x01 baked maps")
    return root


def _files(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_the_helpers_fixture_reads_as_its_layers_without_decoding_pixels() -> None:
    (part,) = read_kept_parts(FIXTURE)
    assert not part.problem
    assert (part.key, part.part_name, part.paint_mode, part.resolution) == ("l0-p1-full-pbr", "Gauntlet", "full-pbr", 128)
    assert [(layer.id, layer.kind, layer.mask) for layer in part.layers] == [
        ("paint_1", "paint", "paint_mask"), ("fill_2", "fill", "curvature_edge_wear")]
    assert part.layers[0].channels == ("base_color",)
    # Only the three tiles strokes touched are kept, each named by the SHA-256 of its pixels.
    assert part.tile_count == 3
    assert {path.stem for path in (FIXTURE / EDIT_DIRNAME / TILES_DIRNAME).iterdir()} == set(part.tile_names)
    assert part.needs_baked_maps  # the edge wear mask reads the baked curvature


def test_layers_round_trip_through_the_draft_into_a_reopened_session(tmp_path: Path) -> None:
    session = _session(tmp_path)
    draft = _draft(tmp_path / "drafts", now=time.time() - 3600)
    assert session_has_unkept_edit(session, None)
    assert session_has_unkept_edit(session, draft)

    result = keep_session_edit(session, draft)
    assert (result.parts, result.tiles_copied, result.cache_files, result.problems) == (1, 3, 1, ())
    assert not session_has_unkept_edit(session, draft)
    # The layers are the component; the baked maps are a local cache beside it.
    assert _files(draft / EDIT_DIRNAME) == {**_files(session / EDIT_DIRNAME),
                                            COMPONENT_FILENAME: (draft / EDIT_DIRNAME / COMPONENT_FILENAME).read_bytes()}
    assert (draft / LOCAL_DIRNAME / CACHE_DIRNAME / CACHE_NAME).is_file()
    assert (draft / LOCAL_DIRNAME / ".gitignore").read_text(encoding="utf-8").splitlines()[-1] == "*"
    index = json.loads((draft / EDIT_DIRNAME / COMPONENT_FILENAME).read_text(encoding="utf-8"))
    assert index["component"] == "pbr_paint_edit" and index["local_cache"]["portable"] is False
    assert [part["key"] for part in index["parts"]] == ["l0-p1-full-pbr"]

    # Reopened: a new session folder gets the draft's layers and cache back.
    reopened = tmp_path / "reopened"
    reopened.mkdir()
    seeded = seed_session_edit(draft, reopened)
    assert (seeded.parts, seeded.problems) == (1, ())
    assert _files(reopened / EDIT_DIRNAME) == _files(session / EDIT_DIRNAME)
    assert (reopened / CACHE_DIRNAME / CACHE_NAME).read_bytes() == (session / CACHE_DIRNAME / CACHE_NAME).read_bytes()
    assert validate_session_entry(reopened / EDIT_DIRNAME) == 1 + 1 + 3  # part file, tiles folder, tiles


def test_seeding_never_overwrites_a_part_the_new_session_already_painted(tmp_path: Path) -> None:
    session = _session(tmp_path)
    draft = _draft(tmp_path / "drafts", now=time.time())
    keep_session_edit(session, draft)
    newer = tmp_path / "newer"
    (newer / EDIT_DIRNAME).mkdir(parents=True)
    painted = (session / EDIT_DIRNAME / PART_FILE).read_bytes().replace(b'"Paint 1"', b'"Paint 1 again"')
    (newer / EDIT_DIRNAME / PART_FILE).write_bytes(painted)
    assert seed_session_edit(draft, newer).parts == 0
    assert (newer / EDIT_DIRNAME / PART_FILE).read_bytes() == painted


def test_a_copy_cut_short_or_a_missing_tile_keeps_the_previous_part_whole(tmp_path: Path) -> None:
    session = _session(tmp_path)
    draft = _draft(tmp_path / "drafts", now=time.time())
    keep_session_edit(session, draft)
    kept = (draft / EDIT_DIRNAME / PART_FILE).read_bytes()

    # The helper's next save was cut short: half a part file and a half tile, never renamed.
    (session / EDIT_DIRNAME / f"{PART_FILE}.tmp").write_bytes(b'{"schema": "cdmw_pbr_pa')
    (session / EDIT_DIRNAME / TILES_DIRNAME / f"{'c' * 64}.t16.tmp").write_bytes(b"partial")
    assert keep_session_edit(session, draft).problems == ()
    assert (draft / EDIT_DIRNAME / PART_FILE).read_bytes() == kept
    assert not list((draft / EDIT_DIRNAME).glob("*.tmp"))

    # A part naming a tile that is not there is refused; the draft keeps its last copy.
    part = json.loads((session / EDIT_DIRNAME / PART_FILE).read_text(encoding="utf-8"))
    part["layers"]["layers"][0]["content"]["channels"]["base_color"]["tiles"][0]["sha256"] = "d" * 64
    part["layers"]["layers"][0]["name"] = "Changed"
    (session / EDIT_DIRNAME / PART_FILE).write_text(json.dumps(part), encoding="utf-8")
    result = keep_session_edit(session, draft)
    assert result.parts == 0 and "missing" in result.problems[0]
    assert (draft / EDIT_DIRNAME / PART_FILE).read_bytes() == kept


def test_baked_maps_never_enter_a_portable_copy_of_the_draft(tmp_path: Path) -> None:
    session = _session(tmp_path)
    drafts = tmp_path / "drafts"
    draft = _draft(drafts, now=time.time())
    keep_session_edit(session, draft)
    files = portable_component_files(draft)
    assert files and all(item.startswith(f"{EDIT_DIRNAME}/") for item in files)
    assert f"{EDIT_DIRNAME}/{COMPONENT_FILENAME}" in files
    assert not any(LOCAL_DIRNAME in item or item.endswith(".bkm") for item in files)

    # Duplicate (and the freeze a built mod takes, the same copy) leaves the cache behind.
    row = next(row for row in list_saved_work(drafts) if row.folder == draft)
    copy = duplicate_saved_draft(drafts, row, "Gauntlet variation").parent
    assert _files(copy / EDIT_DIRNAME) == _files(draft / EDIT_DIRNAME)
    assert not (copy / LOCAL_DIRNAME).exists()

    # Deleting the cache costs a bake, never paint: the component still lists every layer.
    shutil.rmtree(draft / LOCAL_DIRNAME)
    (part,) = read_kept_parts(draft)
    assert len(part.layers) == 2 and summarize_pbr_paint_edit(draft).cache_files == 0
    hooks = pbr_paint_edit_hooks(draft)
    assert hooks.component["type"] == "pbr_paint_edit" and hooks.component["regenerable"][-1] == "uv_gbuffer"
    assert hooks.component["files"] == list(files)


def test_crash_recovery_offers_a_draft_whose_only_change_was_paint(tmp_path: Path) -> None:
    drafts = tmp_path / "drafts"
    started = time.time() - 60
    draft = _draft(drafts, now=started - 3600)  # saved before this run started
    heartbeat = {"started_at": str(int(started * 1000)), "last_beat_epoch": time.time(), "clean_shutdown": False}
    assert crash_draft_recovery.drafts_saved_during(heartbeat, drafts) == ()
    keep_session_edit(_session(tmp_path), draft)
    (row,) = crash_draft_recovery.drafts_saved_during(heartbeat, drafts)
    assert row.folder == draft


def test_the_session_folder_accepts_only_what_the_helper_writes(tmp_path: Path) -> None:
    from cdmw.services.mesh_rust_authoring import RustMeshProtocolError, _validate_owned_session_tree

    root = _session(tmp_path)
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    apply_dir = root / "pbr_paint_apply"
    apply_dir.mkdir()
    (apply_dir / "r1_0_base_color.png").write_bytes(b"png")
    (apply_dir / "r2_material.png").write_bytes(b"png")
    # Finish and every command validate the tree: a painted session must pass.
    _validate_owned_session_tree(root)

    for folder, stray in ((apply_dir, "notes.txt"), (root / EDIT_DIRNAME, "readme.json"),
                          (root / EDIT_DIRNAME / TILES_DIRNAME, "short.t16"), (root / CACHE_DIRNAME, "cache.bin")):
        bad = folder / stray
        bad.write_bytes(b"x")
        with pytest.raises(RustMeshProtocolError):
            _validate_owned_session_tree(root)
        bad.unlink()
    with pytest.raises(PbrPaintEditError):
        (root / EDIT_DIRNAME / "nested").mkdir()
        validate_session_entry(root / EDIT_DIRNAME)
    assert validate_session_entry(root / "texture_edits") is None


def test_clearing_removes_the_layers_and_the_cache(tmp_path: Path) -> None:
    draft = _draft(tmp_path / "drafts", now=time.time())
    keep_session_edit(_session(tmp_path), draft)
    clear_pbr_paint_edit(draft)
    assert not (draft / EDIT_DIRNAME).exists() and not (draft / LOCAL_DIRNAME / CACHE_DIRNAME).exists()
    assert read_kept_parts(draft) == ()


def test_the_keeper_says_not_kept_until_a_draft_exists_and_the_close_prompt_asks(tmp_path: Path) -> None:
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    from cdmw.ui.mesh_editor.live_edit.end_edit_prompt import has_pending_edit, has_unfinished_changes
    from cdmw.ui.mesh_editor.pbr_paint_edit_keeping import KEPT_TEXT, NOT_KEPT_TEXT, RESTORED_TEXT, PbrPaintEditKeeper

    app = QApplication.instance() or QApplication([])
    session = _session(tmp_path)
    holder = SimpleNamespace(draft=None)
    pool = QThreadPool()
    keeper = PbrPaintEditKeeper(lambda: session, lambda: holder.draft, pool=pool)
    texts: list[str] = []
    keeper.kept_changed.connect(texts.append)
    tab = SimpleNamespace(_pbr_paint_edit_keeping=keeper)

    def settle() -> None:
        pool.waitForDone(10_000)
        app.processEvents()

    keeper.saved()
    settle()
    assert keeper.unkept() and texts[-1] == NOT_KEPT_TEXT
    assert has_pending_edit(tab) and has_unfinished_changes(tab)

    holder.draft = _draft(tmp_path / "drafts", now=time.time())
    keeper.finished()
    settle()
    assert not keeper.unkept() and texts[-1] == KEPT_TEXT
    assert (holder.draft / EDIT_DIRNAME / PART_FILE).is_file()
    assert not has_unfinished_changes(tab)

    # The draft reopened in a new session: the kept layers go to its folder.
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    reopened = PbrPaintEditKeeper(lambda: fresh, lambda: holder.draft, pool=pool)
    reopened.kept_changed.connect(texts.append)
    assert reopened.seed()
    settle()
    assert texts[-1] == RESTORED_TEXT and (fresh / EDIT_DIRNAME / PART_FILE).is_file()
    keeper.forget()
    assert texts[-1] == "" and not keeper.unkept()


def test_the_texture_panel_shows_whether_the_layers_are_kept() -> None:
    from PySide6.QtWidgets import QApplication, QWidget

    from cdmw.ui.mesh_editor.pbr_paint_edit_keeping import KEPT_TEXT, NOT_KEPT_TEXT
    from cdmw.ui.mesh_editor.texture_tools_dock import MeshEditorTextureTools

    QApplication.instance() or QApplication([])
    dock = MeshEditorTextureTools(editor_factory=QWidget)
    try:
        dock.set_pbr_paint_kept_text(NOT_KEPT_TEXT)
        assert dock.pbr_kept_label.text() == NOT_KEPT_TEXT and not dock.pbr_kept_label.isHidden()
        assert dock.pbr_kept_label.objectName() == "WarningText"
        dock.set_pbr_paint_kept_text(KEPT_TEXT)
        assert dock.pbr_kept_label.objectName() == "HintLabel"
        dock.set_pbr_paint_kept_text("")
        assert dock.pbr_kept_label.isHidden()
    finally:
        dock.deleteLater()


def test_reset_paint_removes_the_part_from_the_draft_so_reopening_does_not_bring_it_back(tmp_path: Path) -> None:
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    from cdmw.services.mesh_pbr_paint_edit import remove_kept_parts
    from cdmw.ui.mesh_editor.pbr_paint_edit_keeping import PbrPaintEditKeeper

    app = QApplication.instance() or QApplication([])
    session = _session(tmp_path)
    draft = _draft(tmp_path / "drafts", now=time.time())
    keep_session_edit(session, draft)
    assert (draft / EDIT_DIRNAME / PART_FILE).is_file()

    # The helper removed the part (Reset Paint) and said so; the keeper follows.
    (session / EDIT_DIRNAME / PART_FILE).unlink()
    pool = QThreadPool()
    keeper = PbrPaintEditKeeper(lambda: session, lambda: draft, pool=pool)
    texts: list[str] = []
    keeper.kept_changed.connect(texts.append)
    keeper.removed("l0-p1-full-pbr")
    pool.waitForDone(10_000)
    app.processEvents()
    assert not (draft / EDIT_DIRNAME / PART_FILE).exists()
    assert not list((draft / EDIT_DIRNAME / TILES_DIRNAME).glob("*.t16"))
    assert not (draft / EDIT_DIRNAME / COMPONENT_FILENAME).exists()
    assert not keeper.unkept() and texts[-1] == ""

    reopened = tmp_path / "reopened"
    reopened.mkdir()
    assert seed_session_edit(draft, reopened).parts == 0
    assert not (reopened / EDIT_DIRNAME / PART_FILE).exists()
    assert remove_kept_parts(draft, ["l0-p1-full-pbr", "../x"]) == 0
