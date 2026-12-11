"""Fixture-only tests. No game files, DMM installation or window required."""
import json
import os
from pathlib import Path
import sys

import pytest

from cdmw.core.archive_overlay import OverlayFile, build_overlay_archive
from scripts.mesh_verification import blender_profile
from scripts.mesh_verification.runner import evidence_links, main, selected_plans, staging_folder, write_report
from scripts.mesh_verification.evidence import backup, collect, fresh_log, requests, select_run
from scripts.mesh_verification.publish import publish_folder
from scripts.mesh_verification.packages import (
    CASES, PLANS, build_packages, group_files, inventory, read_back, sha, stage,
)

PAC = "character/model/test.pac"
TITLE = "CDMW Verify A test"


def write(path: Path, data: bytes = b"asset") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_default_trials_do_not_mix_edits_of_the_same_tunic():
    assert selected_plans(None) == PLANS
    assert len(set(CASES)) == len(CASES)
    assert {name for plan in PLANS for name in plan.cases} == {"refit", "shader", "blender", "cloth", "jiggle"}
    for plan in PLANS:
        assert len(set(plan.cases) & {"refit", "blender", "jiggle"}) <= 1
    assert [plan.cases for plan in selected_plans(["refit", "refit", "existing"])] == [("refit",), ("existing",)]
    assert [plan.cases for plan in selected_plans(None, belts_only=True)] == [
        ("blender",), ("refit", "shader")]


@pytest.mark.parametrize("case", ["hair", "hair-ponytail", "hair-cropped", "hair-long"])
def test_retired_cases_are_not_build_options(tmp_path, monkeypatch, capsys, case):
    with pytest.raises(ValueError, match="Unknown verification case"):
        selected_plans([case])
    for command in (["build", "--case", case], ["_case", case]):
        monkeypatch.setattr(sys, "argv", ["verify", *command, "--output", str(tmp_path / "out")])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2 and "invalid choice" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_staging_requires_the_same_installation_and_honors_relative_paths(tmp_path):
    dmm = tmp_path / "DMM"
    write(dmm / "DMM.exe")
    (dmm / "library").mkdir()
    game = tmp_path / "game"
    with pytest.raises(ValueError, match="configured"):
        staging_folder(dmm, game)
    write(dmm / "config.json", b'{"gamePath":"../game","modsPath":"library"}')
    assert staging_folder(dmm, game) == (dmm / "library").resolve()
    with pytest.raises(ValueError, match="configured"):
        staging_folder(dmm, tmp_path / "other_game")


def test_blender_checks_every_resolved_path_before_using_temporary_profile(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    monkeypatch.setenv("BLENDER_USER_CONFIG", str(tmp_path / "real"))

    def fallback(cmd, *, env, **kwargs):
        paths = {key: env["BLENDER_USER_" + key] for key in blender_profile._PATHS}
        assert all(Path(path).is_dir() and Path(path).parent == profile for path in paths.values())
        paths["CONFIG"] = str(tmp_path / "real")
        return blender_profile.subprocess.CompletedProcess(cmd, 0, stdout="CDMW_PROFILE=" + json.dumps(paths))

    monkeypatch.setattr(blender_profile.subprocess, "run", fallback)
    with pytest.raises(RuntimeError, match="isolate config"):
        blender_profile.isolated_environment("blender", profile)
    assert not (tmp_path / "real").exists()
    with pytest.raises(FileExistsError):
        blender_profile.isolated_environment("blender", profile)


def test_report_distinguishes_local_output_from_staged_and_exposes_overlaps(tmp_path):
    report = {"id": "test", "status": "verified", "packages": [], "results": {
        "refit": {"static_lod0_crossing_pairs": {
            "before": {"outfit_body": 20, "belts_tunic": 7, "belt_belt": 3},
            "after": {"outfit_body": 0, "belts_tunic": 5, "belt_belt": 2}}},
        "hair": {"error": "did not reload"},
    }}
    write_report(tmp_path, report)
    page = tmp_path / "REPORT.md"
    text = page.read_text(encoding="utf-8")
    assert "belt/tunic crossings 7 → 5" in text
    assert "did not reload" in text and "Mount Mods" not in text
    report["status"] = "staged"
    write_report(tmp_path, report)
    assert "Mount Mods" in page.read_text(encoding="utf-8")


def test_conflicting_game_paths_are_rejected_even_across_source_groups(tmp_path):
    write(tmp_path / "blender/0009" / PAC)
    write(tmp_path / "refit/0010" / PAC.upper())
    with pytest.raises(ValueError, match="Conflicting"):
        group_files(tmp_path, ("blender", "refit"))


@pytest.mark.parametrize("relative", ["0009/gamedata/a.pac", "character/bad.pac", "0009/character/x.exe"])
def test_unexpected_payloads_are_never_staged(tmp_path, relative):
    write(tmp_path / "existing" / relative)
    with pytest.raises(ValueError, match="Unexpected"):
        group_files(tmp_path, ("existing",))


def test_archive_readback_uses_decoded_content_not_only_file_names(tmp_path):
    data = b"original"
    packed = build_overlay_archive([OverlayFile(PAC, data, len(data))])
    game = tmp_path / "fixture"
    write(game / "0009/0.pamt", packed.pamt_bytes)
    write(game / "0009/0.paz", packed.paz_bytes)
    run = tmp_path / "run"
    file = write(run / "assets/refit/0009" / PAC, data)
    with pytest.raises(ValueError, match="No effective"):
        build_packages(game, run, selected_plans(["refit"]), "test")
    file.write_bytes(b"edited")
    package, = build_packages(game, run, selected_plans(["refit"]), "test")
    folder = run / "packages" / package["title"]
    assert package["files"][PAC]["original"] == sha(data)
    read_back(folder, {PAC: sha(b"edited")})
    with pytest.raises(ValueError, match="do not match"):
        read_back(folder, {PAC: sha(b"another file")})


def staging_fixture(root):
    mods = root / "DMM/mods"
    mods.mkdir(parents=True)
    items = []
    for name in (TITLE, "CDMW Verify B test"):
        local = root / "packages" / name
        write(local / "0036/0.pamt")
        items.append({"title": name, "inventory": inventory(local)})
    return mods, items


def test_stage_verifies_and_never_merges_with_an_existing_dmm_folder(tmp_path):
    mods, packages = staging_fixture(tmp_path)
    keep = write(mods / "my own mod" / "keep")
    stage(tmp_path, packages, mods)
    assert inventory(mods / TITLE) == packages[0]["inventory"]
    with pytest.raises(FileExistsError):
        stage(tmp_path, packages, mods)
    assert keep.read_bytes() == b"asset"


def test_changed_source_leaves_dmm_untouched(tmp_path):
    mods, packages = staging_fixture(tmp_path)
    write(tmp_path / "packages" / packages[1]["title"] / "extra")
    with pytest.raises(ValueError, match="changed"):
        stage(tmp_path, packages, mods)
    assert not list(mods.iterdir())


def test_locked_folder_retries_only_if_destination_is_still_empty(tmp_path, monkeypatch):
    source = tmp_path / "source"
    destination = tmp_path / "target"
    write(source / "keep")
    rename = Path.rename
    attempts = []

    def lock_once(self, target):
        attempts.append(target)
        if len(attempts) == 1:
            error = PermissionError("locked")
            error.winerror = 5
            raise error
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", lock_once)
    publish_folder(source, destination)
    assert len(attempts) == 2 and (destination / "keep").is_file()
    write(source / "new")
    with pytest.raises(FileExistsError):
        publish_folder(source, destination)
    assert (source / "new").exists() and len(attempts) == 2


def test_second_publish_failure_rolls_back_first(tmp_path, monkeypatch):
    mods, packages = staging_fixture(tmp_path)
    rename = Path.rename

    def fail_second(self, target):
        if target == mods / packages[1]["title"]:
            raise OSError("second folder busy")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_second)
    with pytest.raises(OSError, match="busy"):
        stage(tmp_path, packages, mods)
    assert not list(mods.iterdir())


def test_log_must_be_fresh_and_contain_actual_runtime_requests(tmp_path):
    manifest = write(tmp_path / "manifest.tsv")
    log = write(tmp_path / "DmmRuntime.log",
                b"[0] DmmRuntime 1\n[1] serving: yes\n[2] serve CHARACTER/model/test.pac\r\n"
                b"[3] serve character/model/test.pac\n[4] 25 file(s) to serve\n")
    os.utime(log, (10, 10))
    assert fresh_log(log, manifest, None) is None
    os.utime(manifest, (9, 9))
    assert fresh_log(log, manifest, sha(log.read_bytes())) is None
    assert requests(fresh_log(log, manifest, None).decode()) == {PAC: 2}


def test_collector_checks_served_bytes_and_distinguishes_control_from_unobserved(tmp_path):
    game, dmm, run = (tmp_path / name for name in ("game", "DMM", "run"))
    write(game / "meta/0.paver", b"v")
    write(game / "bin64/CrimsonDesert.exe", b"sample")
    header = b"dmm-runtime\t1\nbuild\t76\t6\n"
    manifest = write(game / "bin64/dmm/manifest.tsv", header)
    config = write(dmm / "config.json", b'{"activeBrowserMods":["baseline"]}')
    run.mkdir()
    # A retired case remains collectible from its original manifest and hashes.
    report = {"id": "test", "status": "staged", "build": ["76", 6], "before": backup(game, dmm, run),
              "results": {"hair": {"lods": [{"strand_vertices": 2100}]}},
              "packages": [{"title": TITLE, "look_for": "Original description", "cases": ["hair"],
                            "files": {PAC: {"sha256": sha(b"asset"), "case": "hair"}}}]}
    (run / "report.json").write_text(json.dumps(report), encoding="utf-8")
    other = tmp_path / "other"
    write(other / "report.json", json.dumps({**report, "packages": []}).encode())
    assert select_run([run, other], game) == run.resolve()
    assert collect(run, game, dmm)["baseline_selection"]
    config.write_text('{"activeBrowserMods":["test"]}', encoding="utf-8")
    assert not collect(run, game, dmm)["baseline_selection"]
    source = write(dmm / "archive_cache" / TITLE / "0036" / PAC)
    manifest.write_bytes(header + f"file\t{PAC}\t{source}\n".encode())
    assert select_run([other, run], game) == run.resolve()
    (other / "report.json").write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="exactly one"):
        select_run([run, other], game)
    result = collect(run, game, dmm)
    assert result["unobserved"] == [PAC]
    assert not result["fresh_runtime_log"] and result["visual_observation"] is None
    assert "0/1 files requested" in "\n".join(evidence_links(run, report))
    os.utime(manifest, (100, 100))
    write(manifest.parent / "DmmRuntime.log",
          f"[0] DmmRuntime 1\n[1] serving: yes\n[2] serve {PAC}\n".encode())
    image = write(tmp_path / "capture.png")
    assert collect(run, game, dmm, "Front view", image)["file_requests"][PAC] == 1
    lines = "\n".join(evidence_links(run, report))
    assert "0/1 files requested" not in lines and "1/1 files requested" in lines
    assert "Front view" in lines and "game.png" in lines
    saved = (run / "report.json").read_bytes()
    write_report(run, report, markdown_only=True)
    text = (run / "REPORT.md").read_text(encoding="utf-8")
    assert "Original description" in text and "2100 strand vertices" in text and "Front view" in text
    assert (run / "report.json").read_bytes() == saved
    source.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="different bytes"):
        collect(run, game, dmm)
