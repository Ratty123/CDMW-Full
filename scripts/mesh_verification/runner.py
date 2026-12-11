"""Run with python -m scripts.mesh_verification --help from the checkout."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

from cdmw.core.protected_roots import add_game_root, check_writable
from cdmw.services.dmm_runtime_mount import installed_build
from cdmw.services.dmm_send import dmm_mods_folder, find_dmm

from .evidence import backup, collect, select_run
from .packages import BELTS, CASES, PLANS, Plan, build_packages, stage

ROOT = Path(__file__).resolve().parents[2]


def worker(case: str, game: Path, output: Path, blender: Path | None) -> dict:
    add_game_root(game)
    check_writable(output)
    if case == "existing":
        from .existing import run
        return run(game, output)
    if case == "refit":
        from .refit import run
        return run(game, output)
    from .appearance import run
    return run(game, output, case, blender)


def selected_plans(cases: list[str] | None, *, belts_only: bool = False) -> tuple[Plan, ...]:
    if belts_only:
        return BELTS
    if not cases:
        return PLANS
    for case in cases:
        if case not in CASES:
            raise ValueError(f"Unknown verification case: {case}")
    return tuple(Plan("Original Hair Trim", (case,), "Compare the lower tips with the original 0022 hair.")
                 if case == "existing" else
                 Plan(case.replace("-", " ").title(), (case,), f"Compare {case} alone against the control.")
                 for case in dict.fromkeys(cases))


def run_logged(command: list[str], log: Path, env: dict, timeout: int) -> None:
    print(f"Running {log.stem}", flush=True)
    with log.open("wb") as stream:
        result = subprocess.run(command, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError(f"{log.stem} failed ({result.returncode}). See {log}")


def check_suites(root: Path, env: dict) -> dict:
    tests = sorted({str(p.relative_to(ROOT)) for glob in (
        "test_mesh_verification*.py", "test_blender_bridge*.py", "*hair*.py",
        "test_mesh_morph*.py", "test_mesh_refit*.py", "test_mesh_archive_refit.py",
        "test_mesh_cloth*.py", "test_mesh_jiggle*.py", "test_mesh_shader*.py",
        "test_mesh_pbr_paint*.py", "test_mesh_mod_finish_export.py", "test_mod_manager_support.py",
    ) for p in (ROOT / "tests").glob(glob)})
    commands = {
        "python-tests": [sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
                         "--junitxml", str(root / "tests.xml"), *tests],
        "rust-tests": ["cargo", "test", "--offline", "--locked", "--manifest-path",
                       str(ROOT / "tools/rust_mesh_lab/Cargo.toml"), "-p", "cdmw_mesh_lab", "--",
                       "--test-threads=4", "headless_ui_tests::blender_bridge", "headless_ui_tests::morph",
                       "headless_ui_tests::refit", "cdmw_hair::", "history_controls_tests",
                       "side_panel_widths", "cdmw_pbr_paint::", "cloth_preview_tests", "jiggle"],
    }
    status = {}
    for label, command in commands.items():
        log = root / f"{label}.log"
        try:
            run_logged(command, log, env, 2400)
            status[label] = "passed"
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            status[label] = str(exc)
    return status


def observations(results: dict) -> list[str]:
    """Summarize measured results separately from checks that still need a player."""
    notes = []
    refit = results.get("refit", {})
    crossings = refit.get("static_lod0_crossing_pairs")
    if crossings:
        before, after = crossings["before"], crossings["after"]
        notes.append("At the closest level the reference pose showed " + ", ".join(
            f"{name} crossings {before[key]} → {after[key]}"
            for key, name in (("outfit_body", "outfit/body"), ("belts_tunic", "belt/tunic"),
                              ("belt_belt", "belt/belt"))) + ". Check the remaining overlaps in motion.")
        if refit.get("writer_warnings"):
            reopened = ", ".join(refit.get("readback_warnings", [])) or "none"
            notes.append(f"Refit writer warnings were {', '.join(refit['writer_warnings'])}. "
                         f"Warnings when reopened were {reopened}.")
    blender = results.get("blender", {})
    if "belt_vertices" in blender:
        notes.append(f"Blender {blender['blender']} changed {blender['belt_vertices']} belt vertices "
                     f"at the closest level and kept {blender['cloth_bindings_preserved']} cloth bindings. "
                     "The belt should return to its original size at a distance.")
        if fit := blender.get("fit"):
            notes.append(f"The belt-to-tunic distance at the 95th percentile changed from "
                         f"{fit['before']['p95']:.5f} to {fit['after']['p95']:.5f} PAC units. "
                         "Check the back edge from below and while moving.")
    cloth = results.get("cloth", {})
    if "guide_count" in cloth:
        notes.append(f"The trousers have {cloth['guide_count']} generated guides "
                     f"({cloth['pinned']} pinned and {cloth['free']} free). Check above the boots.")
    jiggle = results.get("jiggle", {})
    if "changed_vertices" in jiggle:
        notes.append(f"The tunic retained {jiggle['retained']:.0%} of the original jiggle contribution "
                     f"on {jiggle['changed_vertices']} records. Compare the hem during a sudden stop.")
    existing = results.get("existing", {})
    if existing.get("non_height_bytes_identical"):
        notes.append(f"Original hairstyle 0022 retained {existing['guides']} guides and "
                     f"{existing['bindings']:,} cloth bindings. Only card heights changed. "
                     "Motion still needs a game check.")
    # Older saved reports can still receive evidence after a case is retired.
    for case, data in results.items():
        if case.startswith("hair") and data.get("lods"):
            counts = [str(lod["strand_vertices"]) for lod in data["lods"] if "strand_vertices" in lod]
            if counts:
                notes.append(f"The saved {case} trial recorded {', '.join(counts)} strand vertices "
                             "by level on hairstyle 0022.")
    return notes


def evidence_links(run: Path, report: dict) -> list[str]:
    lines = []
    latest = set()
    entries = []
    for result in sorted((run / "observations").glob("*/result.json"), reverse=True):
        try:
            data = json.loads(result.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("mount_hashes_verified"):
            continue
        package = next((p for p in report["packages"] if p["title"] == data.get("trial")), None)
        if not package or set(data.get("file_requests", {})) != set(package["files"]):
            continue
        # Keep every named observation. Supersede early, unannotated snapshots
        # (often taken during loading) once a newer result exists for the trial.
        if package["title"] in latest and not (data.get("screenshot") or data.get("visual_observation")):
            continue
        latest.add(package["title"])
        entries.append((result, data, package))
    for result, data, package in reversed(entries):
        total = len(package["files"])
        seen = sum(bool(n) for n in data["file_requests"].values())
        prefix = result.parent.relative_to(run).as_posix()
        line = f"- [{package['title']}]({prefix}/result.json) · mount verified · {seen}/{total} files requested"
        image = data.get("screenshot")
        if image and image in ("game.png", "game.jpg", "game.jpeg", "game.webp") and (result.parent / image).is_file():
            line += f" · [Screenshot]({prefix}/{image})"
        for view in sorted(result.parent.glob("view-*.png")):
            title = view.stem[5:].replace("-", " ").capitalize()
            if title == "Dmm":
                title = "DMM"
            line += f" · [{title}]({prefix}/{view.name})"
        lines.append(line)
        if data.get("visual_observation"):
            lines.append("  - " + " ".join(str(data["visual_observation"]).splitlines()))
    return lines


def write_report(run: Path, report: dict, *, markdown_only: bool = False) -> None:
    with_hair = any(name == "existing" or name.startswith("hair") for name in report["results"])
    lines = ["# Mesh verification", "", f"Run {report['id']} · {report['status']}", "",
             ("Use Kliff with outfit 0054 and hairstyle 0022. Compare in daylight." if with_hair else
              "Use Kliff with outfit 0054. The packages leave hair and hair textures alone."), ""]
    if report["status"] == "staged":
        lines += ["In DMM, click **Refresh**, enable **one** Verify package alongside the "
                  "original selection, then click **Mount Mods**. Close the game before switching.", ""]
    elif report["status"] == "verified":
        lines += ["The verified packages are local. This run has not installed or mounted them.", ""]
    elif report["status"] == "archived":
        lines += ["These trials have been removed from the DMM library. "
                  "Their original evidence is retained for comparison.", ""]
    evidence = evidence_links(run, report)
    if evidence:
        lines += ["## Recorded in game", "", *evidence, ""]
    for package in report["packages"]:
        lines += ["## " + package["title"], "", package["look_for"], "",
                  f"Verified {len(package['files'])} files by decoding the packaged archive.", ""]
    notes = observations(report["results"])
    if notes:
        lines += ["## What the files show", "", *["- " + note for note in notes], ""]
    lines += ["## Automated checks", ""]
    for case, data in report["results"].items():
        lines.append(f"- [{case}](logs/{case}.json) passed" if "error" not in data
                     else f"- [{case}](logs/{case}.log) failed. {data['error']}")
    for name, result in report.get("checks", {}).items():
        lines.append(f"- [{name}]({name}.log) {result}")
    if report.get("error"):
        lines += ["", report["error"]]
    if report["status"] in ("staged", "verified"):
        lines += ["", "## Game checks", "",
                  "Compare in daylight from close up and at a distance. Turn, jog and stop. "
                  "Close the game before switching packages. Disable all Verify packages and remount to restore the control.",
                  "", "Use the collect command after playing, before remounting. File requests alone cannot verify appearance or motion."]
    outputs = {"REPORT.md": "\n".join(lines)}
    if not markdown_only:
        outputs["report.json"] = json.dumps(report, indent=2, allow_nan=False)
    for name, data in outputs.items():
        tmp = run / (name + ".tmp")
        tmp.write_text(data + "\n", encoding="utf-8")
        tmp.replace(run / name)


def configured_game(dmm: Path | None) -> Path | None:
    if not dmm or not (dmm / "config.json").is_file():
        return None
    configured = json.loads((dmm / "config.json").read_text(encoding="utf-8-sig")).get("gamePath")
    if not isinstance(configured, str) or not configured.strip():
        return None
    return (dmm / configured).resolve()


def staging_folder(dmm: Path | None, game: Path) -> Path:
    if not dmm:
        raise ValueError("Staging requires --dmm pointing to the existing DMM folder.")
    if configured_game(dmm) != game.resolve():
        raise ValueError("DMM must be configured for the game used to build these packages.")
    return dmm_mods_folder(dmm).resolve()


def build(args, game: Path, dmm: Path | None) -> int:
    stamp = installed_build(game)
    plans = selected_plans(args.case, belts_only=args.belts_only)
    selected = [case for plan in plans for case in plan.cases]
    if "blender" in selected and not (args.blender and args.blender.is_file()):
        raise ValueError("Provide --blender with the path to blender.exe or set CDMW_TEST_BLENDER_EXE.")
    run = args.output.resolve()
    check_writable(run)
    mods = staging_folder(dmm, game) if args.stage else None
    if mods is None and dmm and (dmm / "DMM.exe").is_file():
        mods = dmm_mods_folder(dmm).resolve()
    if mods and run.is_relative_to(mods):
        raise ValueError("Keep the verification report and backups outside DMM's mods folder.")
    run.mkdir(parents=True, exist_ok=False)
    print(f"Verification folder: {run}", flush=True)
    (run / "logs").mkdir()
    (run / "assets").mkdir()
    report = {"id": secrets.token_hex(3), "started": datetime.now().astimezone().isoformat(),
              "build": stamp, "status": "checking", "before": backup(game, dmm, run),
              "results": {}, "packages": []}
    write_report(run, report)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8",
               CDMW_GAME_ROOT=str(game))
    if args.blender:
        env["CDMW_TEST_BLENDER_EXE"] = str(args.blender.resolve())
    try:
        if args.checks:
            report["checks"] = check_suites(run, env)
        for case in selected:
            log = run / "logs" / (case + ".log")
            folder = run / "assets" / case
            folder.mkdir()
            command = [sys.executable, "-m", "scripts.mesh_verification", "_case", case,
                       "--game", str(game), "--output", str(folder)]
            if case == "blender":
                command.extend(["--blender", str(args.blender.resolve())])
            try:
                run_logged(command, log, env, 900)
                data = json.loads(log.with_suffix(".json").read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not data:
                    raise ValueError("No metrics returned.")
                report["results"][case] = data
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                report["results"][case] = {"error": str(exc)}
            write_report(run, report)
        if any("error" in data for data in report["results"].values()):
            raise RuntimeError("One or more asset checks failed. No packages staged.")
        if any(result != "passed" for result in report.get("checks", {}).values()):
            raise RuntimeError("A regression suite failed. No packages staged.")
        if installed_build(game) != stamp:
            raise RuntimeError("The installed build changed during generation.")
        packages = build_packages(game, run, plans, report["id"])
        report.update(packages=packages, status="verified")
        write_report(run, report)
        if args.stage:
            if staging_folder(dmm, game) != mods:
                raise RuntimeError("The DMM mods folder changed during generation.")
            stage(run, packages, mods)
            report.update(status="staged", staged_in=str(mods))
    except BaseException as exc:
        report.update(status="failed", error=str(exc) or type(exc).__name__)
        raise
    finally:
        write_report(run, report)
    for package in packages:
        print(f"{report['status']}: {package['title']}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("build", "collect", "_case"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--game", type=Path, help="Defaults to DMM's configured game.")
        cmd.add_argument("--dmm", type=Path, help="DMM install directory, detected when omitted.")
        if name == "collect":
            cmd.add_argument("--run", type=Path, required=True, action="append",
                             help="Run folder. Repeat to automatically match a mounted revision.")
            cmd.add_argument("--note", default="")
            cmd.add_argument("--capture", type=Path)
        else:
            cmd.add_argument("--blender", type=Path, default=os.getenv("CDMW_TEST_BLENDER_EXE") or shutil.which("blender"))
            cmd.add_argument("--output", type=Path, required=True, help="New run directory outside the game.")
            if name == "_case":
                cmd.add_argument("case", choices=CASES)
            else:
                cmd.add_argument("--checks", action="store_true", help="Run the Python and Rust regression suites first.")
                cmd.add_argument("--stage", action="store_true", help="Copy verified packages into DMM without mounting.")
                mode = cmd.add_mutually_exclusive_group()
                mode.add_argument("--case", choices=CASES, action="append", help="Build one standalone package per named case.")
                mode.add_argument("--belts-only", action="store_true",
                                  help="Build separate brown and pink belt packages without hair or trousers.")
    args = parser.parse_args()
    dmm = args.dmm.resolve() if args.dmm else find_dmm()
    game = args.game or configured_game(dmm)
    if not game:
        parser.error("Provide --game or configure DMM first.")
    game = game.resolve()
    add_game_root(game)
    if args.action == "_case":
        result = worker(args.case, game, args.output, args.blender)
        target = args.output.parent.parent / "logs" / (args.case + ".json")
        check_writable(target)
        with target.open("x", encoding="utf-8") as file:
            json.dump(result, file, indent=2, allow_nan=False)
        return 0
    if args.action == "collect":
        run = select_run(args.run, game)
        result = collect(run, game, dmm, args.note, args.capture)
        print(json.dumps(result, indent=2))
        if result.get("trial"):
            write_report(run, json.loads((run / "report.json").read_text(encoding="utf-8")), markdown_only=True)
        return 0
    return build(args, game, dmm)
