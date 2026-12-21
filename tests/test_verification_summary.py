"""Exercise the reporting adapter independently of the application's optional gates."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import verify


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "source tree"
    (root / "scripts").mkdir(parents=True)
    (root / "tests").mkdir()
    shutil.copyfile(verify.ROOT / "scripts/codex_check.ps1", root / "scripts/codex_check.ps1")
    monkeypatch.setattr(verify, "ROOT", root)
    monkeypatch.setattr(verify, "PYTHON", Path(sys.executable))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    (root / "tests/test_first.py").write_text("def test_ok(): pass\ndef test_bad(): assert False\n")
    return root


def report(tmp_path):
    return json.loads((tmp_path / "result.json").read_text())


def test_focused_failure_records_node_and_exit_code(checkout, tmp_path):
    assert verify.verify(tmp_path, ["tests/test_first.py::test_bad"], None, 45) == 1
    result = report(tmp_path)
    assert result["exit_code"] == 1 and result["status"] == "failed"
    assert result["details"][0]["case"].endswith("::test_bad")
    assert result["counts"]["total"] == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows area runner")
def test_area_keeps_each_modules_report_and_marks_skips(checkout, tmp_path):
    (checkout / "tests/test_first.py").write_text("def test_ok(): pass\n")
    (checkout / "tests/test_second.py").write_text(
        "import pytest\ndef test_other(): pass\ndef test_skipped(): pytest.skip('optional fixture')\n"
    )
    assert verify.verify(tmp_path, [], "full", 60) == 0
    result = report(tmp_path)
    assert result["status"] == "passed_with_skips"
    assert result["counts"] == dict(total=3, passed=2, skipped=1, failures=0, errors=0)
    assert len(list((tmp_path / "junit").glob("*.xml"))) == 2


@pytest.mark.parametrize("outcome", ["crash", "timeout", "missing", "empty", "all_skipped"])
def test_incomplete_or_crashed_run_cannot_pass(outcome, checkout, tmp_path, monkeypatch):
    def execute(args, log, timeout):
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(args, timeout)
        if outcome == "missing":
            return 0
        xml = '<testsuite tests="1"><testcase name="green"/></testsuite>'
        if outcome == "empty":
            xml = '<testsuite tests="0"/>'
        if outcome == "all_skipped":
            xml = '<testsuite tests="1" skipped="1"><testcase name="skip"><skipped/></testcase></testsuite>'
        (tmp_path / "junit/1.xml").write_text(xml)
        return 7 if outcome == "crash" else 0

    monkeypatch.setattr(verify, "execute", execute)
    assert verify.verify(tmp_path, ["tests/test_first.py"], None, 30) != 0
    result = report(tmp_path)
    assert result["status"] == "failed"
    if outcome == "crash":
        assert result["exit_code"] == 7 and result["counts"]["passed"] == 1


def test_rejects_missing_or_unrelated_paths(checkout, tmp_path):
    for target in ("tests/missing.py", "../other.py", "scripts/codex_check.ps1"):
        with pytest.raises(ValueError):
            verify.command(tmp_path, [target], None)
