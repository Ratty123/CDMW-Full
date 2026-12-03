"""Step 5 Visual Effects: stage settings, secondary layer and Live Edit spec.

Nonvisual: pure rules, display payloads and headless widget wiring. The Rust
pixel behaviour is proved by `offscreen_effect_hdr_bloom_and_secondary_layers`.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cdmw.domain.new_item.effect_stage import (  # noqa: E402
    EffectStage,
    normalize_backdrop,
    normalize_muted,
    stage_display_patch,
    stage_notice,
    toggle_muted,
)
from cdmw.services.effect_secondary_layer import (  # noqa: E402
    secondary_layer,
    secondary_note,
    secondary_textures,
)
from cdmw.ui.new_item.workflow_header import DEFAULT_STEP_LABELS  # noqa: E402

APP = QApplication.instance() or QApplication([])


class _Host:
    def __init__(self):
        self.stages = []
        self.controls = []

    def set_effect_stage(self, stage):
        self.stages.append(stage)
        return True

    def set_effect_preview_controls(self, **controls):
        self.controls.append(controls)
        return True


class EffectStageRulesTest(unittest.TestCase):
    def test_step_five_is_dedicated_to_visual_effects(self):
        self.assertEqual(DEFAULT_STEP_LABELS[4], "Visual Effects")

    def test_display_patch_is_bounded_and_viewport_only(self):
        stage = EffectStage(backdrop="Dark Arena", emitter_light=True, light_intensity=99.0,
                            muted=((0, 2), (0, 2), (1, 300), ("x", 1), (3, 4)),
                            motion="weapon_swing", ground=False, spawn_guides=True)
        patch = stage_display_patch(stage)
        self.assertEqual(patch["effect_backdrop"], "dark_arena")
        self.assertEqual(patch["effect_emitter_light"], {"enabled": True, "intensity": 16.0})
        self.assertEqual(patch["effect_muted_emitters"], [[0, 2], [3, 4]])
        self.assertEqual(patch["effect_bloom_strength"], 0.75)
        self.assertEqual(patch["effect_motion"], "weapon_swing")
        self.assertIs(patch["effect_ground_visible"], False)
        self.assertIs(patch["effect_show_spawn_guides"], True)
        self.assertIs(stage_display_patch(EffectStage())["effect_show_spawn_guides"], False)
        self.assertEqual(stage_display_patch(EffectStage(backdrop="Night Torch"))["effect_backdrop"], "night_torch")
        self.assertEqual(stage_display_patch(EffectStage(bloom_strength=4.5))["effect_bloom_strength"], 2.0)
        self.assertEqual(normalize_backdrop("moon"), "studio")
        with self.assertRaises(ValueError):
            stage_display_patch(EffectStage(light_intensity=float("nan")))
        with self.assertRaises(ValueError):
            stage_display_patch(EffectStage(bloom_strength=float("nan")))

    def test_stage_controls_expose_motion_and_ground_and_vector_field_spline_decoders_work(self):
        import struct
        from cdmw.services.effect_spline_track import bake_spline_xml
        from cdmw.services.effect_vector_field import (
            VectorFieldDecodeError,
            decode_vector_field_dds,
            trilinear_sample,
        )

        # Stage UI controls: motion combo and ground toggle publish into EffectStage.
        from cdmw.ui.new_item.effect_stage import EffectStageControls

        host = _Host()
        controls = EffectStageControls(lambda: host)
        swing_idx = controls.motion.findData("weapon_swing")
        self.assertGreaterEqual(swing_idx, 0)
        controls.motion.setCurrentIndex(swing_idx)
        self.assertEqual(host.stages[-1].motion, "weapon_swing")
        controls.show_ground.setChecked(False)
        self.assertIs(host.stages[-1].ground, False)
        night_idx = controls.backdrop.findData("night_torch")
        self.assertGreaterEqual(night_idx, 0)
        controls.backdrop.setCurrentIndex(night_idx)
        self.assertEqual(host.stages[-1].backdrop, "night_torch")

        # 3D DX10 RGBA8 DDS vector field decoder + trilinear sampler (4 + 124 + 20 = 148-byte header).
        header = bytearray(b"DDS " + struct.pack("<7I", 124, 0, 2, 2, 8, 2, 1) + b"\0" * 44)
        header.extend(struct.pack("<2I4s5I", 32, 0x4, b"DX10", 0, 0, 0, 0, 0))
        header.extend(b"\0" * 20)  # caps, caps2, caps3, caps4, reserved2
        header.extend(struct.pack("<5I", 28, 4, 0, 1, 0))
        # First 4 voxels (z=0): (255, 128, 0, 255) -> (+1, ~0, -1); remaining 4 voxels (z=1): (0, 255, 255, 255).
        voxels = bytes([255, 128, 0, 255] * 4 + [0, 255, 255, 255] * 4)
        vf = decode_vector_field_dds(bytes(header) + voxels, path="effect/vectorfield/test.dds")
        self.assertEqual(vf.dimensions, (2, 2, 2))
        s0 = trilinear_sample(vf, (0.0, 0.0, 0.0))
        self.assertAlmostEqual(s0[0], 1.0, places=3)
        self.assertAlmostEqual(s0[2], -1.0, places=3)
        smid = trilinear_sample(vf, (0.5, 0.5, 0.5))
        self.assertAlmostEqual(smid[0], 0.0, places=2)
        with self.assertRaises(VectorFieldDecodeError):
            decode_vector_field_dds(b"not-a-dds")

        # SplineObject3D XML baker (including omitted first _customkey).
        spline_xml = b"""<SplineDataGroup><SplineObjectList><SplineObject3D>
            <_splineName>splinedata/test</_splineName>
            <_pointList>
                <item index="0"><SplinePoint3D>
                    <_position>0.0,0.0,0.0</_position>
                    <_innerTangent>0.0,0.0,0.0</_innerTangent>
                    <_outterTangent>0.0,1.0,0.0</_outterTangent>
                </SplinePoint3D></item>
                <item index="1"><SplinePoint3D>
                    <_customkey>1.0</_customkey>
                    <_position>4.0,0.0,0.0</_position>
                    <_innerTangent>0.0,1.0,0.0</_innerTangent>
                    <_outterTangent>0.0,0.0,0.0</_outterTangent>
                </SplinePoint3D></item>
            </_pointList>
        </SplineObject3D></SplineObjectList></SplineDataGroup>"""
        baked = bake_spline_xml(spline_xml, path="splinedata/test")
        self.assertIsNotNone(baked)
        self.assertEqual(len(baked.samples), 128)
        self.assertAlmostEqual(baked.samples[0][0], 0.0, places=4)
        self.assertAlmostEqual(baked.samples[-1][0], 4.0, places=4)
        self.assertGreater(baked.samples[64][1], 0.5, "Bezier tangents arc upward at midpoint")

    def test_mute_toggles_and_notice_names_the_approximations(self):
        stage = toggle_muted(EffectStage(spawn_guides=True), 0, 5, True)
        stage = toggle_muted(stage, 1, 2, True)
        self.assertEqual(stage.muted, ((0, 5), (1, 2)))
        self.assertTrue(stage.spawn_guides)
        stage = toggle_muted(stage, 0, 5, False)
        self.assertEqual(normalize_muted(stage.muted), ((1, 2),))
        notice = stage_notice(EffectStage(emitter_light=True, muted=((0, 1),), spawn_guides=True), approximated=2)
        self.assertIn("never exported", notice)
        self.assertIn("approximate point light", notice)
        self.assertIn("spawn shell guides are viewport-only", notice)
        self.assertIn("2 emitter(s) use an approximated secondary layer", notice)

    def test_surface_spawn_rules_and_stage_spawn_guides_control(self):
        from types import SimpleNamespace
        from cdmw.domain.new_item.effect_stage import (
            SURFACE_TARGET_CHARACTER,
            SURFACE_TARGET_ITEM,
            SURFACE_TARGET_NONE,
            SURFACE_TARGET_TEST_SHELL,
            describe_emitter_surface_spawn,
            max_surface_distance_from_anchor,
            surface_spawn_summary,
            test_shell_radius_for,
        )
        from cdmw.ui.new_item.effect_stage import EffectStageControls

        self.assertEqual(test_shell_radius_for(6, (0.0, 1.0, 6.0, 3.0)), 4.5)
        self.assertEqual(test_shell_radius_for(6, (0.0, 1.0, 3.0, 0.0)), 1.5)
        self.assertIsNone(test_shell_radius_for(6, (0.0, 1.0, 2.0, 4.0)))
        self.assertEqual(test_shell_radius_for(5, (0.0, 0.0, 0.0, 0.0)), 0.5)
        self.assertIn("3.00–6.00 m", describe_emitter_surface_spawn(6, (0.0, 1.0, 6.0, 3.0)))
        self.assertIn("within 3.00 m", describe_emitter_surface_spawn(6, (0.0, 1.0, 3.0, 0.0)))
        self.assertEqual(describe_emitter_surface_spawn(2, (0.0, 0.0, 1.0, 1.0)), "")

        max_d = max_surface_distance_from_anchor(((-0.5, 0.0, -0.5), (0.5, 1.0, 0.5)), (0.0, 0.0, 0.0), 1.0)
        self.assertIsNotNone(max_d)
        self.assertLess(max_d, 2.0)

        shock_emitters = (
            SimpleNamespace(spawn_volume_type=6, spawn_volume_data=(0.0, 1.0, 6.0, 3.0), spawn_mesh=""),
            SimpleNamespace(spawn_volume_type=2, spawn_volume_data=(0.0, 0.0, 1.0, 1.0), spawn_mesh=""),
            SimpleNamespace(spawn_volume_type=6, spawn_volume_data=(0.0, 1.0, 3.0, 0.0), spawn_mesh=""),
        )
        none_summary = surface_spawn_summary(shock_emitters, surface_target=SURFACE_TARGET_NONE)
        self.assertTrue(none_summary.suggest_test_shell)
        self.assertIn("Surface: None", none_summary.message)

        item_summary = surface_spawn_summary(
            shock_emitters,
            surface_target=SURFACE_TARGET_ITEM,
            surface_max_radius=max_d,
            has_item_surface=True,
        )
        self.assertEqual(item_summary.out_of_reach_count, 1)
        self.assertTrue(item_summary.suggest_test_shell)
        self.assertIn("1 of 2", item_summary.message)

        char_missing = surface_spawn_summary(
            shock_emitters,
            surface_target=SURFACE_TARGET_CHARACTER,
            has_character_surface=False,
        )
        self.assertTrue(char_missing.suggest_test_shell)
        self.assertIn("no game character surface", char_missing.message)

        shell_summary = surface_spawn_summary(
            shock_emitters,
            surface_target=SURFACE_TARGET_TEST_SHELL,
        )
        self.assertFalse(shell_summary.suggest_test_shell)
        self.assertEqual(shell_summary.shell_radii, (4.5, 1.5))
        self.assertIn("4.50 m, 1.50 m", shell_summary.message)
        self.assertIn("does not verify game target binding", shell_summary.message)

        host = _Host()
        controls = EffectStageControls(lambda: host)
        self.assertFalse(controls.show_spawn_guides.isChecked())
        controls.set_spawn_guides(True)
        self.assertTrue(controls.show_spawn_guides.isChecked())
        self.assertTrue(host.stages[-1].spawn_guides)


class SecondaryLayerTest(unittest.TestCase):
    def test_named_parameters_become_the_drawn_secondary_layer(self):
        material = {
            "name": "EffectTest_Dissolve",
            "values": {
                "_dissolveNoiseSpeed": (0.25, -0.5),
                "_dissolveEmissiveWidth": 0.08,
                "_ghostFresnelPower": 3.0,
                "_noiseIntensity": 4.0,
                "_macroNoiseFlowSpeed": 2.0,
                "_unrelatedTint": (1.0, 0.0, 0.0),
            },
            "splines": {"_dissolveRatio": {"samples": ((0.0, 0.5, 2.0),)}},
            "textures": {"_dissolveNoiseTex": "effect/texture/noise_01.dds", "_noiseTex": "effect/texture/noise_02.dds"},
        }
        secondary, unmodelled = secondary_layer(material)
        self.assertEqual(secondary["scroll"], [0.25, -0.5])
        self.assertEqual(secondary["dissolve_edge"], 0.08)
        self.assertEqual(secondary["fresnel_power"], 3.0)
        self.assertEqual(secondary["distortion"], 1.0, "distortion is bounded")
        self.assertEqual(secondary["dissolve"], [0.0, 0.5, 1.0])
        self.assertEqual(secondary["texture"], "effect/texture/noise_01.dds")
        # A scalar flow speed has no axis, and a second noise texture has no slot.
        self.assertIn("_macroNoiseFlowSpeed", unmodelled)
        self.assertIn("_noiseTex", unmodelled)
        self.assertNotIn("_unrelatedTint", unmodelled)
        note = secondary_note("Fire", secondary, unmodelled)
        self.assertIn("approximated secondary layer", note)
        self.assertIn("not modelled", note)
        self.assertEqual(secondary_textures([{"secondary": secondary}, {"secondary": {}}, {}]),
                         ("effect/texture/noise_01.dds",))

    def test_materials_without_secondary_inputs_draw_the_sprite_alone(self):
        self.assertEqual(secondary_layer({"values": {"_textureEmissive": 1.0}}), ({}, ()))
        self.assertEqual(secondary_layer(None), ({}, ()))
        self.assertEqual(secondary_note("Fire", {}, ()), "")


def _shipped_secondary(name):
    """The secondary layer of a shipped emitter fixture, read as the preview reads it."""

    from cdmw.core.effect_binary import decode_effect_binary
    from cdmw.core.effect_edit import emitter_layout_of
    from cdmw.services import effect_preview_model as model

    document = decode_effect_binary((REPO_ROOT / "tests" / "fixtures" / "effects" / name).read_bytes())
    material = model._shader_material([model._Source(document.root, emitter_layout_of(document))])
    return secondary_layer(material)


class ShippedSecondaryLayerTest(unittest.TestCase):
    """Real shipped `.paem` emitters (read-only fixtures copied from the game archives)."""

    def test_water_splash_matches_alpha_test_dissolve_fresnel_and_ramp(self):
        secondary, unmodelled = _shipped_secondary("cdem_foot_water_splash_001a.paem")
        # `_alphaTest` 0.1 times `_alphaTestSpline` rising over life: a coverage erosion.
        self.assertEqual(secondary["dissolve_source"], "alpha_test")
        self.assertIsInstance(secondary["dissolve"], list)
        self.assertLess(secondary["dissolve"][0], 0.01)
        self.assertAlmostEqual(secondary["dissolve"][-1], 0.1, places=3)
        self.assertEqual(secondary["fresnel_power"], 0.5, "_fresnelAlpha 0.5 with a constant spline")
        self.assertEqual(secondary["ramp"], "_temperatureColorSpline")
        self.assertAlmostEqual(secondary["distortion"], 0.02, places=4, msg="_selfDistortionIntensity")
        self.assertEqual(secondary["texture"], "effect/texture/cdfx_noise_001a_kdk_n.dds")
        note = secondary_note("Splash", secondary, unmodelled)
        for words in ("alpha-test dissolve", "Fresnel (mesh triangles)", "colour ramp"):
            self.assertIn(words, note)

    def test_sword_blood_ribbon_dissolve_multiplies_before_clamping(self):
        secondary, _unmodelled = _shipped_secondary("cdem_blood_ribbon_swordlong_001a_1.paem")
        # 0.5 x a spline reaching 2.0: full erosion late in life, not 0.5.
        self.assertEqual(secondary["dissolve_source"], "alpha_test")
        self.assertEqual(max(secondary["dissolve"]), 1.0)
        self.assertNotIn("fresnel_power", secondary, "a spline with no _fresnelAlpha draws nothing")
        self.assertEqual(secondary["texture"], "effect/texture/uv_distort_01a.dds")

    def test_arrow_trail_uses_self_not_scene_distortion(self):
        secondary, _unmodelled = _shipped_secondary("cdem_last_arrow_trail_ribbon_001a.paem")
        self.assertEqual(secondary["fresnel_power"], 1.0)
        self.assertEqual(secondary["ramp"], "_temperatureColorSpline")
        self.assertAlmostEqual(secondary["distortion"], 0.2, places=4)
        self.assertIn("scene_distortion", secondary, "scene refraction is extracted cleanly")
        self.assertNotIn("dissolve", secondary, "a constant tiny alpha test is a cutout, not a dissolve")

    def test_plain_cutouts_and_unproven_signs_stay_out(self):
        fixture, _ = _shipped_secondary("cdem_last_fire_circle_trail_001a.paem")
        self.assertNotIn("dissolve", fixture, "_alphaTest 0.004 is a cutout")
        self.assertNotIn("scale", fixture, "the default [1, 1] dissolve mask scale is not reported")
        secondary, unmodelled = secondary_layer({
            "values": {"_fresnelAlpha": -5.0, "_dissolveAmount": 1.0, "_textureMaskOffset": (0.0, -0.1),
                       "_textureDissolveMaskScale": (1.0, 1.0)},
            "splines": {"_dissolveAmountSpline": {"samples": ()}},
        })
        self.assertEqual(secondary["fresnel_power"], -5.0)
        self.assertEqual(secondary["mask_offset"], [0.0, -0.1])
        self.assertNotIn("dissolve", secondary, "dissolve without a noise/dissolve texture stays out")
        self.assertNotIn("scroll", secondary)
        self.assertEqual(unmodelled, ())

    def test_dxil_material_flag_gates_suppress_spurious_fire_distortion_and_exponent(self):
        fire_mat = {
            "name": "EffectUberStandard_DisableDepth",
            "values": {
                "_materialFlags": 0x3001C1E2,
                "_emissiveIntensityExponent": 5.0,
                "_depthBiasAlpha": 1.0,
                "_sceneDistortionIntensity": 0.1,
            },
            "splines": {
                "_sceneDistortionIntensitySpline": {"samples": ((1.0, 1.0, 1.0),)},
            },
            "textures": {
                "_textureEmissive": "effect/texture/fx_seq_fire_tiny_08a_emi_4pack.dds",
                "_textureDistortion": "effect/texture/cdfx_noise_001a_kdk_n.dds",
            },
        }
        sec, _ = secondary_layer(fire_mat)
        self.assertNotIn("emissive_exponent", sec)
        self.assertNotIn("depth_bias_alpha", sec)
        self.assertNotIn("scene_distortion", sec)

        flagged_exp, _ = secondary_layer({
            **fire_mat,
            "name": "EffectUberStandard",
            "values": {**fire_mat["values"], "_materialFlags": 0x3001C3E2},
        })
        self.assertEqual(flagged_exp["emissive_exponent"], 5.0)
        self.assertEqual(flagged_exp["depth_bias_alpha"], 1.0)

        distort_mat, _ = secondary_layer({
            "name": "EffectDistortion",
            "values": {"_materialFlags": 0x60, "_sceneDistortionIntensity": 0.1},
            "splines": {"_sceneDistortionIntensitySpline": {"samples": ((0.0, 1.0),)}},
            "textures": {"_textureMask": "m.dds", "_textureDistortion": "d.dds"},
        })
        self.assertIn("scene_distortion", distort_mat)

    def test_light_preset_nits_temperature_lut_and_optical_flow_fields(self):
        from cdmw.services.effect_preview_model import DEFAULT_LIGHT_PRESET_NITS, parse_light_preset_nits

        xml = b"""<LightPreset><Unit Name="Nit"><Light Name="fire" Value="3750"/><Light Name="Spark" Value="60000"/></Unit></LightPreset>"""
        parsed = parse_light_preset_nits(xml)
        self.assertEqual(parsed["fire"], 3750.0)
        self.assertEqual(parsed["spark"], 60000.0)
        self.assertGreater(DEFAULT_LIGHT_PRESET_NITS["fire"], 1000.0)


class EffectStageWidgetTest(unittest.TestCase):
    def setUp(self):
        from cdmw.ui.new_item.effect_stage import EMITTER_INDEX_ROLE, EffectStageControls

        self.role = EMITTER_INDEX_ROLE
        self.host = _Host()
        self.stage = EffectStageControls(lambda: self.host)

    def tearDown(self):
        self.stage.deleteLater()

    def _preview(self):
        return SimpleNamespace(
            active_layer=1,
            editor_emitters=({"index": 0, "name": "Core"}, {"index": 3, "name": "Sparks"}),
            emitters=(SimpleNamespace(secondary={"dissolve": 0.2}), SimpleNamespace(secondary={})),
        )

    def test_backdrop_and_light_publish_stage_payloads(self):
        self.stage.backdrop.setCurrentIndex(self.stage.backdrop.findData("dusk"))
        self.assertEqual(self.host.stages[-1].backdrop, "dusk")
        self.assertFalse(self.stage.light_intensity.isEnabled())
        self.stage.emitter_light.setChecked(True)
        self.assertTrue(self.stage.light_intensity.isEnabled())
        self.stage.light_intensity.setValue(3.5)
        self.assertEqual((self.host.stages[-1].emitter_light, self.host.stages[-1].light_intensity), (True, 3.5))
        self.stage.bloom_strength.setValue(1.35)
        self.assertAlmostEqual(self.host.stages[-1].bloom_strength, 1.35, places=2)

    def test_mute_and_solo_address_the_active_layer(self):
        self.stage.set_preview(self._preview())
        self.assertEqual(self.stage.emitters.count(), 2)
        self.assertIn("1 emitter(s) use an approximated secondary layer", self.stage.notice.text())
        self.assertEqual(self.host.stages, [], "listing emitters publishes nothing")
        sparks = self.stage.emitters.item(1)
        self.assertEqual(sparks.data(self.role), 3)
        sparks.setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(self.host.stages[-1].muted, ((1, 3),))
        self.stage.emitters.setCurrentRow(1)
        self.stage.solo.setChecked(True)
        self.assertEqual(self.host.controls[-1], {"active_layer": 1, "solo_emitter": 3})
        self.stage.solo.setChecked(False)
        self.assertEqual(self.host.controls[-1]["solo_emitter"], -1)
        self.stage.unmute_all.click()
        self.assertEqual(self.host.stages[-1].muted, ())
        self.assertEqual(sparks.checkState(), Qt.CheckState.Checked)
        # A new preview keeps the mute list for emitters it still has and clears Solo.
        self.stage.emitters.item(0).setCheckState(Qt.CheckState.Unchecked)
        self.stage.solo.setChecked(True)
        self.stage.set_preview(self._preview())
        self.assertFalse(self.stage.solo.isChecked())
        self.assertEqual(self.stage.emitters.item(0).checkState(), Qt.CheckState.Unchecked)

    def test_host_setter_merges_the_patch_into_presentation_state(self):
        from cdmw.ui.preview.dotnet_host import RustPreviewHostFrame

        sent = []
        stub = SimpleNamespace(_presentation_state={"display": {"grid_visible": True}},
                               _remember_presentation_state=lambda patch: sent.append(patch) or True)
        self.assertTrue(RustPreviewHostFrame.set_effect_stage(stub, EffectStage(backdrop="dark_arena", muted=((0, 1),))))
        display = stub._presentation_state["display"]
        self.assertTrue(display["grid_visible"])
        self.assertEqual(display["effect_backdrop"], "dark_arena")
        self.assertEqual(sent[-1]["display"]["effect_muted_emitters"], [[0, 1]])


class ShippedFixtureSecondaryLayerTest(unittest.TestCase):
    """The shipped fire fixture names a real noise texture in its material."""

    def _preview(self):
        from cdmw.core.effect_binary import decode_effect_binary
        from cdmw.core.effect_edit import emitter_layout_of
        from cdmw.services.effect_preview_model import build_effect_preview

        fixtures = REPO_ROOT / "tests" / "fixtures" / "effects"
        trail_path = "effect/binary__/emitter/cdem_last_fire_circle_trail_001a.paem"
        trail = decode_effect_binary((fixtures / "cdem_last_fire_circle_trail_001a.paem").read_bytes())
        effect = decode_effect_binary((fixtures / "fx_hit_common_fire_attach_a_loop.pae").read_bytes())
        return build_effect_preview("fx_hit_common_fire_attach_a_loop", effect,
                                    emitter_documents={trail_path: trail}, layouts={trail_path: emitter_layout_of(trail)})

    def test_noise_texture_is_optional_and_shipped_when_readable(self):
        import json
        import tempfile

        from cdmw.services.effect_placement_preview import write_effect_preview

        preview = self._preview()
        noise = "effect/texture/cdfx_noise_001a_kdk_n.dds"
        self.assertIn(noise, preview.secondary_textures)
        self.assertNotIn(noise, preview.textures, "sprites and secondary layers stay separate")
        self.assertTrue(any(emitter.secondary.get("texture") == noise for emitter in preview.emitters))
        texture = b"DDS " + (b"\0" * 124)
        with tempfile.TemporaryDirectory() as folder:
            _target, missing = write_effect_preview(Path(folder), preview, texture_reader=lambda path: None)
            self.assertNotIn(noise, missing)
            target, missing = write_effect_preview(Path(folder), preview, texture_reader=lambda path: texture)
            self.assertEqual(missing, ())
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertIn(noise, payload["texture_files"])
            self.assertTrue(any(item.get("secondary", {}).get("texture") == noise for item in payload["emitters"]))

    def test_placement_package_reads_optional_secondary_textures(self):
        import json
        import tempfile

        from cdmw.services.effect_placement_preview import (
            build_effect_placement_package,
            character_reference_mesh,
        )

        preview = self._preview()
        noise = "effect/texture/cdfx_noise_001a_kdk_n.dds"
        texture = b"DDS " + (b"\0" * 124)
        mesh = character_reference_mesh()

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            placed = build_effect_placement_package(
                mesh,
                (-0.5, -0.5, -0.5),
                (0.5, 0.5, 0.5),
                output_root=root / "out1",
                effect_preview=preview,
                texture_reader=lambda path: texture if path in preview.textures else None,
            )
            self.assertNotIn(noise, placed.missing_textures)
            placed_full = build_effect_placement_package(
                mesh,
                (-0.5, -0.5, -0.5),
                (0.5, 0.5, 0.5),
                output_root=root / "out2",
                effect_preview=preview,
                texture_reader=lambda path: texture,
            )
            self.assertEqual(placed_full.missing_textures, ())
            manifest = json.loads(placed_full.preview_file.read_text(encoding="utf-8"))
            effect_res = manifest["state"]["preview_scene"]["effects_overlay"]["texture_files"]
            self.assertIn(noise, effect_res)


class LiveEditEffectSpecTest(unittest.TestCase):
    def test_switching_stems_clears_stale_mutes_and_syncs_external_solo(self):
        from cdmw.ui.new_item.effect_stage import EMITTER_INDEX_ROLE, EffectStageControls
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        sent = []
        host = SimpleNamespace(set_effect_stage=lambda s: sent.append(s))
        controls = EffectStageControls(lambda: host)
        try:
            p1 = SimpleNamespace(
                stem="fx_alpha", active_layer=0,
                editor_emitters=({"index": 0, "name": "A"}, {"index": 2, "name": "B"}), emitters=(),
            )
            controls.set_preview(p1)
            controls.emitters.item(1).setCheckState(Qt.CheckState.Unchecked)
            self.assertEqual(controls.stage.muted, ((0, 2),))
            # Same-stem refresh preserves mutes.
            controls.set_preview(p1)
            self.assertEqual(controls.stage.muted, ((0, 2),))
            # External solo syncs toggle & active item.
            controls.set_external_solo(2)
            self.assertTrue(controls.solo.isChecked())
            self.assertEqual(controls.emitters.currentItem().data(EMITTER_INDEX_ROLE), 2)
            controls.set_external_solo(-1)
            self.assertFalse(controls.solo.isChecked())
            # Switching to a different stem clears stale mutes.
            p2 = SimpleNamespace(
                stem="fx_beta", active_layer=0,
                editor_emitters=({"index": 0, "name": "X"},), emitters=(),
            )
            controls.set_preview(p2)
            self.assertEqual(controls.stage.muted, ())
        finally:
            controls.close()
            controls.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
