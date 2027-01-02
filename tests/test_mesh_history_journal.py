"""P14: undo history that survives a restart, as a journal of a draft's saved states."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection
from cdmw.services import mesh_history_journal as journal
from cdmw.services.mesh_service import MeshHistoryJournalError, MeshService
from tests.test_mesh_geometry_layers import _persistent_layer_mesh


# ------------------------------------------------------------- the journal file


def _generation(root: Path, name: str, payload: str = "{}", extra: int = 0) -> str:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "generation.json").write_text(payload, encoding="utf-8")
    if extra:
        (folder / "blob.bin").write_bytes(b"x" * extra)
    return name


def _record(root: Path, depth: int, *, extra: int = 0, kind: str = journal.KIND_DRAFT) -> journal.JournalRecord:
    name = _generation(root, f"generation-{1000 + depth}-{uuid4().hex[:8]}", payload=f'{{"d":{depth}}}', extra=extra)
    return journal.new_record(root, name, depth=depth, kind=kind, labels=(f"step {depth}",), part_ids=(depth,))


def _put(root: Path, record: journal.JournalRecord, *, future_valid: bool = False, steps: int = 64,
         size: int = 1 << 30, keep=()) -> journal.Journal:
    return journal.record_state(root, record, future_valid=future_valid, max_steps=steps, max_bytes=size, keep=keep)


def test_records_are_appended_as_lines_and_read_back_by_depth(tmp_path) -> None:
    first, second = _record(tmp_path, 0), _record(tmp_path, 1)
    _put(tmp_path, first)
    _put(tmp_path, second)
    lines = journal.journal_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[1])["generation"] == second.generation
    read = journal.read_journal(tmp_path)
    assert [record.depth for record in read.records] == [0, 1]
    assert read.records[1].labels == ("step 1",) and read.records[1].part_ids == (1,)
    assert read.before(1) == first and read.after(0) == second and read.after(1) is None


def test_an_edit_drops_the_future_and_an_undo_keeps_it(tmp_path) -> None:
    records = [_record(tmp_path, depth) for depth in range(3)]
    for record in records:
        _put(tmp_path, record)
    # An undo back to depth 1 saved again: the step at 1 is replaced, 2 stays a redo.
    again = _record(tmp_path, 1)
    _put(tmp_path, again, future_valid=True)
    assert [r.generation for r in journal.read_journal(tmp_path).records] == [
        records[0].generation, again.generation, records[2].generation]
    assert not (tmp_path / records[1].generation).exists()
    # An edit at depth 1: the step at 2 can no longer be reached and its folder goes.
    edited = _record(tmp_path, 1)
    _put(tmp_path, edited, future_valid=False)
    assert [r.generation for r in journal.read_journal(tmp_path).records] == [records[0].generation, edited.generation]
    assert not (tmp_path / records[2].generation).exists()


def test_the_journal_is_pruned_to_the_step_and_size_limits(tmp_path) -> None:
    kept = _record(tmp_path, 0, extra=10)
    _put(tmp_path, kept)
    for depth in range(1, 5):
        _put(tmp_path, _record(tmp_path, depth, extra=10), steps=3, keep=(kept.generation,))
    read = journal.read_journal(tmp_path)
    assert [record.depth for record in read.records] == [2, 3, 4]
    assert (tmp_path / kept.generation).is_dir()  # the descriptor's fallback is kept on disk
    big = _record(tmp_path, 5, extra=1000)
    read = _put(tmp_path, big, size=1010)
    assert [record.depth for record in read.records] == [5]  # a large state alone keeps its step
    assert read.size_bytes == big.size_bytes


def test_a_truncated_last_line_is_ignored(tmp_path) -> None:
    first, second = _record(tmp_path, 0), _record(tmp_path, 1)
    _put(tmp_path, first)
    path = journal.journal_path(tmp_path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(second.line()[:40])  # a crash mid-write
    read = journal.read_journal(tmp_path)
    assert [record.generation for record in read.records] == [first.generation] and read.ignored_lines == 1
    third = _record(tmp_path, 1)
    _put(tmp_path, third)  # the next write rewrites the file without the broken line
    assert journal.read_journal(tmp_path).ignored_lines == 0


def test_a_changed_generation_fails_its_digest(tmp_path) -> None:
    record = _record(tmp_path, 0)
    _put(tmp_path, record)
    assert journal.verify_record(tmp_path, record) == ""
    (tmp_path / record.generation / "generation.json").write_text('{"d":"changed"}', encoding="utf-8")
    assert "does not match" in journal.verify_record(tmp_path, record)
    (tmp_path / record.generation / "generation.json").unlink()
    assert journal.verify_record(tmp_path, record)


def test_a_clean_mark_survives_a_rewrite(tmp_path) -> None:
    first = _record(tmp_path, 0)
    _put(tmp_path, first)
    journal.mark_clean(tmp_path, first.generation)
    again = _record(tmp_path, 0)
    _put(tmp_path, again, future_valid=True)  # the same state saved again by an undo: still clean
    assert journal.read_journal(tmp_path).clean_generation == again.generation
    _put(tmp_path, _record(tmp_path, 0), future_valid=False)  # an edit at that depth: no longer clean
    assert journal.read_journal(tmp_path).clean_generation == ""
    second = _record(tmp_path, 1)
    _put(tmp_path, second)
    journal.mark_clean(tmp_path, second.generation)
    _put(tmp_path, _record(tmp_path, 2))
    assert journal.read_journal(tmp_path).clean_generation == second.generation


def test_a_step_saved_again_keeps_its_name(tmp_path) -> None:
    """An undo back to a step, or a second save of it, recorded it without its name:
    History then showed that step unnamed once the draft was opened again."""

    _put(tmp_path, _record(tmp_path, 1))
    _put(tmp_path, _record(tmp_path, 2))
    _put(tmp_path, replace(_record(tmp_path, 1), labels=(), part_ids=()), future_valid=True)
    records = journal.read_journal(tmp_path).records
    assert [(record.depth, record.labels, record.part_ids) for record in records] == [
        (1, ("step 1",), (1,)), (2, ("step 2",), (2,))]
    _put(tmp_path, replace(_record(tmp_path, 1), labels=(), part_ids=()))  # an edit took its place
    assert [record.labels for record in journal.read_journal(tmp_path).records] == [()]


# ------------------------------------------------------------- a draft's session


def _x(service: MeshService, session_id: str) -> float:
    return float(service.working_mesh(session_id, clone=True).submeshes[0].vertices[0][0])


def _move(service: MeshService, session_id: str, dx: float) -> None:
    service.apply_command(session_id, MeshEditCommand(
        "transform", selection=MeshEditSelection.from_maps(vertices_by_submesh={0: (0,)}),
        params={"translate": (dx, 0.0, 0.0)}))
    service.retry_mesh_layer_autosave(session_id)


def _open(root: Path) -> tuple[MeshService, str]:
    mesh, _project, _manifest = _persistent_layer_mesh(root)
    service = MeshService()
    view = service.open_edit_session(mesh, session_id=f"journal-{uuid4().hex}", mode="edit")
    return service, view.session_id


def test_undo_history_survives_closing_the_draft(tmp_path) -> None:
    service, session_id = _open(tmp_path)
    for _ in range(3):
        _move(service, session_id, 0.25)
    project_root = tmp_path / "mesh_layers"
    records = journal.read_journal(project_root).records
    assert [record.depth for record in records] == [1, 2, 3]
    assert records[0].labels and records[0].part_ids == (0,)
    service.close_edit_session(session_id)

    service, session_id = _open(tmp_path)
    view = service.session_view(session_id)
    assert view.undo_count == 0 and view.journal_undo_available and not view.journal_redo_available
    assert _x(service, session_id) == pytest.approx(0.75)
    result = service.step_history_journal(session_id, -1)
    assert result.ok and _x(service, session_id) == pytest.approx(0.5)
    service.step_history_journal(session_id, -1)
    assert _x(service, session_id) == pytest.approx(0.25)
    assert not service.session_view(session_id).journal_undo_available  # the first saved step
    service.step_history_journal(session_id, 1)
    assert _x(service, session_id) == pytest.approx(0.5)
    service.close_edit_session(session_id)

    # The draft reopens where the history was left, with its future still there.
    service, session_id = _open(tmp_path)
    assert _x(service, session_id) == pytest.approx(0.5)
    view = service.session_view(session_id)
    assert view.journal_undo_available and view.journal_redo_available
    # An edit here ends that future, as a redo stack is cleared.
    _move(service, session_id, 1.0)
    assert [record.depth for record in journal.read_journal(project_root).records] == [1, 2, 3]
    assert not service.session_view(session_id).journal_redo_available
    service.close_edit_session(session_id)
    service, session_id = _open(tmp_path)
    assert _x(service, session_id) == pytest.approx(1.5)
    service.close_edit_session(session_id)


def test_in_memory_undo_comes_first_and_moves_the_journal_with_it(tmp_path) -> None:
    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    _move(service, session_id, 0.25)
    service.undo(session_id)
    service.retry_mesh_layer_autosave(session_id)
    project_root = tmp_path / "mesh_layers"
    # The undo saved depth 1 again and kept depth 2 as the journal's future.
    assert [record.depth for record in journal.read_journal(project_root).records] == [1, 2]
    view = service.session_view(session_id)
    assert view.undo_count == 1 and not view.journal_undo_available
    service.close_edit_session(session_id)
    service, session_id = _open(tmp_path)
    assert _x(service, session_id) == pytest.approx(0.25)
    assert service.session_view(session_id).journal_redo_available
    service.step_history_journal(session_id, 1)
    assert _x(service, session_id) == pytest.approx(0.5)
    service.close_edit_session(session_id)


def test_a_step_that_fails_its_digest_stops_there_and_changes_nothing(tmp_path) -> None:
    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    _move(service, session_id, 0.25)
    service.close_edit_session(session_id)
    project_root = tmp_path / "mesh_layers"
    first = journal.read_journal(project_root).records[0]
    manifest = project_root / first.generation / "generation.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")

    service, session_id = _open(tmp_path)
    descriptor_before = (project_root / "mesh_layer_project.json").read_text(encoding="utf-8")
    with pytest.raises(MeshHistoryJournalError, match="last good step"):
        service.step_history_journal(session_id, -1)
    assert _x(service, session_id) == pytest.approx(0.5)
    assert (project_root / "mesh_layer_project.json").read_text(encoding="utf-8") == descriptor_before
    service.close_edit_session(session_id)


def test_the_journal_keeps_no_more_than_the_history_limit(tmp_path) -> None:
    mesh, _project, _manifest = _persistent_layer_mesh(tmp_path)
    service = MeshService(max_history=2)
    session_id = service.open_edit_session(mesh, session_id=f"journal-{uuid4().hex}", mode="edit").session_id
    for _ in range(4):
        _move(service, session_id, 0.25)
    project_root = tmp_path / "mesh_layers"
    records = journal.read_journal(project_root).records
    assert [record.depth for record in records] == [3, 4]
    descriptor = json.loads((project_root / "mesh_layer_project.json").read_text(encoding="utf-8"))
    on_disk = sorted(path.name for path in project_root.iterdir() if path.name.startswith("generation-"))
    assert on_disk == sorted({record.generation for record in records} | {descriptor["previous_generation"]})
    service.close_edit_session(session_id)


def test_the_recovery_point_survives_pruning_and_replaces_its_predecessor(tmp_path) -> None:
    kept = _record(tmp_path, 0)
    _put(tmp_path, kept)
    first = _generation(tmp_path, "generation-2000-aaaaaaaa", payload='{"r":1}')
    journal.write_editor_recovery(tmp_path, first, base_generation=kept.generation)
    stray = _generation(tmp_path, "generation-2001-bbbbbbbb")
    journal.prune_unjournaled_generations(tmp_path, keep=(kept.generation,))
    assert (tmp_path / first).is_dir() and not (tmp_path / stray).exists()
    second = _generation(tmp_path, "generation-2002-cccccccc", payload='{"r":2}')
    journal.write_editor_recovery(tmp_path, second, base_generation=kept.generation)
    assert not (tmp_path / first).exists()
    recovery = journal.read_editor_recovery(tmp_path)
    assert recovery["generation"] == second and recovery["base_generation"] == kept.generation
    journal.clear_editor_recovery(tmp_path)
    assert journal.read_editor_recovery(tmp_path) is None and not (tmp_path / second).exists()
    assert (tmp_path / kept.generation).is_dir()


def test_finished_or_built_states_are_clean_and_closing_a_draft_loses_nothing(tmp_path) -> None:
    from tests.test_mesh_geometry_layers import _layer_mesh

    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    assert not service.session_view(session_id).history_clean
    service.mark_history_clean(session_id)  # as Build does
    assert service.session_view(session_id).history_clean
    assert journal.read_journal(tmp_path / "mesh_layers").clean_generation
    _move(service, session_id, 0.25)
    assert not service.session_view(session_id).history_clean
    assert not service.closing_loses_work(session_id)  # the draft holds the edit
    service.undo(session_id)
    service.retry_mesh_layer_autosave(session_id)
    assert service.session_view(session_id).history_clean  # back at the built state
    _move(service, session_id, 0.5)
    service.close_edit_session(session_id)
    service, session_id = _open(tmp_path)
    service.step_history_journal(session_id, -1)
    assert service.session_view(session_id).history_clean  # and after a restart
    service.close_edit_session(session_id)

    disk = MeshService()
    disk_id = disk.open_edit_session(_layer_mesh(), session_id=f"disk-{uuid4().hex}", mode="edit").session_id
    assert not disk.closing_loses_work(disk_id) and disk.session_view(disk_id).history_clean
    disk.apply_command(disk_id, MeshEditCommand(
        "transform", selection=MeshEditSelection.from_maps(vertices_by_submesh={0: (0,)}),
        params={"translate": (0.5, 0.0, 0.0)}))
    assert disk.closing_loses_work(disk_id) and not disk.session_view(disk_id).history_clean
    disk.close_edit_session(disk_id)


def test_settings_names_the_service_history_limits() -> None:
    """Section 8.7 D5: the Settings line reads the service's limits, not a fixed text."""

    from cdmw.services.mesh_service import _DEFAULT_MESH_HISTORY_BYTES
    from cdmw.ui.settings_tab import mesh_history_limits

    assert mesh_history_limits() == (MeshService().max_history, _DEFAULT_MESH_HISTORY_BYTES // (1024 * 1024))
    source = Path("cdmw/ui/settings_tab.py").read_text(encoding="utf-8")
    assert "up to {steps} undo steps and {mib} MiB each" in source


def test_the_recovery_point_counts_toward_the_history_cap(tmp_path) -> None:
    """Section 8.7 D5: the unfinished edits kept for a crash are inside the cap."""

    def journalled(with_recovery: bool, root: Path) -> int:
        service, session_id = _open(root)
        try:
            project = root / "mesh_layers"
            _move(service, session_id, 0.25)
            service.retry_mesh_layer_autosave(session_id)
            first = journal.read_journal(project).records[-1]
            # Room for six steps: past the three newest, which the recovery point never removes.
            service.max_history_bytes = first.size_bytes * 6 + first.size_bytes // 2
            if with_recovery:
                journal.write_editor_recovery(project, first.generation, base_generation=first.generation)
            for _ in range(7):
                _move(service, session_id, 0.25)
                service.retry_mesh_layer_autosave(session_id)
            return len(journal.read_journal(project).records)
        finally:
            service.close_edit_session(session_id)

    without = journalled(False, tmp_path / "plain")
    with_recovery = journalled(True, tmp_path / "recovery")
    assert with_recovery < without, (with_recovery, without)


def _recovery_point_of_size(project: Path, size: int) -> str:
    """A recovery point of ``size`` bytes, in a generation of its own."""

    name = "generation-1-recovery0"
    folder = project / name
    folder.mkdir()
    (folder / "submesh-00000-vertices.bin").write_bytes(bytes(size))
    (folder / "generation.json").write_text("{}", encoding="utf-8")
    journal.write_editor_recovery(project, name, base_generation=name)
    return name


def test_a_large_recovery_point_takes_half_the_cap_and_keeps_the_three_newest_steps(tmp_path) -> None:
    """Section 8.9 (D5's consequence): a recovery point as large as the whole cap left
    no room for saved steps, and every step but the newest was deleted for good."""

    service, session_id = _open(tmp_path)
    try:
        project = tmp_path / "mesh_layers"
        _move(service, session_id, 0.25)
        step = journal.read_journal(project).records[-1].size_bytes
        service.max_history_bytes = step * 6 + step // 2
        _recovery_point_of_size(project, service.max_history_bytes * 2)  # larger than the cap
        for _ in range(7):
            _move(service, session_id, 0.25)
        records = journal.read_journal(project).records
        # Half the cap goes to the recovery point; the rest holds three steps, never fewer.
        assert len(records) == journal.RECOVERY_PROTECTED_STEPS, [record.depth for record in records]
        assert records[-1].depth == service._session(session_id).history_journal_depth
    finally:
        service.close_edit_session(session_id)


def test_the_recovery_point_is_measured_once_per_generation(tmp_path, monkeypatch) -> None:
    """Section 8.9: generation_size walked the recovery folder at every saved step."""

    service, session_id = _open(tmp_path)
    try:
        project = tmp_path / "mesh_layers"
        _move(service, session_id, 0.25)
        recovery = _recovery_point_of_size(project, 1024)
        walked: list[str] = []
        size = journal.generation_size
        monkeypatch.setattr(journal, "generation_size",
                            lambda root, generation: walked.append(generation) or size(root, generation))
        for _ in range(3):
            _move(service, session_id, 0.25)
        assert walked.count(recovery) == 1, walked
    finally:
        service.close_edit_session(session_id)


def test_undo_and_redo_continue_into_the_saved_steps(tmp_path) -> None:
    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    _move(service, session_id, 0.25)
    service.close_edit_session(session_id)
    service, session_id = _open(tmp_path)
    result = service.undo(session_id)  # the in-memory history is empty: the journal answers
    assert result.ok and result.action == "journal_undo" and _x(service, session_id) == pytest.approx(0.25)
    assert service.undo(session_id).status == "noop"  # nothing before the first saved step
    assert service.redo(session_id).action == "journal_redo" and _x(service, session_id) == pytest.approx(0.5)
    service.close_edit_session(session_id)


def test_a_journal_undo_never_drops_an_unsaved_redo_state(tmp_path) -> None:
    """Section 8.7 A2: the in-memory redo stack holds a state the journal does not have."""
    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    _move(service, session_id, 0.25)
    service.close_edit_session(session_id)
    service, session_id = _open(tmp_path)  # at 0.5, two saved steps, empty memory
    session = service._session(session_id)
    service.apply_command(session_id, MeshEditCommand(
        "transform", selection=MeshEditSelection.from_maps(vertices_by_submesh={0: (0,)}),
        params={"translate": (1.0, 0.0, 0.0)}))
    if session.mesh_layer_autosave_timer is not None:
        session.mesh_layer_autosave_timer.cancel()  # the edit is not saved yet
    assert _x(service, session_id) == pytest.approx(1.5)
    service.undo(session_id)  # in memory: back to 0.5, the 1.5 state is a redo
    if session.mesh_layer_autosave_timer is not None:
        session.mesh_layer_autosave_timer.cancel()
    service.undo(session_id)  # the in-memory stack is empty: a journal step to 0.25
    assert _x(service, session_id) == pytest.approx(0.25)
    seen = []
    for _ in range(4):
        result = service.redo(session_id)
        if result.status == "noop":
            break
        seen.append(round(_x(service, session_id), 4))
    assert 1.5 in seen, f"the unsaved state was lost; Redo reached {seen}"
    service.close_edit_session(session_id, force_without_saving=True)


def test_a_journal_that_cannot_be_read_leaves_the_draft_readable(tmp_path) -> None:
    """Section 8.7 A12: a damaged journal must not stop the draft from opening, nor cost generations."""
    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    _move(service, session_id, 0.25)
    service.close_edit_session(session_id)
    project_root = tmp_path / "mesh_layers"
    path = journal.journal_path(project_root)
    path.write_bytes(path.read_bytes() + b"\xff\xfe broken \xff\n")
    generations = sorted(p.name for p in project_root.iterdir() if p.name.startswith("generation-"))
    service, session_id = _open(tmp_path)  # must not raise
    assert _x(service, session_id) == pytest.approx(0.5)
    _move(service, session_id, 0.25)
    still = sorted(p.name for p in project_root.iterdir() if p.name.startswith("generation-"))
    assert set(generations) <= set(still), "an unreadable journal cost saved generations"
    service.close_edit_session(session_id)


def test_a_copied_draft_keeps_every_step_its_journal_names(tmp_path) -> None:
    """Section 8.7 A10: Duplicate and Build copy the draft; its history must still work in the copy."""
    from cdmw.services.mesh_saved_work_service import _copy_draft

    source = tmp_path / "draft"
    service, session_id = _open(source)
    for _ in range(3):
        _move(service, session_id, 0.25)
    service.close_edit_session(session_id)
    project = source / "mesh_layers"
    named = {record.generation for record in journal.read_journal(project).records}
    assert len(named) == 3
    target = tmp_path / "copy"
    _copy_draft(source, target, None)
    copied = {path.name for path in (target / "mesh_layers").iterdir() if path.name.startswith("generation-")}
    assert named <= copied, f"the copy lost {sorted(named - copied)}"


def test_the_clean_mark_decides_whether_closing_a_mesh_without_a_draft_loses_work() -> None:
    """Section 8.7 D4: ``history_clean`` had no reader; the close prompt counted undo steps."""

    from tests.test_mesh_geometry_layers import _layer_mesh

    disk = MeshService()
    disk_id = disk.open_edit_session(_layer_mesh(), session_id=f"disk-{uuid4().hex}", mode="edit").session_id
    try:
        _move(disk, disk_id, 0.5)
        assert disk.closing_loses_work(disk_id)
        disk.mark_history_clean(disk_id)  # Finish: the edit is kept as a pending edit
        assert not disk.closing_loses_work(disk_id) and disk.session_view(disk_id).history_clean
        _move(disk, disk_id, 0.25)
        assert disk.closing_loses_work(disk_id)
        disk.undo(disk_id)  # back at the finished state's geometry, but a step was undone
        assert disk.closing_loses_work(disk_id), "asking once too often is safe; losing work is not"
    finally:
        disk.close_edit_session(disk_id)


def test_the_close_prompt_asks_whenever_closing_loses_work(monkeypatch) -> None:
    """The close prompt asked only with undo steps; work the history does not hold was lost silently."""

    from types import SimpleNamespace

    import cdmw.ui.mesh_editor.tab  # noqa: F401 - loads the facade tab_shell reads
    from cdmw.ui.mesh_editor import tab_shell

    asked: list[str] = []
    shown: list[bool] = []
    box = SimpleNamespace(Yes=1, No=0, question=lambda *args: asked.append(args[1]) or 0)
    monkeypatch.setattr(tab_shell._tab, "QMessageBox", box)
    tab = SimpleNamespace(
        has_active_standalone_session=lambda: True,
        standalone_controller=SimpleNamespace(closing_loses_work=lambda: True),
        current_undo_count=0,
        show_empty_state=lambda: shown.append(True),
    )
    tab_shell.MeshEditorTabShellMixin._close_standalone_session_requested(tab)
    assert asked == ["Discard Unsaved Mesh Editor Changes?"] and not shown


def test_a_journal_read_incompletely_is_never_rewritten_or_pruned_in_that_session(tmp_path) -> None:
    """Section 8.8 R8: record_state rewrote the journal without the unreadable line,
    and the prune that followed deleted that line's generation."""

    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    service.retry_mesh_layer_autosave(session_id)
    _move(service, session_id, 0.25)
    service.retry_mesh_layer_autosave(session_id)
    service.close_edit_session(session_id)
    root = tmp_path / "mesh_layers"
    path = journal.journal_path(root)
    first = journal.read_journal(root).records[0]
    # The first record's line becomes unreadable; its generation is still on disk.
    lines = path.read_bytes().splitlines()
    damaged = [b"\xff\xfe not text " + line[10:] if first.generation.encode() in line else line for line in lines]
    path.write_bytes(b"\n".join(damaged) + b"\n")
    before = path.read_bytes()
    assert (root / first.generation).is_dir()

    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.5)
    service.retry_mesh_layer_autosave(session_id)
    service.close_edit_session(session_id)
    assert (root / first.generation).is_dir(), "the unreadable line's generation was deleted"
    assert path.read_bytes().startswith(before), "the journal was rewritten without its unreadable line"


def test_a_journal_that_failed_to_open_is_left_alone(tmp_path, monkeypatch) -> None:
    """Section 8.8 R8: an OSError at open left depth 0, and the next save deleted every step."""

    service, session_id = _open(tmp_path)
    for step in (0.25, 0.25, 0.25):
        _move(service, session_id, step)
        service.retry_mesh_layer_autosave(session_id)
    service.close_edit_session(session_id)
    root = tmp_path / "mesh_layers"
    generations = {record.generation for record in journal.read_journal(root).records}
    real_read = journal.read_journal
    calls = {"n": 0}

    def failing_once(project_root):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("the disk was busy")
        return real_read(project_root)

    monkeypatch.setattr(journal, "read_journal", failing_once)
    service, session_id = _open(tmp_path)
    monkeypatch.setattr(journal, "read_journal", real_read)
    _move(service, session_id, 0.5)
    service.retry_mesh_layer_autosave(session_id)
    service.close_edit_session(session_id)
    assert generations <= {path.name for path in root.iterdir()}, "saved steps were deleted"


def test_a_layer_change_without_a_new_revision_moves_the_clean_mark() -> None:
    """Section 8.8 R12: the clean mark compared the revision only; renaming, showing or
    activating a layer changes the mesh's state without it."""

    from tests.test_mesh_geometry_layers import _layer_mesh

    disk = MeshService()
    disk_id = disk.open_edit_session(_layer_mesh(), session_id=f"disk-{uuid4().hex}", mode="edit").session_id
    try:
        disk.apply_command(disk_id, MeshEditCommand(
            "select", selection=MeshEditSelection.from_maps(faces_by_submesh={0: (0,)}),
            params={"operation": "replace"}))
        disk.copy_selection(disk_id, target="face")
        disk.paste_selection(disk_id)  # a layer of its own: "selection-copy-1"
        disk.mark_history_clean(disk_id)  # Finish or Build
        assert not disk.closing_loses_work(disk_id)
        revision = disk.session_view(disk_id).revision
        disk.rename_geometry_layer(disk_id, "selection-copy-1", "Renamed")
        assert disk.session_view(disk_id).revision == revision  # no new revision
        assert disk.closing_loses_work(disk_id), "the rename was lost on close unasked"
    finally:
        disk.close_edit_session(disk_id)


def test_a_late_draft_save_never_clears_a_newer_editor_s_recovery_point(tmp_path) -> None:
    """Section 8.8 R13: a clean-up asked for by one editor removed the recovery point a
    newer editor wrote before the draft's save landed."""

    service, session_id = _open(tmp_path)
    try:
        root = tmp_path / "mesh_layers"
        for step in (0.25, 0.25):
            _move(service, session_id, step)
            service.retry_mesh_layer_autosave(session_id)
        older, newer = (record.generation for record in journal.read_journal(root).records[-2:])
        journal.write_editor_recovery(root, older, base_generation=older)
        _move(service, session_id, 0.25)
        # The draft's save of this state is still pending (it waits 0.75 s in the app).
        service._session(session_id).mesh_layer_autosave_saved_key = None
        service.clear_editor_recovery_after_next_save(session_id)  # the first editor's Finish
        # A newer editor's unfinished edits, written before the draft's save lands.
        journal.write_editor_recovery(root, newer, base_generation=older)
        service.retry_mesh_layer_autosave(session_id)
        kept = journal.read_editor_recovery(root)
        assert kept is not None and kept["generation"] == newer, kept
    finally:
        service.close_edit_session(session_id)


def _three_saved_steps_then_two_undone(tmp_path):
    service, session_id = _open(tmp_path)
    for _ in range(3):
        _move(service, session_id, 0.25)
        service.retry_mesh_layer_autosave(session_id)
    service.undo(session_id)
    service.undo(session_id)  # in memory: two redo states, both already journalled
    service.retry_mesh_layer_autosave(session_id)
    return service, session_id


def test_a_journal_undo_saves_only_the_redo_states_the_journal_lacks(tmp_path, monkeypatch) -> None:
    """Section 8.8 R7: every redo state was exported again under the export lock."""

    service, session_id = _three_saved_steps_then_two_undone(tmp_path)
    saves = []
    original = service._save_mesh_layer_project_locked
    monkeypatch.setattr(service, "_save_mesh_layer_project_locked",
                        lambda session: saves.append(session.revision) or original(session))
    try:
        service._session(session_id).undo_stack.clear()  # past the in-memory history
        service.step_history_journal(session_id, -1)
        assert len(saves) <= 1, f"journalled redo states were exported again: {len(saves)} saves"
    finally:
        service.close_edit_session(session_id)


def test_a_failed_redo_save_puts_the_position_back(tmp_path, monkeypatch) -> None:
    """Section 8.8 R7: no rollback when one of the redo saves failed."""

    service, session_id = _three_saved_steps_then_two_undone(tmp_path)
    session = service._session(session_id)
    session.redo_stack[-1].journal_depth = 99  # a state the journal does not hold
    x_before, redo_before = _x(service, session_id), len(session.redo_stack)

    def fail(_session):
        raise OSError("the disk is full")

    monkeypatch.setattr(service, "_save_mesh_layer_project_locked", fail)
    try:
        with pytest.raises((OSError, MeshHistoryJournalError)):
            service._save_redo_states_locked(session)
        assert _x(service, session_id) == pytest.approx(x_before)
        assert len(session.redo_stack) == redo_before
    finally:
        monkeypatch.undo()
        service.close_edit_session(session_id)


def test_the_first_saved_step_can_be_undone_after_a_restart(tmp_path) -> None:
    """Section 8.7 D3: the state the draft opened with was never journalled. Here a
    draft saved before its journal existed (P14) is reopened, edited and reopened."""

    service, session_id = _open(tmp_path)
    _move(service, session_id, 0.25)
    service.retry_mesh_layer_autosave(session_id)
    service.close_edit_session(session_id)
    journal.journal_path(tmp_path / "mesh_layers").unlink()  # a draft from before P14
    service, session_id = _open(tmp_path)
    opened = _x(service, session_id)
    _move(service, session_id, 0.25)
    service.retry_mesh_layer_autosave(session_id)
    service.close_edit_session(session_id)
    service, session_id = _open(tmp_path)  # a real reopen, at the first saved step
    try:
        assert _x(service, session_id) == pytest.approx(opened + 0.25)
        result = service.step_history_journal(session_id, -1)
        assert result.status != "noop", "the first saved step could not be undone after the restart"
        assert _x(service, session_id) == pytest.approx(opened)
    finally:
        service.close_edit_session(session_id)


def _replace_moved(service: MeshService, session_id: str, dx: float) -> None:
    """One Finish of the Mesh Editor: the document's mesh replaced by the edited one."""

    mesh = service.working_mesh(session_id, clone=True)
    vertices = list(mesh.submeshes[0].vertices)
    x, y, z = vertices[0]
    vertices[0] = (x + dx, y, z)
    mesh.submeshes[0].vertices = vertices
    service.replace_working_mesh(session_id, mesh)
    service.retry_mesh_layer_autosave(session_id)


def test_a_new_draft_s_first_finish_can_be_undone_after_a_restart(tmp_path) -> None:
    """Section 8.7 D3, option (a): a draft opened from the game's file has no generation
    for its opened state, so its first saved step used to be the oldest one a restart
    could reach. The first save now also writes the opened state, one step below."""

    service, session_id = _open(tmp_path)
    opened = _x(service, session_id)
    _replace_moved(service, session_id, 0.25)
    project_root = tmp_path / "mesh_layers"
    assert [record.depth for record in journal.read_journal(project_root).records] == [0, 1]
    assert _x(service, session_id) == pytest.approx(opened + 0.25), "the session moved while the opened state was saved"
    service.close_edit_session(session_id)
    service, session_id = _open(tmp_path)  # a real reopen, at the first saved step
    try:
        assert _x(service, session_id) == pytest.approx(opened + 0.25)
        assert service.session_view(session_id).journal_undo_available
        result = service.step_history_journal(session_id, -1)
        assert result.ok
        assert _x(service, session_id) == pytest.approx(opened)
    finally:
        service.close_edit_session(session_id)


def test_a_saved_step_restored_after_the_cache_moved_draws_with_this_sessions_materials(tmp_path) -> None:
    """A saved step holds its parts' material bindings as paths into the archive index and
    preview caches. Restored after those were rebuilt (unfinished edits picked up, an Undo
    step from an earlier session), its parts drew raw textures without their material layers."""
    import shutil

    from cdmw.services.mesh_dotnet_material_bindings import _DOTNET_PREVIEW_MATERIAL_ATTRS
    from cdmw.services.mesh_dotnet_reference_composite import decode_dotnet_native_preview_package
    from cdmw.services.mesh_preview_material_source import (
        bind_preview_core_material_source,
        unedited_preview_core_material_source,
    )
    from tests.test_mesh_preview_material_source import _native

    def bind(service: MeshService, session_id: str, cache: Path):
        """Give the session's first part the material a cache generation prepared, as an open does."""
        cache.mkdir(parents=True)
        donor = decode_dotnet_native_preview_package(_native(cache)).submeshes[0]
        part = service._session(session_id).working_mesh.submeshes[0]
        part.material = donor.material
        for name in _DOTNET_PREVIEW_MATERIAL_ATTRS:
            if hasattr(donor, name) and not name.startswith("preview_vertex_") and name != "preview_role":
                setattr(part, name, getattr(donor, name))
        prepared = unedited_preview_core_material_source(donor)
        bind_preview_core_material_source(part, prepared["package"], prepared["batch"], prepared["conservation"])
        source = unedited_preview_core_material_source(part)
        assert source is not None
        return source

    draft = tmp_path / "draft"
    service, session_id = _open(draft)
    bind(service, session_id, tmp_path / "generation-1")
    _move(service, session_id, 0.25)
    _move(service, session_id, 0.25)
    service.close_edit_session(session_id)
    shutil.rmtree(tmp_path / "generation-1")  # the archive index was rebuilt meanwhile

    service, session_id = _open(draft)
    source = bind(service, session_id, tmp_path / "generation-2")
    result = service.step_history_journal(session_id, -1)
    assert result.ok and _x(service, session_id) == pytest.approx(0.25)
    part = service._session(session_id).working_mesh.submeshes[0]
    assert unedited_preview_core_material_source(part) is source
    assert str(part.preview_texture_dds_path).startswith(str(tmp_path / "generation-2"))
    service.close_edit_session(session_id)
