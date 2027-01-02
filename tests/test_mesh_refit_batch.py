"""Morph & Refit Batch Multi-Outfit Refit Queue: pipeline, isolation, cancellation and bundling."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from cdmw.domain.mesh.body_hiding import BodyHidingChoice
from cdmw.domain.mesh.jiggle_transfer import JiggleTransferSettings
from cdmw.domain.mesh.refit_batch import (
    CANCELLED, FAILED, PASS, TOUCH_UP, WARN, RefitBatchItemResult, RefitBatchRecipe, classify,
    minimum_normal_offset, requested_clearance,
)
from cdmw.services.mesh_refit_batch import (
    RefitBatchOutfit, RefitBatchReport, RefitBatchRequest, bundle_outfits, run_refit_batch,
)
from tests.test_mesh_archive_refit import _entry
from tests.test_mesh_pac_topology_serializer import _pac_fixture


def _request(tmp_path, outfits, **kwargs):
    source = _pac_fixture(skinned=True)
    body = _entry(tmp_path, "body.pac", source)
    rows = tuple(RefitBatchOutfit(_entry(tmp_path, name, data), data) for name, data in outfits)
    return RefitBatchRequest(kwargs.pop("request_id", 1), kwargs.pop("recipe", RefitBatchRecipe(reference_body=False)),
                             body, source, rows, tmp_path / "work", **kwargs)


# -- rules ----------------------------------------------------------------------------------------


def test_classification():
    assert classify(None, None, 0.0, []) == TOUCH_UP                 # no fit check
    assert classify(0.004, -0.004, 0.0, []) == TOUCH_UP              # behind the skin it is nearest to
    assert classify(0.03, -0.03, 0.0, []) == PASS                    # far away: the local normal says nothing
    assert classify(0.004, 0.004, 0.002, []) == PASS
    assert classify(0.004, 0.004, 0.002, ["lacks a bone"]) == WARN
    assert classify(0.001, 0.001, 0.002, []) == WARN                 # closer than the requested clearance


def test_diagnostic_readers_need_an_available_check():
    from cdmw.domain.mesh.refit_batch import body_clearance

    report = {"available": True, "body_clearance": {"available": True, "minimum_distance": 0.002,
                                                    "minimum_normal_offset": -0.001},
              "parts": [{"requested_clearance": 0.002}]}
    assert body_clearance(report)["minimum_distance"] == 0.002 and requested_clearance(report) == 0.002
    assert body_clearance({**report, "available": False}) is None
    assert body_clearance({"available": True, "body_clearance": {"available": False}}) is None
    assert minimum_normal_offset(report) == -0.001


def test_recipe_round_trip_and_validation():
    recipe = RefitBatchRecipe(True, False, jiggle=JiggleTransferSettings(0.5), body_hiding=BodyHidingChoice("Hand"),
                              name="Kliff to Damiane")
    assert RefitBatchRecipe.from_dict(recipe.to_dict()) == recipe
    with pytest.raises(ValueError):
        RefitBatchRecipe.from_dict({"format": "other"})
    with pytest.raises(ValueError):
        RefitBatchRecipe(jiggle="nope")


def test_request_validation(tmp_path):
    with pytest.raises(ValueError, match="1 to"):
        _request(tmp_path, ())
    data = _pac_fixture(skinned=True)
    with pytest.raises(ValueError, match="twice"):
        _request(tmp_path, (("a.pac", data), ("a.pac", data)))


# -- the pipeline ---------------------------------------------------------------------------------


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setenv("CDMW_MESH_CORE_BIN", os.environ.get(
        "CDMW_MESH_CORE_BIN", r"D:\CLAUDETEST\CDMW Full\native\cdmw_mesh_core\build\Release\cdmw-mesh-core.exe"))


def test_one_bad_outfit_does_not_stop_its_siblings(tmp_path, native):
    good = _pac_fixture(skinned=True)
    request = _request(tmp_path, (("outfit_a.pac", good), ("broken.pac", b"PAR broken"), ("outfit_b.pac", good)))
    seen = []
    report = run_refit_batch(request, on_item_finished=lambda index, result: seen.append((index, result.status)))
    statuses = [result.status for result in report.results]
    assert statuses[1] == FAILED and "broken" not in statuses
    assert statuses[0] in {PASS, WARN, TOUCH_UP} and statuses[2] in {PASS, WARN, TOUCH_UP}, report.to_dict()
    assert [index for index, _ in seen] == [0, 1, 2]
    for index in (0, 2):
        assert (tmp_path / "work" / f"{index:03d}" / "mod" / report.results[index].outfit).is_file()
    assert report.results[1].reason


def test_cancelled_before_the_next_outfit(tmp_path, native):
    good = _pac_fixture(skinned=True)
    request = _request(tmp_path, (("outfit_a.pac", good), ("outfit_b.pac", good)), bundle_root=tmp_path / "bundle")
    stop = threading.Event()
    report = run_refit_batch(request, stop_event=stop, on_item_finished=lambda index, result: stop.set())
    assert report.results[0].status != CANCELLED and report.results[1].status == CANCELLED
    assert report.cancelled and not report.bundle_path and "cancelled" in report.bundle_note
    assert not (tmp_path / "bundle").exists()


def test_bundle_is_a_dmm_pack_of_passing_outfits(tmp_path):
    work = tmp_path / "work"
    for index, name in enumerate(("a", "b", "c")):
        mod = work / f"{index:03d}" / "mod"
        (mod / "character").mkdir(parents=True)
        (mod / "character" / f"{name}.pac").write_bytes(name.encode())
        (mod / "modinfo.json").write_text("{}")
    report = RefitBatchReport(1, [RefitBatchItemResult("character/a.pac", PASS),
                                  RefitBatchItemResult("character/b.pac", TOUCH_UP),
                                  RefitBatchItemResult("character/c.pac", WARN)])
    bundle = bundle_outfits(report, work, tmp_path / "out" / "Refit pack", "Refit pack")
    assert json.loads((bundle / "dmm_pack.json").read_text())["title"] == "Refit pack"
    assert sorted(p.name for p in bundle.iterdir() if p.is_dir()) == ["a", "c"]
    assert (bundle / "a" / "character" / "a.pac").read_bytes() == b"a"
    with pytest.raises(FileExistsError):
        bundle_outfits(report, work, bundle, "Refit pack")
    with pytest.raises(ValueError, match="nothing to bundle"):
        bundle_outfits(RefitBatchReport(1, [RefitBatchItemResult("x", FAILED)]), work, tmp_path / "none", "x")


# -- the queue ------------------------------------------------------------------------------------


def _pump(predicate, timeout=60.0):
    from PySide6.QtCore import QCoreApplication

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _slow_batch(monkeypatch, started, release):
    def fake(request, *, stop_event=None, on_item_started=None, on_item_progress=None, on_item_finished=None):
        report = RefitBatchReport(request.request_id)
        for index, outfit in enumerate(request.outfits):
            if stop_event.is_set():
                report.results.append(RefitBatchItemResult(str(outfit.entry.path), CANCELLED))
                report.cancelled = True
                continue
            on_item_started(index, str(outfit.entry.path))
            started.set()
            release.wait(5)
            result = RefitBatchItemResult(str(outfit.entry.path), PASS)
            report.results.append(result)
            on_item_finished(index, result)
        return report

    monkeypatch.setattr("cdmw.services.mesh_refit_batch.run_refit_batch", fake)


def test_queue_publishes_progress_and_cancels_mid_run(app, tmp_path, monkeypatch):
    from cdmw.workers.mesh_refit_batch_worker import RefitBatchQueue, live_batch_threads

    started, release = threading.Event(), threading.Event()
    _slow_batch(monkeypatch, started, release)
    queue = RefitBatchQueue()
    items, reports = [], []
    queue.item_finished.connect(lambda index, result: items.append((index, result.status)))
    queue.completed.connect(reports.append)
    data = _pac_fixture(skinned=True)
    request = _request(tmp_path, (("a.pac", data), ("b.pac", data), ("c.pac", data)),
                       request_id=queue.next_request_id())
    queue.start(request)
    assert queue.busy and started.wait(5)
    with pytest.raises(RuntimeError, match="already running"):
        queue.start(request)
    queue.cancel()
    release.set()
    assert _pump(lambda: reports and not queue.busy)
    assert items == [(0, PASS)]
    assert [r.status for r in reports[0].results] == [PASS, CANCELLED, CANCELLED] and reports[0].cancelled
    assert _pump(lambda: live_batch_threads() == 0)


def test_shutdown_returns_at_once_and_drops_late_results(app, tmp_path, monkeypatch):
    from cdmw.workers.mesh_refit_batch_worker import RefitBatchQueue, live_batch_threads

    started, release = threading.Event(), threading.Event()
    _slow_batch(monkeypatch, started, release)
    queue = RefitBatchQueue()
    late = []
    queue.item_finished.connect(lambda *args: late.append(args))
    queue.completed.connect(late.append)
    data = _pac_fixture(skinned=True)
    queue.start(_request(tmp_path, (("a.pac", data),), request_id=queue.next_request_id()))
    assert started.wait(5)
    begun = time.monotonic()
    queue.shutdown()
    assert time.monotonic() - begun < 0.5
    release.set()
    assert _pump(lambda: live_batch_threads() == 0)
    assert late == []
    with pytest.raises(RuntimeError, match="shut down"):
        queue.start(_request(tmp_path, (("b.pac", data),), request_id=queue.next_request_id()))


def test_a_stale_request_id_is_refused(app, tmp_path):
    from cdmw.workers.mesh_refit_batch_worker import RefitBatchQueue

    queue = RefitBatchQueue()
    queue.next_request_id()
    data = _pac_fixture(skinned=True)
    with pytest.raises(ValueError, match="request id"):
        queue.start(_request(tmp_path, (("a.pac", data),), request_id=99))


def test_an_unavailable_fit_check_needs_a_touch_up(tmp_path, native, monkeypatch):
    from cdmw.services.mesh_service import MeshService

    monkeypatch.setattr(MeshService, "refit_diagnostics",
                        lambda self, session_id, parts, **_k: {"available": False, "status": "unavailable"})
    report = run_refit_batch(_request(tmp_path, (("outfit_a.pac", _pac_fixture(skinned=True)),)))
    result = report.results[0]
    assert result.status == TOUCH_UP and result.minimum_distance is None
    assert any("not available" in note for note in result.fit_notes)


def test_a_refused_fit_is_never_baked_or_built(tmp_path, native, monkeypatch):
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession

    real = RustMeshAuthoringSession.run_command

    def refusing(self, request):
        result = real(self, request)
        if request.get("command") == "refit_fit_to_body":
            result = {**result, "result": [{"action": "morph_configure_refit", "status": "refused",
                                            "error": "the garment strains past its limit"}]}
        return result

    monkeypatch.setattr(RustMeshAuthoringSession, "run_command", refusing)
    report = run_refit_batch(_request(tmp_path, (("outfit_a.pac", _pac_fixture(skinned=True)),)))
    result = report.results[0]
    assert result.status == FAILED and "strains past its limit" in result.reason
    assert not (tmp_path / "work" / "000" / "mod").exists()


def test_a_failed_outfit_says_why_without_program_wording():
    from cdmw.services.mesh_refit_batch import _failure_text

    slow = _failure_text(RuntimeError("Fit to body: these parts need more than 75 seconds. Set Clearance or "
                                      "Tightness for fewer parts at a time. The fitting stays as it was."))
    assert slow.startswith("This outfit needs more than 75 seconds to fit. Open it in the Mesh Editor")
    assert _failure_text(RuntimeError("Fit to body: Belt fitting did not converge.")) == (
        "Fit to body: Belt fitting did not converge.")
    assert _failure_text(KeyError("paths")) == "KeyError: 'paths'"


def test_a_recipe_runs_its_jiggle_and_body_hiding_steps(tmp_path, native, monkeypatch):
    from cdmw.core.equipment_visibility import SHRINK_PATH
    from cdmw.domain.mesh.jiggle_transfer import JiggleTransferReport
    from tests.test_keep_layers_underneath import mesh_entries
    from tests.test_new_item_body_visibility import SHRINK, prefab
    import cdmw.core.archive_extraction as extraction

    calls = []

    def fake_transfer(snapshot, morph, settings, requests, *, body_current=None, stop_event=None, name_key=None):
        calls.append(settings)
        return requests, JiggleTransferReport(notes=["The garment palette lacks Bip01 L Chest_sub."])

    data = _pac_fixture(skinned=True)
    request = _request(tmp_path, (("outfit_a.pac", data),), recipe=RefitBatchRecipe(
        reference_body=False, jiggle=JiggleTransferSettings(0.5), body_hiding=BodyHidingChoice("Shoulder")))
    outfit = request.outfits[0].entry.path
    prefab_path = "character/bin__/prefab/1_pc/test/outfit.prefab"
    files = {SHRINK_PATH: SHRINK, prefab_path: prefab(((outfit, "Hand"),))}
    entries, read = mesh_entries(files)
    real_read = extraction.read_archive_entry_data
    monkeypatch.setattr("cdmw.services.mesh_service_morph_jiggle.transfer_jiggle_for_build", fake_transfer)
    monkeypatch.setattr("cdmw.services.mesh_layer_visibility.mounted_entries", lambda *_a, **_k: entries)
    monkeypatch.setattr(extraction, "read_archive_entry_data",
                        lambda entry, stop_event=None, **kw: (read(entry), None) if entry.path in files
                        else real_read(entry, stop_event, **kw))
    result = run_refit_batch(request).results[0]
    assert calls == [JiggleTransferSettings(0.5)]
    assert result.status == WARN, result.to_dict()
    assert prefab_path in result.output_files and outfit in result.output_files
    assert any("lacks" in warning for warning in result.warnings)


def test_the_shared_queue_shuts_down_when_the_app_quits(app):
    from cdmw.workers.mesh_refit_batch_worker import shared_refit_batch_queue

    queue = shared_refit_batch_queue()
    assert shared_refit_batch_queue() is queue
    app.aboutToQuit.emit()
    assert queue._closed
    assert shared_refit_batch_queue() is not queue  # a closed queue is replaced, never reused


def test_bundle_outfits_deduplicates_colliding_stems_without_hanging(tmp_path: Path) -> None:
    work = tmp_path / "work"
    for idx in (0, 1):
        mod = work / f"{idx:03d}" / "mod"
        mod.mkdir(parents=True)
        (mod / "marker.txt").write_text(str(idx), encoding="utf-8")
    report = RefitBatchReport(
        request_id=1,
        results=[
            RefitBatchItemResult("character/a/coat.pac", PASS),
            RefitBatchItemResult("character/b/coat.pac", WARN),
        ],
    )
    bundle = bundle_outfits(report, work, tmp_path / "bundle", "Duplicate Stems")
    assert (bundle / "coat" / "marker.txt").read_text(encoding="utf-8") == "0"
    assert (bundle / "coat_1" / "marker.txt").read_text(encoding="utf-8") == "1"
