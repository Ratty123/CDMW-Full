"""Every tab, at a small and a large window: no text cut off, no control over another, one control height."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
#: Room for the largest window, at 100 % scaling. Qt's own offscreen screen is 800 pixels wide.
SCREEN = {"screens": [{"name": "main", "x": 0, "y": 0, "width": 1920, "height": 1080,
                       "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}


@pytest.mark.parametrize("size", [(1350, 870), (1880, 1000)], ids=["small", "large"])
def test_every_page_of_every_tab_fits(tmp_path: Path, size: tuple[int, int]) -> None:
    (tmp_path / "screen.json").write_text(json.dumps(SCREEN), encoding="utf-8")
    environment = {
        **os.environ,
        # A relative file name: Qt splits this setting at every colon, also at the one of a drive.
        "QT_QPA_PLATFORM": "offscreen:configfile=screen.json",
        "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "tests")]),
    }
    if sys.platform == "win32":
        # Qt's offscreen screen has no fonts of its own on Windows: every text would be measured as boxes.
        environment.setdefault("QT_QPA_FONTDIR", str(Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"))
    run = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "ui_fit.py"), str(tmp_path), *map(str, size)],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=240, check=False,
    )
    written = tmp_path / "fit.json"
    assert written.is_file(), run.stderr[-3000:]
    result = json.loads(written.read_text(encoding="utf-8"))
    assert result["size"] == list(size)
    # The walk really opened the pages, and not only the first one of each tab.
    assert len(result["pages"]) >= 20, sorted(result["pages"])
    assert {page: lines for page, lines in result["pages"].items() if lines} == {}
