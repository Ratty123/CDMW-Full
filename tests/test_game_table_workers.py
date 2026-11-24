"""Game Tables worker lanes on real threads: latest wins, cancellation, nonblocking shutdown."""

from __future__ import annotations

import threading
import time

from PySide6.QtWidgets import QApplication

from cdmw.domain.cancellation import RunCancelled, raise_if_cancelled
from cdmw.workers.game_table_workers import GameTableLane


def app():
    return QApplication.instance() or QApplication([])


def pump_until(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        app().processEvents()
        time.sleep(0.005)
    app().processEvents()
    return condition()


class Recorder:
    def __init__(self, lane: GameTableLane):
        self.completed, self.failed, self.cancelled = [], [], []
        lane.completed.connect(lambda generation, result: self.completed.append((generation, result,
                                                                                threading.current_thread())))
        lane.failed.connect(lambda generation, message: self.failed.append((generation, message)))
        lane.cancelled.connect(lambda generation: self.cancelled.append(generation))


def blocking(release: threading.Event, seen: list, value):
    def task(_log, stop_event):
        seen.append(stop_event)
        while not release.wait(0.01):
            raise_if_cancelled(stop_event, "stopped")
        return value
    return task


def test_a_newer_task_stops_the_running_one_and_only_its_result_arrives():
    app()
    lane = GameTableLane("test")
    record = Recorder(lane)
    release, seen = threading.Event(), []
    first = lane.submit(blocking(release, seen, "old"))
    assert pump_until(lambda: len(seen) == 1)

    second = lane.submit(lambda _log, _stop: "new")
    third = lane.submit(lambda _log, _stop: "newest")  # replaces the pending second, not queued behind it

    assert seen[0].is_set(), "the running task was asked to stop before the next one starts"
    assert pump_until(lambda: record.completed and not lane.busy)
    assert [(g, r) for g, r, _t in record.completed] == [(third, "newest")]
    assert record.completed[0][2] is threading.main_thread(), "results reach the owner's thread"
    assert first in record.cancelled and second not in {g for g, _r, _t in record.completed}
    assert record.failed == []


def test_cancel_discards_the_result_and_failures_report_once():
    app()
    lane = GameTableLane("test")
    record = Recorder(lane)
    release, seen = threading.Event(), []
    lane.submit(blocking(release, seen, "late"))
    assert pump_until(lambda: len(seen) == 1)

    lane.cancel()
    release.set()

    assert pump_until(lambda: not lane.busy)
    assert record.completed == []

    def broken(_log, _stop):
        raise ValueError("the table could not be read")

    generation = lane.submit(broken)
    assert pump_until(lambda: record.failed and not lane.busy)
    assert record.failed == [(generation, "the table could not be read")]


def test_shutdown_returns_at_once_keeps_the_thread_until_it_ends_and_drops_late_results():
    app()
    lane = GameTableLane("test")
    record = Recorder(lane)
    release, seen = threading.Event(), []
    finished = threading.Event()

    def stubborn(_log, stop_event):
        seen.append(stop_event)
        release.wait(5)  # ignores the stop request until released
        finished.set()
        return "late"

    lane.submit(stubborn)
    assert pump_until(lambda: len(seen) == 1)

    started = time.monotonic()
    lane.request_shutdown()
    assert time.monotonic() - started < 0.5
    assert seen[0].is_set()
    workers = lane.iter_shutdown_workers()
    assert len(workers) == 1 and workers[0][0] == "game tables test" and workers[0][1].isRunning()
    assert lane.submit(lambda _log, _stop: "after") == 0

    release.set()
    assert pump_until(lambda: finished.is_set() and not lane.iter_shutdown_workers())
    assert record.completed == [] and record.failed == []


def test_a_synchronous_lane_runs_inline_for_widget_tests():
    app()
    lane = GameTableLane("inline", synchronous=True)
    record = Recorder(lane)

    generation = lane.submit(lambda _log, _stop: 42)

    assert [(g, r) for g, r, _t in record.completed] == [(generation, 42)]

    def cancelled(_log, _stop):
        raise RunCancelled("stopped")

    lane.submit(cancelled)
    assert record.cancelled and record.failed == []
