"""What every chart plays is remembered between starts, for as long as the packages stay the same."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.services import action_chart_edit_service as charts
from cdmw.services import chart_scan_cache
from cdmw.services.action_chart_edit_service import ChartArchiveIndex, ChartScan, ClipUse

PATH = "actionchart/bin__/upperaction/sword_upper.paac"
SCAN = ChartScan(
    {"clip.paa": (ClipUse(PATH, 3),)},
    {PATH: ("actionchart/bin__/upperaction/shared.paac",)},
    {"blend.paa": ((PATH, 7),)},
)


@pytest.fixture
def signature(monkeypatch):
    held = {"packages": [["0009.pamt", 10, 20]]}
    monkeypatch.setattr("tools.placement_studio.corpus.package_signature", lambda _root: held["packages"])
    return held


@pytest.fixture
def reads(monkeypatch):
    seen = []

    def _scan(index, _read, *, stop_event=None):
        seen.append(index)
        return SCAN

    monkeypatch.setattr(chart_scan_cache, "chart_scan", _scan)
    return seen


def _index(root: Path, offset: int = 5) -> ChartArchiveIndex:
    entry = SimpleNamespace(path=PATH, paz_file=root / "0009.paz", offset=offset, comp_size=9)
    return ChartArchiveIndex(root, {".paac": (PATH,)}, {PATH: entry})


def test_second_start_does_not_read_the_charts_again(tmp_path, signature, reads):
    target = tmp_path / "cache" / "chart-scan.json"
    first = chart_scan_cache.cached_chart_scan(_index(tmp_path), None, cache_path=target)
    index = _index(tmp_path)
    second = chart_scan_cache.cached_chart_scan(index, None, cache_path=target)

    assert len(reads) == 1
    assert first == second == SCAN
    # Everything else that asks for this index gets the remembered answer too.
    assert charts.chart_scan(index, None) is second


@pytest.mark.parametrize("change", ["packages", "chart", "damaged", "version"])
def test_a_change_reads_the_charts_again(tmp_path, signature, reads, change):
    target = tmp_path / "chart-scan.json"
    chart_scan_cache.cached_chart_scan(_index(tmp_path), None, cache_path=target)
    offset = 5
    if change == "packages":
        signature["packages"] = [["0009.pamt", 10, 21]]
    elif change == "chart":
        offset = 6
    elif change == "damaged":
        target.write_text(target.read_text(encoding="utf-8")[:40], encoding="utf-8")
    else:
        held = json.loads(target.read_text(encoding="utf-8"))
        target.write_text(json.dumps({**held, "version": 0}), encoding="utf-8")

    assert chart_scan_cache.cached_chart_scan(_index(tmp_path, offset), None, cache_path=target) == SCAN
    assert len(reads) == 2


def test_an_update_during_the_read_is_not_remembered(tmp_path, signature, monkeypatch):
    target = tmp_path / "chart-scan.json"

    def _scan(_index, _read, *, stop_event=None):
        signature["packages"] = [["0009.pamt", 10, 99]]
        return SCAN

    monkeypatch.setattr(chart_scan_cache, "chart_scan", _scan)
    assert chart_scan_cache.cached_chart_scan(_index(tmp_path), None, cache_path=target) == SCAN
    assert not target.exists()


def test_without_packages_nothing_is_written(tmp_path, signature, reads):
    signature["packages"] = []
    target = tmp_path / "chart-scan.json"
    assert chart_scan_cache.cached_chart_scan(_index(tmp_path), None, cache_path=target) == SCAN
    assert not target.exists()
