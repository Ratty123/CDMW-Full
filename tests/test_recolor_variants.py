from __future__ import annotations

import dataclasses
import json
import struct
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

import cdmw.core.recolor_variants as recolor_variants_module
from cdmw.core.recolor_variants import (
    RecolorVariantOutputProfile,
    RecolorVariantRule,
    RecolorVariantTemplate,
    analyze_recolor_variant_package,
    build_recolor_variant_outputs,
    default_recolor_output_profiles,
    default_recolor_variant_templates,
    export_recolor_variant_templates,
    import_recolor_variant_templates,
    preview_recolor_variant_target_image,
    recolor_export_options_for_manager,
    save_recolor_variant_templates,
)
from cdmw.models import RunCancelled


def _dds(width: int = 4, height: int = 4, *, mips: int = 3, fourcc: bytes = b"DXT1") -> bytes:
    header = bytearray(124)
    struct.pack_into("<I", header, 0, 124)
    struct.pack_into("<I", header, 4, 0x0002100F)
    struct.pack_into("<I", header, 8, height)
    struct.pack_into("<I", header, 12, width)
    struct.pack_into("<I", header, 24, mips)
    struct.pack_into("<I", header, 72, 32)
    struct.pack_into("<I", header, 76, 0x4)
    header[80:84] = fourcc
    return b"DDS " + bytes(header) + b"\x00" * 64


def _sidecar() -> str:
    return """
<SkinnedMeshMaterialWrapper _subMeshName="Blade">
  <Material _materialName="SkinnedMeshStandard_Ver2">
    <Vector Name="_parameters">
      <MaterialParameterTexture StringItemID="_overlayColorTexture" _name="_overlayColorTexture" Index="0">
        <ResourceReferencePath_ITexture Name="_value" _path="character/texture/blade_basecolor.dds"/>
      </MaterialParameterTexture>
      <MaterialParameterTexture StringItemID="_normalTexture" _name="_normalTexture" Index="1">
        <ResourceReferencePath_ITexture Name="_value" _path="character/texture/blade_n.dds"/>
      </MaterialParameterTexture>
      <MaterialParameterTexture StringItemID="_colorBlendingMaskTexture" _name="_colorBlendingMaskTexture" Index="2">
        <ResourceReferencePath_ITexture Name="_value" _path="character/texture/blade_ma.dds"/>
      </MaterialParameterTexture>
      <MaterialParameterColor StringItemID="_tintColorR" _name="_tintColorR" Value="#112233ff"/>
    </Vector>
  </Material>
</SkinnedMeshMaterialWrapper>
"""


def _write_mod(root: Path) -> Path:
    mod_root = root / "SourceMod"
    files = mod_root / "files"
    sidecar = files / "character" / "modelproperty" / "weapon.pac_xml"
    model = files / "character" / "model" / "weapon.pac"
    texture_dir = files / "character" / "texture"
    texture_dir.mkdir(parents=True)
    sidecar.parent.mkdir(parents=True)
    model.parent.mkdir(parents=True)
    (mod_root / "manifest.json").write_text(
        json.dumps({"title": "Source Mod", "version": "1.0", "author": "Tester"}),
        encoding="utf-8",
    )
    (mod_root / "modinfo.json").write_text(json.dumps({"name": "Source Mod"}), encoding="utf-8")
    model.write_bytes(b"PAC")
    sidecar.write_text(_sidecar(), encoding="utf-8")
    (texture_dir / "blade_basecolor.dds").write_bytes(_dds(fourcc=b"DXT1"))
    (texture_dir / "blade_n.dds").write_bytes(_dds(fourcc=b"BC5U"))
    (texture_dir / "blade_ma.dds").write_bytes(_dds(fourcc=b"DXT1"))
    return mod_root


def _fake_preview_png(path: Path, color: tuple[int, int, int, int] = (128, 128, 128, 255)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (4, 4), color).save(path)
    return path


class RecolorVariantTests(unittest.TestCase):
    def test_analysis_honors_pre_cancelled_request(self) -> None:
        stop_event = threading.Event()
        stop_event.set()
        with tempfile.TemporaryDirectory() as temp_dir:
            source = _write_mod(Path(temp_dir))
            with self.assertRaises(RunCancelled):
                analyze_recolor_variant_package(source, stop_event=stop_event)

    def test_analysis_detects_safe_basecolor_and_locks_technical_maps(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = _write_mod(Path(temp_dir))

            analysis = analyze_recolor_variant_package(source)

            by_path = {target.game_path: target for target in analysis.targets if target.target_kind == "texture_slot"}
            self.assertTrue(by_path["character/texture/blade_basecolor.dds"].editable)
            self.assertFalse(by_path["character/texture/blade_n.dds"].editable)
            self.assertIn("not a visible color slot", by_path["character/texture/blade_n.dds"].locked_reason)
            self.assertFalse(by_path["character/texture/blade_ma.dds"].editable)
            self.assertEqual("BC1_UNORM", by_path["character/texture/blade_basecolor.dds"].dds_format)
            self.assertTrue(any(target.target_kind == "material_color" and target.parameter_name == "_tintColorR" for target in analysis.targets))

    def test_selected_texture_preview_renders_before_after_pngs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = _write_mod(root)
            analysis = analyze_recolor_variant_package(source)
            target = next(target for target in analysis.targets if target.game_path == "character/texture/blade_basecolor.dds")
            original_source_bytes = (source / "files" / "character" / "texture" / "blade_basecolor.dds").read_bytes()

            def _fake_display_preview(_dds_path: Path, **_kwargs: object) -> Path:
                return _fake_preview_png(root / "display_preview.png")

            with mock.patch("cdmw.core.recolor_variants.ensure_dds_display_preview_png", side_effect=_fake_display_preview):
                result = preview_recolor_variant_target_image(
                    analysis,
                    default_recolor_variant_templates()[0],
                    target.target_id,
                )

            self.assertEqual(target.target_id, result.target_id)
            self.assertTrue(result.source_png.is_file())
            self.assertTrue(result.preview_png.is_file())
            self.assertEqual(original_source_bytes, (source / "files" / "character" / "texture" / "blade_basecolor.dds").read_bytes())

    def test_selected_texture_preview_refuses_locked_technical_map(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = _write_mod(Path(temp_dir))
            analysis = analyze_recolor_variant_package(source)
            target = next(target for target in analysis.targets if target.game_path == "character/texture/blade_n.dds")

            with self.assertRaises(ValueError):
                preview_recolor_variant_target_image(
                    analysis,
                    default_recolor_variant_templates()[0],
                    target.target_id,
                )

    def test_build_writes_multiple_outputs_and_never_overwrites_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = _write_mod(root)
            source_base = source / "files" / "character" / "texture" / "blade_basecolor.dds"
            original_source_bytes = source_base.read_bytes()
            analysis = analyze_recolor_variant_package(source)
            profiles = (
                RecolorVariantOutputProfile(
                    profile_id="dmm",
                    label="Definitive Mod Manager",
                    enabled=True,
                    package_title_suffix="v1.2",
                    export_options=dataclasses.replace(recolor_export_options_for_manager("dmm"), create_zip=True),
                ),
                RecolorVariantOutputProfile(
                    profile_id="cdumm",
                    label="CDUMM",
                    enabled=True,
                    package_title_suffix="CDUMM v1.2",
                    export_options=dataclasses.replace(recolor_export_options_for_manager("cdumm"), create_zip=True),
                ),
            )

            def _fake_recolor(dds_path: Path, *_args: object, **_kwargs: object) -> None:
                dds_path.write_bytes(b"RECOLORED")

            with mock.patch("cdmw.core.recolor_variants._apply_texture_rule_to_dds", side_effect=_fake_recolor):
                result = build_recolor_variant_outputs(
                    analysis,
                    default_recolor_variant_templates()[0],
                    root / "out",
                    profiles,
                    overwrite_existing=True,
                )

            self.assertTrue(result.succeeded)
            self.assertEqual(original_source_bytes, source_base.read_bytes())
            self.assertEqual(2, len(result.output_roots))
            dmm_root = next(path for path in result.output_roots if not path.name.endswith("_cdumm"))
            cdumm_root = next(path for path in result.output_roots if path.name.endswith("_cdumm"))
            self.assertEqual(b"RECOLORED", (dmm_root / "character" / "texture" / "blade_basecolor.dds").read_bytes())
            self.assertNotEqual(b"RECOLORED", (dmm_root / "character" / "texture" / "blade_n.dds").read_bytes())
            self.assertTrue((cdumm_root / "modinfo.json").exists())
            self.assertTrue((cdumm_root / "manifest.json").exists())
            for output_root in result.output_roots:
                self.assertIn("v1.2", output_root.name)
                with zipfile.ZipFile(output_root.with_name(output_root.name + ".zip")) as archive:
                    textures = [name for name in archive.namelist() if name.endswith("blade_basecolor.dds")]
                    self.assertEqual(1, len(textures))
                    self.assertEqual(b"RECOLORED", archive.read(textures[0]))

    def test_overwrite_failure_and_cancellation_preserve_previous_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = _write_mod(root)
            analysis = analyze_recolor_variant_package(source)
            profiles = (
                RecolorVariantOutputProfile(
                    profile_id="dmm",
                    label="Definitive Mod Manager",
                    enabled=True,
                    export_options=recolor_export_options_for_manager("dmm"),
                ),
            )

            def _fake_recolor(dds_path: Path, *_args: object, **_kwargs: object) -> None:
                dds_path.write_bytes(b"RECOLORED")

            with mock.patch("cdmw.core.recolor_variants._apply_texture_rule_to_dds", side_effect=_fake_recolor):
                initial = build_recolor_variant_outputs(
                    analysis,
                    default_recolor_variant_templates()[0],
                    root / "out",
                    profiles,
                    overwrite_existing=True,
                )
            output_root = initial.output_roots[0]
            marker = output_root / "keep.txt"
            marker.write_text("previous", encoding="utf-8")

            with (
                mock.patch("cdmw.core.recolor_variants._apply_texture_rule_to_dds", side_effect=_fake_recolor),
                mock.patch("cdmw.core.recolor_variants.write_mod_package_manifest", side_effect=RuntimeError("write failed")),
                self.assertRaisesRegex(RuntimeError, "write failed"),
            ):
                build_recolor_variant_outputs(
                    analysis,
                    default_recolor_variant_templates()[0],
                    root / "out",
                    profiles,
                    overwrite_existing=True,
                )
            self.assertEqual("previous", marker.read_text(encoding="utf-8"))

            stop_event = threading.Event()
            real_manifest_writer = recolor_variants_module.write_mod_package_manifest

            def _write_then_cancel(*args: object, **kwargs: object) -> Path:
                result = real_manifest_writer(*args, **kwargs)  # type: ignore[arg-type]
                stop_event.set()
                return result

            with (
                mock.patch("cdmw.core.recolor_variants._apply_texture_rule_to_dds", side_effect=_fake_recolor),
                mock.patch("cdmw.core.recolor_variants.write_mod_package_manifest", side_effect=_write_then_cancel),
                self.assertRaises(RunCancelled),
            ):
                build_recolor_variant_outputs(
                    analysis,
                    default_recolor_variant_templates()[0],
                    root / "out",
                    profiles,
                    overwrite_existing=True,
                    stop_event=stop_event,
                )

            self.assertEqual("previous", marker.read_text(encoding="utf-8"))
            self.assertFalse(any(output_root.parent.glob("cdmw-recolor-stage-*")))
            self.assertFalse(any(output_root.parent.glob("cdmw-recolor-backup-*")))

    def test_zip_source_analysis_and_build_preserve_payload_layout(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = _write_mod(root)
            zip_path = root / "source.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                for path in source.rglob("*"):
                    if path.is_file():
                        archive.write(path, path.relative_to(source).as_posix())

            analysis = analyze_recolor_variant_package(zip_path)
            base_target = next(target for target in analysis.targets if target.game_path == "character/texture/blade_basecolor.dds")
            self.assertTrue(base_target.editable)
            self.assertEqual(4, base_target.width)
            self.assertEqual(4, base_target.height)
            self.assertEqual(3, base_target.mip_count)

            def _fake_recolor(dds_path: Path, *_args: object, **_kwargs: object) -> None:
                dds_path.write_bytes(b"RECOLORED")

            with mock.patch("cdmw.core.recolor_variants._apply_texture_rule_to_dds", side_effect=_fake_recolor):
                result = build_recolor_variant_outputs(
                    analysis,
                    default_recolor_variant_templates()[0],
                    root / "out",
                    (
                        RecolorVariantOutputProfile(
                            profile_id="dmm",
                            label="Definitive Mod Manager",
                            enabled=True,
                            export_options=recolor_export_options_for_manager("dmm"),
                        ),
                    ),
                    overwrite_existing=True,
                )

            self.assertTrue(result.succeeded, result.errors)
            self.assertEqual(b"RECOLORED", (result.output_roots[0] / "character" / "texture" / "blade_basecolor.dds").read_bytes())
            with zipfile.ZipFile(zip_path) as archive:
                self.assertNotEqual(b"RECOLORED", archive.read("files/character/texture/blade_basecolor.dds"))

    def test_zip_source_preview_extracts_to_temp_without_mutating_zip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = _write_mod(root)
            zip_path = root / "source.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                for path in source.rglob("*"):
                    if path.is_file():
                        archive.write(path, path.relative_to(source).as_posix())
            with zipfile.ZipFile(zip_path) as archive:
                original_zip_bytes = archive.read("files/character/texture/blade_basecolor.dds")

            analysis = analyze_recolor_variant_package(zip_path)
            target = next(target for target in analysis.targets if target.game_path == "character/texture/blade_basecolor.dds")

            def _fake_display_preview(_dds_path: Path, **_kwargs: object) -> Path:
                return _fake_preview_png(root / "zip_display_preview.png")

            with mock.patch("cdmw.core.recolor_variants.ensure_dds_display_preview_png", side_effect=_fake_display_preview):
                result = preview_recolor_variant_target_image(
                    analysis,
                    default_recolor_variant_templates()[0],
                    target.target_id,
                )

            self.assertTrue(result.source_dds_path.is_file())
            self.assertNotEqual(zip_path, result.source_dds_path)
            with zipfile.ZipFile(zip_path) as archive:
                self.assertEqual(original_zip_bytes, archive.read("files/character/texture/blade_basecolor.dds"))

    def test_material_color_template_updates_sidecar_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = _write_mod(root)
            analysis = analyze_recolor_variant_package(source)
            template = RecolorVariantTemplate(
                template_id="material",
                name="Material Color",
                rules=(
                    RecolorVariantRule(
                        target_kind="material_color",
                        parameter_name="_tintColorR",
                        operation="set_color",
                        target_color="#aabbcc",
                    ),
                ),
            )
            profiles = (
                RecolorVariantOutputProfile(
                    profile_id="dmm",
                    label="Definitive Mod Manager",
                    enabled=True,
                    export_options=recolor_export_options_for_manager("dmm"),
                ),
            )

            result = build_recolor_variant_outputs(
                analysis,
                template,
                root / "out",
                profiles,
                overwrite_existing=True,
            )

            self.assertTrue(result.succeeded, result.errors)
            output_sidecar = result.output_roots[0] / "character" / "modelproperty" / "weapon.pac_xml"
            self.assertIn('Value="#aabbccff"', output_sidecar.read_text(encoding="utf-8"))

    def test_material_colors_in_long_armor_sidecar_paths_keep_distinct_targets(self) -> None:
        # Armour sidecar paths run past the 96-character id limit; ids must
        # still tell every colour apart or the build changes none of them.
        relative = "character/modelproperty/1_pc/1_phm/armor/9_upperbody/cd_phm_00_ub_00_0374.pac_xml"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mod_root = root / "LongMod"
            sidecar = mod_root.joinpath(*relative.split("/"))
            sidecar.parent.mkdir(parents=True)
            source_text = """﻿<SkinnedMeshMaterialWrapper _subMeshName="Body">
  <Material _materialName="SkinnedMeshStandard_Ver2">
    <Vector Name="_parameters">
      <MaterialParameterColor StringItemID="_tintColorR" _name="_tintColorR" _value="#857751ff" Index="11"/>
      <MaterialParameterColor StringItemID="_tintColorG" _name="_tintColorG" _value="#705747ff" Index="12"/>
      <MaterialParameterColor StringItemID="_scratchTintColorR" _name="_scratchTintColorR" _value="#ffffff00" Index="13"/>
    </Vector>
  </Material>
</SkinnedMeshMaterialWrapper>
""".replace("\n", "\r\n")
            sidecar.write_bytes(source_text.encode("utf-8"))
            analysis = analyze_recolor_variant_package(mod_root)
            material_targets = [target for target in analysis.targets if target.target_kind == "material_color"]
            self.assertEqual(3, len(material_targets))
            self.assertEqual(3, len({target.target_id for target in material_targets}))
            self.assertTrue(all(len(target.target_id) <= 96 for target in material_targets))

            template = RecolorVariantTemplate(
                template_id="tint",
                name="Tint",
                rules=(RecolorVariantRule(target_kind="material_color", parameter_name="_tintColorR", target_color="#7a1c1c"),),
            )
            result = build_recolor_variant_outputs(
                analysis,
                template,
                root / "out",
                default_recolor_output_profiles(),
                overwrite_existing=True,
            )

            self.assertTrue(result.succeeded, result.errors)
            self.assertEqual((f"{relative}:_tintColorR",), result.changed_material_paths)
            output_bytes = result.output_roots[0].joinpath(*relative.split("/")).read_bytes()
            expected = source_text.replace('_value="#857751ff"', '_value="#7A1C1Cff"').encode("utf-8")
            self.assertEqual(expected.lower(), output_bytes.lower())

    def test_global_templates_import_export_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            template = RecolorVariantTemplate(
                template_id="shared",
                name="Shared Template",
                rules=(RecolorVariantRule(target_color="#123456"),),
            )
            save_recolor_variant_templates(root, (template,))
            exported = export_recolor_variant_templates(root, root / "exported.json")

            imported_root = root / "other_workspace"
            imported = import_recolor_variant_templates(imported_root, exported, merge=False)

            self.assertEqual(("shared",), tuple(item.template_id for item in imported))
            self.assertTrue((imported_root / "recolor_variant_templates.json").exists())

    def test_template_import_honors_false_boolean_strings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "templates.json"
            source.write_text(
                json.dumps(
                    {
                        "templates": [
                            {
                                "template_id": "bools",
                                "name": "Bool Test",
                                "rules": [
                                    {
                                        "enabled": "false",
                                        "preserve_luminance": "false",
                                    }
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            imported = import_recolor_variant_templates(root / "workspace", source, merge=False)

            self.assertFalse(imported[0].rules[0].enabled)
            self.assertFalse(imported[0].rules[0].preserve_luminance)

    def test_recolor_variants_ui_is_registered(self) -> None:
        main_source = (
            Path("cdmw/ui/shell/app_window.py").read_text(encoding="utf-8")
            + "\n"
            + Path("cdmw/ui/shell/tool_tabs.py").read_text(encoding="utf-8")
            + "\n"
            + Path("cdmw/ui/texture_workflow/editor_bridge.py").read_text(encoding="utf-8")
        )
        tab_source = Path("cdmw/ui/recolor_variants_tab.py").read_text(encoding="utf-8")
        editor_source = (
            Path("cdmw/ui/texture_editor_tab.py").read_text(encoding="utf-8")
            + "\n"
            + Path("cdmw/ui/texture_workflow/editor_tool_coordination.py").read_text(encoding="utf-8")
        )

        self.assertIn("from cdmw.ui.recolor_variants_tab import RecolorVariantsTab", main_source)
        self.assertIn("self.recolor_variants_tab = self._add_lazy_shell_tool(", main_source)
        self.assertIn(
            '"Texture Recolor",\n            "recolor_variants",',
            main_source,
        )
        self.assertIn('self._register_detachable_tool("textures"', main_source)
        self.assertIn("open_recolor_target_in_editor_requested.connect", main_source)
        self.assertIn("def _open_recolor_variant_target_in_texture_editor", main_source)
        self.assertIn('self.targets_tree.setObjectName("RecolorVariantTargetsTree")', tab_source)
        self.assertIn("controls_layout.addWidget(self.summary_label)", tab_source)
        self.assertNotIn("main_layout.addWidget(self.summary_label)", tab_source)
        self.assertIn('self.preview_summary_label.setObjectName("RecolorVariantPreviewSummary")', tab_source)
        self.assertIn('self.outputs_tree.setObjectName("RecolorVariantOutputsTree")', tab_source)
        self.assertIn('self.preview_source_image_label.setObjectName("RecolorVariantBeforePreview")', tab_source)
        self.assertIn('self.preview_result_image_label.setObjectName("RecolorVariantAfterPreview")', tab_source)
        self.assertIn('QPushButton("Refresh Preview")', tab_source)
        self.assertIn('QPushButton("Open In Editor")', tab_source)
        self.assertIn("def _build_results_section", tab_source)
        self.assertIn("self.splitter.setStretchFactor(2, 0)", tab_source)
        self.assertIn("class _RecolorPreviewLabel", tab_source)
        self.assertIn("QColorDialog.getColor", tab_source)
        self.assertIn('button.setObjectName("RecolorVariantColorPickerButton")', tab_source)
        self.assertIn("self.tolerance_slider = QSlider(Qt.Horizontal)", tab_source)
        self.assertIn("self.strength_slider = QSlider(Qt.Horizontal)", tab_source)
        self.assertIn('CollapsibleSection("Advanced Template Filters", expanded=False)', tab_source)
        self.assertIn('CollapsibleSection("Manager outputs", expanded=False)', tab_source)
        self.assertIn('section.header_widget.setVisible(False)', tab_source)
        self.assertIn('QLabel("Source Mod")', tab_source)
        self.assertIn('QPushButton("Save Template")', tab_source)
        self.assertIn('QPushButton("Review Targets")', tab_source)
        self.assertNotIn('controls_layout.addStretch(1)', tab_source)
        self.assertIn("preview_recolor_variant_target_image", tab_source)
        self.assertIn("open_recolor_target_in_editor_requested", tab_source)
        self.assertIn("Source Mod will not be modified in place", tab_source)
        self.assertIn('QPushButton("Import Template...")', tab_source)
        self.assertIn('QPushButton("Export Template...")', tab_source)
        self.assertIn('self.overwrite_checkbox.setObjectName("RecolorVariantNoInPlaceOverwrite")', tab_source)
        self.assertIn("def set_recolor_tool_settings", editor_source)

    def test_manager_outputs_offer_dmm_and_saved_cdumm_choice_falls_back(self) -> None:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication

        from cdmw.ui.recolor_variants_tab import RecolorVariantsTab

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = QSettings(str(Path(temp_dir) / "settings.ini"), QSettings.Format.IniFormat)
            settings.setValue("recolor_variants/profile_dmm", False)
            settings.setValue("recolor_variants/profile_cdumm", True)
            settings.setValue("recolor_variants/profile_field_json", True)
            tab = RecolorVariantsTab(settings=settings, base_dir=Path(temp_dir))
            try:
                self.assertEqual(["dmm"], list(tab.profile_checkboxes))
                self.assertTrue(tab.profile_checkboxes["dmm"].isChecked())
                self.assertEqual(("dmm",), tuple(profile.profile_id for profile in tab._selected_profiles()))
            finally:
                tab.request_shutdown()
                tab.deleteLater()
                app.processEvents()

    def test_analysis_and_build_work_on_loose_dds_only_mod_folder_and_zip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mod_root = root / "LooseDdsMod"
            tex_dir = mod_root / "0009" / "character" / "texture"
            tex_dir.mkdir(parents=True)
            (mod_root / "manifest.json").write_text(
                json.dumps({"title": "Loose DDS Mod", "version": "1.0", "author": "Tester"}),
                encoding="utf-8",
            )
            base_bytes = _dds(fourcc=b"DXT1")
            normal_bytes = _dds(fourcc=b"BC5U")
            mask_bytes = _dds(fourcc=b"DXT1")
            (tex_dir / "blade_basecolor.dds").write_bytes(base_bytes)
            (tex_dir / "blade_n.dds").write_bytes(normal_bytes)
            (tex_dir / "blade_ma.dds").write_bytes(mask_bytes)

            zip_path = root / "LooseDdsMod.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                for file in mod_root.rglob("*"):
                    if file.is_file():
                        archive.write(file, file.relative_to(mod_root).as_posix())

            for source in (mod_root, zip_path):
                analysis = analyze_recolor_variant_package(source)
                by_path = {target.game_path: target for target in analysis.targets}
                self.assertIn("character/texture/blade_basecolor.dds", by_path)
                self.assertTrue(by_path["character/texture/blade_basecolor.dds"].editable)
                self.assertEqual("base", by_path["character/texture/blade_basecolor.dds"].slot_kind)
                self.assertFalse(by_path["character/texture/blade_n.dds"].editable)
                self.assertFalse(by_path["character/texture/blade_ma.dds"].editable)

            folder_analysis = analyze_recolor_variant_package(mod_root)
            profiles = (
                RecolorVariantOutputProfile(
                    profile_id="dmm",
                    label="Definitive Mod Manager",
                    enabled=True,
                    export_options=recolor_export_options_for_manager("dmm"),
                ),
            )

            def _fake_recolor(dds_path: Path, *_args: object, **_kwargs: object) -> None:
                dds_path.write_bytes(b"RECOLORED_LOOSE")

            with mock.patch("cdmw.core.recolor_variants._apply_texture_rule_to_dds", side_effect=_fake_recolor):
                result = build_recolor_variant_outputs(
                    folder_analysis,
                    default_recolor_variant_templates()[0],
                    root / "out",
                    profiles,
                    overwrite_existing=True,
                )

            self.assertTrue(result.succeeded)
            self.assertEqual(base_bytes, (tex_dir / "blade_basecolor.dds").read_bytes())
            out_root = result.output_roots[0]
            self.assertEqual(b"RECOLORED_LOOSE", (out_root / "character" / "texture" / "blade_basecolor.dds").read_bytes())
            self.assertEqual(normal_bytes, (out_root / "character" / "texture" / "blade_n.dds").read_bytes())
            self.assertEqual(mask_bytes, (out_root / "character" / "texture" / "blade_ma.dds").read_bytes())
            self.assertTrue((out_root / "modinfo.json").is_file())
            self.assertTrue((out_root / "README.txt").is_file())
            self.assertFalse((out_root / "manifest.json").exists())

            zip_analysis = analyze_recolor_variant_package(zip_path)
            with mock.patch("cdmw.core.recolor_variants._apply_texture_rule_to_dds", side_effect=_fake_recolor):
                zip_result = build_recolor_variant_outputs(
                    zip_analysis,
                    default_recolor_variant_templates()[0],
                    root / "out_zip",
                    profiles,
                    overwrite_existing=True,
                )
            self.assertTrue(zip_result.succeeded)
            self.assertEqual(
                b"RECOLORED_LOOSE",
                (zip_result.output_roots[0] / "character" / "texture" / "blade_basecolor.dds").read_bytes(),
            )
            self.assertTrue((zip_result.output_roots[0] / "modinfo.json").is_file())


if __name__ == "__main__":
    unittest.main()
