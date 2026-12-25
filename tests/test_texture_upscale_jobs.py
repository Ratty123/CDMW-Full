"""Upscaling the textures ticked in the Textures list: where the pictures come from and what a mod gets."""

from __future__ import annotations

import dataclasses
import struct
import threading
from pathlib import Path

import pytest
from PIL import Image

from cdmw.core.realesrgan_ncnn import resolve_ncnn_model_dir
from cdmw.core.texture_pipeline.planning import build_texture_processing_plan
from cdmw.core.texture_pipeline.runtime_config import normalize_config
from cdmw.core.upscale_profiles import infer_texture_semantics
from cdmw.domain.textures.profiles import (
    build_default_texture_workflow_profiles,
    build_default_texture_workflow_rules,
)
from cdmw.models import AppConfig, JobResult, RunSummary
from cdmw.services.texture_job_service import (
    TextureJobInput,
    run_texture_job_pipeline,
    staged_texture_originals,
)


def _dds(path: Path, size: int = 8, fourcc: bytes = b"DXT1") -> Path:
    header = bytearray(128)
    header[:4] = b"DDS "
    struct.pack_into("<7I", header, 4, 124, 0x81007, size, size, size * size // 2, 0, 1)
    struct.pack_into("<2I4s", header, 76, 32, 4, fourcc)
    struct.pack_into("<I", header, 108, 0x1000)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(header) + bytes(size * size))
    return path


def _config(tmp_path: Path, **changes) -> AppConfig:
    config = AppConfig(
        original_dds_root=str(tmp_path / "original"), png_root=str(tmp_path / "png"),
        output_root=str(tmp_path / "output"), enable_dds_staging=False, enable_mod_ready_loose_export=False,
        upscale_backend="realesrgan_ncnn", enable_automatic_texture_rules=True,
        workflow_profiles=build_default_texture_workflow_profiles(),
        texture_rules=build_default_texture_workflow_rules(),
    )
    return dataclasses.replace(config, **changes)


@pytest.mark.parametrize(("left_over", "used"), [(None, False), (32, False), (8, True)])
def test_upscaling_starts_from_the_texture_and_never_from_an_upscaled_picture(tmp_path, left_over, used):
    texture = _dds(tmp_path / "in" / "coat.dds")
    config = _config(tmp_path)
    if left_over:
        (tmp_path / "png").mkdir()
        Image.new("RGB", (left_over, left_over)).save(tmp_path / "png" / "coat.png")

    def pipeline(staged, **_callbacks):
        assert staged.enable_dds_staging
        assert (Path(staged.dds_staging_root) / "coat.png").is_file() is used
        assert not (Path(staged.png_root) / "coat.png").exists()
        return RunSummary(total_files=1, converted=1, skipped=0, failed=0)

    run_texture_job_pipeline(config, (TextureJobInput("coat.dds", texture),), pipeline, stop_event=threading.Event())


def test_starter_rules_upscale_colors_and_leave_the_other_maps_alone(tmp_path):
    names = ("coat_0001_00.dds", "coat_0001_o.dds", "coat_0001_m.dds", "coat_0001_ma.dds", "coat_0001_mg.dds",
             "coat_0001_n.dds", "coat_0001_disp.dds")
    inputs = tuple(TextureJobInput(name, _dds(tmp_path / "in" / name)) for name in names)

    with staged_texture_originals(inputs) as originals:
        config = normalize_config(
            _config(tmp_path, original_dds_root=str(originals)), validate_backend_runtime=False
        )
        plan = build_texture_processing_plan(config, sorted(originals.rglob("*.dds")))
        upscaled = {entry.relative_path.name for entry in plan if entry.requires_png_processing}

    assert upscaled == {"coat_0001_00.dds", "coat_0001_o.dds"}
    assert not originals.exists()


def test_a_mod_package_gets_only_the_textures_this_run_changed(tmp_path):
    from cdmw.core.pipeline import _changed_texture_outputs

    config = normalize_config(
        _config(tmp_path, original_dds_root=str(_dds(tmp_path / "original" / "coat.dds").parent)),
        validate_backend_runtime=False,
    )
    rows = []
    for name, png in (("coat.dds", "coat.png"), ("coat_n.dds", ""), ("painted_m.dds", "")):
        _dds(tmp_path / "output" / name)
        rows.append(JobResult(str(config.original_dds_root / name), png, "", 8, 8, 1, 1, "BC1_UNORM", "converted", ""))
    _dds(tmp_path / "output" / "from_an_earlier_run.dds")

    changed = _changed_texture_outputs(config, rows, ["painted_m.dds"])

    assert [path.name for path in changed] == ["coat.dds", "painted_m.dds"]


def test_textures_a_mod_folder_keeps_from_earlier_runs_are_named(tmp_path):
    from cdmw.core.pipeline import _earlier_package_textures

    output, package = tmp_path / "output", tmp_path / "mod"
    made = _dds(output / "0009" / "character" / "texture" / "coat.dds")
    assert _earlier_package_textures(package, output, [made]) == []
    _dds(package / "character" / "texture" / "coat.dds")
    _dds(package / "character" / "texture" / "older.dds")

    assert _earlier_package_textures(package, output, [made]) == ["character/texture/older.dds"]


def test_the_models_beside_the_program_are_used_when_the_set_folder_is_missing(tmp_path):
    program = tmp_path / "tool" / "realesrgan-ncnn-vulkan.exe"
    (program.parent / "models").mkdir(parents=True)
    chosen = tmp_path / "chosen"

    assert resolve_ncnn_model_dir(program, chosen) == program.parent / "models"
    chosen.mkdir()
    assert resolve_ncnn_model_dir(program, chosen) == chosen
    assert resolve_ncnn_model_dir(None, tmp_path / "missing") == tmp_path / "missing"


@pytest.mark.parametrize(("name", "dds_format", "expected"), [
    ("cd_phm_00_cloak_0057_00_01_05.dds", "", "color"),
    ("cd_phm_00_cloak_0057_00_01_05.dds", "BC5_UNORM", "normal"),
    ("cd_phm_00_hel_00_0295_o.dds", "BC1_UNORM", "color"),
    ("m0002_00_wolf_hair_0001_f.dds", "BC5_UNORM", "vector"),
    ("cd_t0000_terrain_r.dds", "BC1_UNORM", "unknown"),
])
def test_the_games_own_texture_names_are_understood(name, dds_format, expected):
    assert infer_texture_semantics(f"character/texture/{name}", original_dds_format=dds_format).texture_type == expected


@pytest.mark.parametrize("chosen", [True, False])
def test_start_asks_for_a_missing_folder_instead_of_failing(tmp_path, monkeypatch, chosen):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QWidget

    from cdmw.ui.texture_workflow.workers import TextureWorkflowWorkerMixin

    _app = QApplication.instance() or QApplication([])
    asked = []

    def answer(box):
        asked.append(box.text())
        next(button for button in box.buttons() if (button.text() == "Choose Folder...") is chosen).click()

    monkeypatch.setattr(QMessageBox, "exec", answer)

    class Page(TextureWorkflowWorkerMixin, QWidget):
        def capture_texture_job_inputs(self):
            return ("coat.dds",)

        def collect_config(self):
            return SimpleNamespace(enable_dds_staging=False, upscale_backend="realesrgan_ncnn")

        def _check_unclassified_files_before_build(self, _config):
            asked.append("started")

    page = Page()
    page.png_root_edit, page.output_root_edit = QLineEdit(), QLineEdit(str(tmp_path / "output"))
    page.shell = SimpleNamespace(
        _background_task_active=lambda: False, _browse_output_root=None,
        _browse_png_root=lambda: page.png_root_edit.setText(str(tmp_path / "png")),
    )
    page.start_build()
    assert asked == ["Choose a folder for the PNG files.", *(["started"] if chosen else [])]
