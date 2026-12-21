"""Run focused CDMW pytest nodes or an explicit offline codex_check area."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv/Scripts/python.exe"
AREAS = ("smoke", "stability", "responsiveness", "archive", "texture",
         "mesh-contract", "mesh-native", "mesh-unit", "full")


def command(run: Path, targets: list[str], area: str | None) -> list[str]:
    if not PYTHON.is_file():
        raise FileNotFoundError(f"Missing project interpreter {PYTHON}")
    junit = run / "junit"
    if area:
        shell = shutil.which("powershell.exe") or shutil.which("pwsh")
        if not shell:
            raise RuntimeError("PowerShell is required for area checks")
        return [shell, "-NoProfile", "-NonInteractive", "-File", str(ROOT / "scripts/codex_check.ps1"),
                "-Area", area, "-PytestBaseTemp", str(run / "pytest"), "-JUnitDirectory", str(junit)]
    for target in targets:
        path = (ROOT / target.split("::", 1)[0]).resolve()
        if not path.is_relative_to(ROOT / "tests") or path.suffix != ".py" or not path.is_file():
            raise ValueError(f"Expected an existing test file or node under tests/ (got {target})")
    junit.mkdir()
    (junit / "expected.txt").write_text("1", encoding="ascii")
    return [str(PYTHON), "-X", "faulthandler", "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
            f"--basetemp={run / 'pytest'}", f"--junitxml={junit / '1.xml'}", "--", *targets]


def collect(junit: Path) -> dict:
    expected = int((junit / "expected.txt").read_text(encoding="ascii"))
    files = sorted(junit.glob("*.xml"))
    if expected < 1 or len(files) != expected or {f.stem for f in files} != {str(i + 1) for i in range(expected)}:
        raise ValueError(f"Expected {expected} pytest reports, found {len(files)}")
    counts = {"total": 0, "passed": 0, "skipped": 0, "failures": 0, "errors": 0}
    details = []
    for path in files:
        root = ET.parse(path).getroot()
        cases = list(root.iter("testcase"))
        suites = list(root.iter("testsuite"))
        if not cases or len(cases) != sum(int(s.get("tests", "0")) for s in suites):
            raise ValueError(f"Missing or incomplete test results in {path}")
        for case in cases:
            counts["total"] += 1
            for tag, key in (("error", "errors"), ("failure", "failures"), ("skipped", "skipped")):
                node = case.find(tag)
                if node is not None:
                    counts[key] += 1
                    details.append({"case": f"{case.get('classname')}::{case.get('name')}",
                                    "status": tag, "reason": node.get("message", "")})
                    break
            else:
                counts["passed"] += 1
        for key in ("errors", "failures", "skipped"):
            if sum(int(s.get(key, "0")) for s in suites) != sum(
                    case.find(key.rstrip("s")) is not None for case in cases):
                raise ValueError(f"Inconsistent {key} count in {path}")
    return {"counts": counts, "details": details}


def execute(args: list[str], log: Path, timeout: int) -> int:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    with log.open("xb") as stream:
        process = subprocess.Popen(args, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
        try:
            return process.wait(timeout)
        finally:
            if process.poll() is None:
                # Stop the area runner and any pytest, native build or Rust children.
                subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                               stdout=stream, stderr=subprocess.STDOUT, check=False)
                process.wait(timeout=15)


def verify(run: Path, targets: list[str], area: str | None, timeout: int) -> int:
    log = run / "output.log"
    summary = run / "result.json"
    result = {"status": "failed", "area": area, "targets": targets,
              "log": str(log), "exit_code": None, "game_tested": False}
    print(f"CDMW offline report: {summary}", flush=True)
    try:
        args = command(run, targets, area)
        code = result["exit_code"] = execute(args, log, timeout)
        # A Qt crash can follow an all-passing pytest summary. The exit code wins.
        if code:
            raise RuntimeError(f"Verification exited with code {code}")
        result.update(collect(run / "junit"))
        counts = result["counts"]
        if counts["errors"] or counts["failures"] or not counts["passed"]:
            raise ValueError(f"No passing tests or unexpected failures: {counts}")
        result["status"] = "passed_with_skips" if counts["skipped"] else "passed"
        print(f"{result['status'].upper()} {counts['passed']} passed, {counts['skipped']} skipped")
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, ET.ParseError) as error:
        result["error"] = str(error)
        if result["exit_code"] and (run / "junit/expected.txt").exists():
            try:
                result.update(collect(run / "junit"))
            except (OSError, ValueError, ET.ParseError) as detail:
                result["report_error"] = str(detail)
        print(f"FAIL {error}\nFull log: {log}", file=sys.stderr)
        if log.exists():
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 4000))
                print(stream.read().decode("utf-8", errors="replace"), file=sys.stderr)
    finally:
        summary.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 1 if result["status"] == "failed" else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="*", help="Test files or node IDs relative to the repository root")
    parser.add_argument("--area", choices=AREAS)
    parser.add_argument("--timeout", type=int, default=3600, help="Overall timeout in seconds")
    args = parser.parse_args()
    if bool(args.tests) == bool(args.area) or args.timeout < 1:
        parser.error("Choose either specific tests or one --area and use a positive timeout")
    return verify(Path(tempfile.mkdtemp(prefix="cdmw-")), args.tests, args.area, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
