"""The effect placement preview: the anchor mesh, the scale delta, the tinted package, the dialog's numbers."""

from __future__ import annotations

import inspect
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services.effect_placement_preview import (
    ANCHOR_TINT,
    BODY_TINT,
    EFFECT_ANCHOR_MATERIAL,
    EFFECT_ANCHOR_RADIUS,
    EFFECT_AXIS_MATERIALS,
    EFFECT_AXIS_TINTS,
    EFFECT_BODY_MATERIAL,
    EFFECT_REACH_MATERIAL,
    REACH_TINT,
    anchor_axis_triad,
    anchor_mesh,
    build_effect_placement_package,
    next_scale,
)


def _blade() -> ParsedMesh:
    vertices = [(-0.02, 0.0, -0.9), (0.02, 0.0, -0.9), (0.02, 0.0, 0.2), (-0.02, 0.0, 0.2)]
    faces = [(0, 1, 2), (0, 2, 3)]
    submesh = SubMesh(name="blade", material="steel", vertices=vertices, uvs=[(0.0, 0.0)] * 4, normals=[(0.0, 1.0, 0.0)] * 4, faces=faces, vertex_count=4, face_count=2)
    return ParsedMesh(path="blade.pac", format="pac", submeshes=[submesh], bbox_min=(-0.02, 0.0, -0.9), bbox_max=(0.02, 0.0, 0.2), total_vertices=4, total_faces=2, has_uvs=True)


def _rust_package_state(preview: object) -> tuple[dict[str, object], dict[str, object]]:
    manifest = json.loads(
        (Path(preview.package_dir) / "manifest.json").read_text(encoding="utf-8")
    )
    return manifest, manifest["state"]["preview_scene"]


def _rust_materials(manifest: dict[str, object], scene: dict[str, object]) -> dict[str, dict[str, object]]:
    names = {
        int(row["scene_submesh_index"]): str(row["material"])
        for row in scene["part_identities"]
    }
    return {
        names[int(row["material_index"])]: row
        for row in manifest["material_presentations"]
    }


class AnchorAndScaleTests(unittest.TestCase):
    def test_anchor_mesh_is_a_small_closed_octahedron_at_the_origin(self) -> None:
        mesh = anchor_mesh()
        self.assertEqual(len(mesh.submeshes), 1)
        anchor = mesh.submeshes[0]
        self.assertEqual(anchor.material, EFFECT_ANCHOR_MATERIAL)
        self.assertEqual(len(anchor.faces), 8)
        self.assertEqual(len(anchor.vertices), 24)
        self.assertEqual(len(anchor.normals), 24)
        r = EFFECT_ANCHOR_RADIUS
        self.assertEqual(mesh.bbox_min, (-r, -r, -r))
        self.assertEqual(mesh.bbox_max, (r, r, r))
        self.assertLess(r, 0.05, "a marker, not a box the size of the effect")
        # every face is a real triangle whose normal points away from the origin
        for face, normal in zip(anchor.faces, anchor.normals[::3]):
            self.assertEqual(len(set(face)), 3)
            a, b, c = (anchor.vertices[i] for i in face)
            centre = tuple((a[i] + b[i] + c[i]) / 3.0 for i in range(3))
            self.assertGreater(sum(normal[i] * centre[i] for i in range(3)), 0.0)
        self.assertEqual(anchor_mesh(0.0).bbox_max, (0.001, 0.001, 0.001), "a floor on the radius")

    def test_the_axis_triad_is_three_bars_along_the_positive_axes(self) -> None:
        """An octahedron is the same shape from every side, so without the triad a
        rotation is invisible on the anchor itself."""

        triad = anchor_axis_triad(0.02)
        self.assertEqual([bar.material for bar in triad], list(EFFECT_AXIS_MATERIALS))
        for axis, bar in enumerate(triad):
            self.assertTrue(bar.vertices, bar.material)
            far = max(vertex[axis] for vertex in bar.vertices)
            self.assertAlmostEqual(far, 0.02 * 3.2, places=3, msg="the bar runs out along its own axis")
            near = min(vertex[axis] for vertex in bar.vertices)
            self.assertGreaterEqual(near, -0.005, "and only the positive way, so + reads as +")
            for other in range(3):
                if other != axis:
                    self.assertLess(max(abs(vertex[other]) for vertex in bar.vertices), 0.02, "thin across")

    def test_next_scale_is_the_mean_delta_clamped(self) -> None:
        self.assertAlmostEqual(next_scale(0.5, (0.1, 0.1, 0.1)), 0.6)
        self.assertAlmostEqual(next_scale(0.5, (0.3, 0.0, 0.0)), 0.6)
        self.assertEqual(next_scale(0.5, (-2.0, -2.0, -2.0)), 0.01)
        self.assertEqual(next_scale(9.0, (5.0, 5.0, 5.0)), 10.0)
        self.assertEqual(next_scale(1.0, ()), 1.0)

    def test_the_anchor_material_becomes_opaque_orange(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            preview = build_effect_placement_package(
                _blade(),
                (-0.5, -0.5, -0.5),
                (0.5, 0.5, 0.5),
                output_root=Path(folder),
                include_body=False,
            )
            manifest, scene = _rust_package_state(preview)
            materials = _rust_materials(manifest, scene)
            anchor = materials[EFFECT_ANCHOR_MATERIAL]
            steel = materials["steel"]
            self.assertEqual(anchor["alpha_mode"], "opaque")
            self.assertEqual(anchor["base_tint_strength"], 1.0)
            self.assertEqual(anchor["texture_tint"], [1.0, 0.45, 0.1])
            self.assertIsNone(steel["texture_tint"], "the item's own material stays authoritative")


class PackageTests(unittest.TestCase):
    def test_initial_offset_is_beside_the_character_in_both_item_frames(self) -> None:
        from cdmw.services.effect_character_reference import rotate_point

        body = _blade()
        body.submeshes[0].vertices = [(-2, 0, -0.4), (2, 0, -0.4), (2, 3, 0.4), (-2, 3, 0.4)]
        body.bbox_min, body.bbox_max = (-2, 0, -0.4), (2, 3, 0.4)
        for rotation in (None, (0, 0, 1, 0, 1, 0, -1, 0, 0)):
            with self.subTest(rotation=rotation), tempfile.TemporaryDirectory() as folder:
                preview = build_effect_placement_package(
                    _blade(), (-1, -1, -1), (1, 1, 1), output_root=Path(folder),
                    character_mesh=body, item_rotation=rotation,
                )
                point = rotate_point(preview.default_offset, rotation) if rotation else preview.default_offset
                self.assertGreater(point[0], 2, "the origin is outside even a wide character")
                self.assertAlmostEqual(point[1], 1.5)

    def test_imported_item_keeps_direct_textures_when_combined_with_placement_helpers(self) -> None:
        from cdmw.models import PreviewMaterialTextureInput
        from cdmw.services import mesh_rust_authoring

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            texture = root / "imported.dds"
            texture_bytes = b"DDS " + bytes(range(128))
            texture.write_bytes(texture_bytes)
            for source_format, confidence in (("gltf", "gltf"), ("obj", "obj_mtl"), ("dae", "dae"), ("obj", "scene")):
                with self.subTest(source_format=source_format, confidence=confidence):
                    item = _blade()
                    item.format = source_format
                    item.submeshes[0].preview_texture_dds_path = str(texture)
                    item.submeshes[0].preview_material_texture_inputs = (
                        PreviewMaterialTextureInput(
                            slot_kind="base", parameter_name="_baseColorTexture",
                            source_dds_path=str(texture), confidence=confidence,
                        ),
                    )
                    with patch.object(mesh_rust_authoring, "compile_mesh_dotnet_material_manifest") as compiler:
                        preview = build_effect_placement_package(
                            item, (-0.5, -0.5, -0.5), (0.5, 0.5, 0.5),
                            output_root=root, include_item_textures=True,
                        )
                    self.assertEqual(0, compiler.call_count)
                    manifest, _scene = _rust_package_state(preview)
                    self.assertEqual(1, len(manifest["textures"]))
                    resource = manifest["textures"][0]
                    self.assertEqual("base_color", resource["role"])
                    self.assertEqual(texture_bytes, (Path(preview.package_dir) / resource["file"]["path"]).read_bytes())
                    self.assertEqual(1, len(item.submeshes[0].preview_material_texture_inputs))

    def test_mixed_import_and_archive_materials_synthesize_only_archive_parts(self) -> None:
        from cdmw.models import PreviewMaterialTextureInput
        from cdmw.services import mesh_rust_authoring
        from cdmw.services.mesh_rust_preview_package import build_rust_preview_package

        def compile_materials(mesh, **kwargs):
            return {"submeshes": [
                {"material_synthesis": {"attempted": False, "succeeded": False}, "resolved_channels": {}}
                for _submesh in mesh.submeshes
            ]}

        for confidence, owner in (("", -1), ("gltf", 7)):
            with self.subTest(confidence=confidence, owner=owner), tempfile.TemporaryDirectory() as folder:
                imported = _blade()
                imported.format = "gltf"
                imported.submeshes[0].preview_material_texture_inputs = (
                    PreviewMaterialTextureInput(slot_kind="base", confidence="gltf"),
                )
                archive = _blade()
                archive.submeshes[0].preview_material_texture_inputs = (
                    PreviewMaterialTextureInput(slot_kind="base", confidence=confidence, owner_slot_index=owner),
                )
                with patch.object(
                    mesh_rust_authoring, "compile_mesh_dotnet_material_manifest", side_effect=compile_materials,
                ) as compiler:
                    package = build_rust_preview_package(imported, reference_mesh=archive, output_root=Path(folder))
                self.assertEqual(1, compiler.call_count)
                self.assertEqual({0: frozenset()}, compiler.call_args.kwargs["requested_synthesis_channels_by_submesh"])
                manifest = json.loads(package.manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(2, len(manifest["material_presentations"]))
                self.assertEqual(1, len(imported.submeshes[0].preview_material_texture_inputs))
                self.assertEqual(1, len(archive.submeshes[0].preview_material_texture_inputs))

    def test_the_item_material_package_carries_the_current_glow(self) -> None:
        from cdmw.domain.new_item.spec import GlowChoice
        from cdmw.services.new_item_materials import glow_preview_mesh

        if os.environ.get("CDMW_SKIP_DOTNET_PACKAGE_TESTS") == "1":
            self.skipTest("dotnet package tests skipped by request")
        item = glow_preview_mesh(
            _blade(), GlowChoice(parts=("steel",), color=(0.1, 0.8, 0.2), intensity=9.0),
        )
        with tempfile.TemporaryDirectory() as folder:
            preview = build_effect_placement_package(
                item, (-0.5, -0.5, -0.5), (0.5, 0.5, 0.5),
                output_root=Path(folder), include_body=False,
            )
            manifest, scene = _rust_package_state(preview)
        steel = _rust_materials(manifest, scene)["steel"]
        self.assertEqual(steel["emissive_color"], [0.1, 0.8, 0.2])
        self.assertEqual(steel["emissive_intensity"], 9.0)

    def test_the_item_is_drawn_as_itself_rather_than_as_the_overlay_wire(self) -> None:
        """Overlay comparison exists so a replacement can be read against the original, so
        the renderer skips the reference in the solid pass and draws it as a wire ghost.
        Here the reference is the item the effect is being placed on, so that convention
        left a sword nobody could see: the scene asks for it solid, and its materials
        carry a tint because the package builder leaves them without a base colour, which
        the renderer draws as a black body on a dark background."""

        if os.environ.get("CDMW_SKIP_DOTNET_PACKAGE_TESTS") == "1":
            self.skipTest("dotnet package tests skipped by request")
        with tempfile.TemporaryDirectory() as folder:
            preview = build_effect_placement_package(_blade(), (-0.5, -0.5, -0.5), (0.5, 0.5, 0.5), output_root=Path(folder))
            manifest, scene = _rust_package_state(preview)
            self.assertEqual(scene["comparison_mode"], "overlay")
            self.assertEqual(scene["reference_draw"], "solid")
            tints = {
                name: tuple(row.get("texture_tint") or ())
                for name, row in _rust_materials(manifest, scene).items()
            }
            self.assertEqual(tints.get(EFFECT_ANCHOR_MATERIAL), ANCHOR_TINT)
            self.assertEqual(tints.get(EFFECT_REACH_MATERIAL), REACH_TINT)
            self.assertEqual(tints.get(EFFECT_BODY_MATERIAL), BODY_TINT)
            for material, tint in zip(EFFECT_AXIS_MATERIALS, EFFECT_AXIS_TINTS):
                self.assertEqual(tints.get(material), tint, f"{material} is one of the gizmo's own axis colours")
            item_materials = [
                name for name in tints
                if name not in (EFFECT_ANCHOR_MATERIAL, EFFECT_REACH_MATERIAL, EFFECT_BODY_MATERIAL) + EFFECT_AXIS_MATERIALS
            ]
            self.assertTrue(item_materials, "the item's own materials are in the package")
            for name in item_materials:
                self.assertEqual(tints[name], (), f"{name} must keep the canonical material contract")

    def test_the_package_puts_the_anchor_first_and_the_item_as_reference(self) -> None:
        if os.environ.get("CDMW_SKIP_DOTNET_PACKAGE_TESTS") == "1":
            self.skipTest("dotnet package tests skipped by request")
        with tempfile.TemporaryDirectory() as folder:
            preview = build_effect_placement_package(_blade(), (-0.5, -0.5, -0.5), (0.5, 0.5, 0.5), output_root=Path(folder))
            self.assertEqual(preview.box_submesh_index, 0)
            self.assertEqual(preview.item_submesh_count, 1)
            self.assertEqual((preview.box_min, preview.box_max), ((-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)), "the reach travels as numbers")
            manifest, scene = _rust_package_state(preview)
            self.assertEqual(scene["comparison_mode"], "overlay")
            self.assertEqual(scene["interaction_mode"], "placement")
            self.assertEqual(scene["roles"]["replacement"], [0, 1, 2, 3, 4], "the anchor, the reach cage and the axis triad move together")
            self.assertEqual(preview.solid_helper_submesh_indices, (0, 2, 3, 4))
            self.assertTrue(set(preview.solid_helper_submesh_indices).isdisjoint(scene["roles"]["original_reference"]))
            self.assertEqual(preview.reach_submesh_index, 1, "the cage keeps the index the dialog hides by")
            self.assertEqual(scene["roles"]["original_reference"], [5, 6], "the item and the character follow the anchor's five")
            self.assertEqual(preview.body_submesh_index, 6)
            self.assertTrue(scene["gizmo"]["visible"])
            anchor = _rust_materials(manifest, scene)[EFFECT_ANCHOR_MATERIAL]
            self.assertEqual(anchor["alpha_mode"], "opaque")
            # the scene frames the item, not the anchor: the anchor is tiny inside the item's bounds
            bounds = scene["bounds"]
            self.assertLess(bounds["min"][2], -0.8)

    def test_the_character_can_be_left_out(self) -> None:
        if os.environ.get("CDMW_SKIP_DOTNET_PACKAGE_TESTS") == "1":
            self.skipTest("dotnet package tests skipped by request")
        with tempfile.TemporaryDirectory() as folder:
            preview = build_effect_placement_package(
                _blade(), (-0.5, -0.5, -0.5), (0.5, 0.5, 0.5), output_root=Path(folder), include_body=False,
            )
            _manifest, scene = _rust_package_state(preview)
            self.assertEqual(scene["roles"]["original_reference"], [5])
            self.assertEqual(preview.body_submesh_index, -1)
            # The item is wider than it is tall. Gravity must still run down
            # the screen without a vertical character to guide the camera.
            view = scene["framing"]["initial_view"]
            self.assertEqual(view["view_direction"], [0., 0., 1.])
            self.assertEqual(view["screen_up_direction"], [0., 1., 0.])

    def test_hidden_helpers_do_not_hide_item_or_character_parts_with_overlapping_source_indices(self) -> None:
        from copy import copy

        item = _blade()
        body = _blade()
        for mesh in (item, body):
            original = mesh.submeshes[0]
            mesh.submeshes = [copy(original) for _ in range(5)]
            for index, part in enumerate(mesh.submeshes):
                part.source_submesh_index = index
                part.cdmw_native_source_submesh_index = index
        with tempfile.TemporaryDirectory() as folder:
            preview = build_effect_placement_package(
                item, (-1, -1, -1), (1, 1, 1), output_root=Path(folder), character_mesh=body,
            )
            _manifest, scene = _rust_package_state(preview)
            identities = scene["part_identities"]
            self.assertEqual([part["source_submesh_index"] for part in identities], list(range(15)))
            hidden = set(preview.solid_helper_submesh_indices) | {preview.reach_submesh_index}
            visible = [part["scene_submesh_index"] for part in identities if part["source_submesh_index"] not in hidden]
            self.assertEqual(visible, scene["roles"]["original_reference"])
            hidden.update(preview.body_submesh_indices)
            visible = [part["scene_submesh_index"] for part in identities if part["source_submesh_index"] not in hidden]
            self.assertEqual(visible, list(range(5, 10)), "hiding the character leaves every item part visible")
        for mesh in (item, body):
            self.assertEqual([part.source_submesh_index for part in mesh.submeshes], list(range(5)))
            self.assertEqual([part.cdmw_native_source_submesh_index for part in mesh.submeshes], list(range(5)))

    def test_a_reach_of_twenty_metres_does_not_become_the_size_of_the_world(self) -> None:
        """The builder frames on everything it is given, and the reach cage is one of the
        things it is given. An effect made for a boss reaches tens of metres, and the
        viewport reads the scene's extent as the size of the world: the camera opened on
        an empty box, the ground grid drew squares two metres wide, and the placement
        gizmo -- a fifth of the scene across -- put its handles off the edges of the view.
        The item and the character standing behind it are the subject whatever the effect
        does around them."""

        if os.environ.get("CDMW_SKIP_DOTNET_PACKAGE_TESTS") == "1":
            self.skipTest("dotnet package tests skipped by request")
        with tempfile.TemporaryDirectory() as folder:
            preview = build_effect_placement_package(
                _blade(), (-11.0, -10.0, -11.0), (11.0, 17.0, 11.0), output_root=Path(folder),
            )
            _manifest, scene = _rust_package_state(preview)
            bounds = scene["bounds"]
            extent = max(bounds["max"][axis] - bounds["min"][axis] for axis in range(3))
            self.assertLess(extent, 3.0, "the frame holds the character and the item, not the reach")
            self.assertGreater(extent, 1.0, "the character is 1.75 m tall and stands in frame")
            self.assertAlmostEqual(scene["framing"]["extent"], extent, places=5)
            self.assertAlmostEqual(scene["grid"]["spacing"], extent / 10.0, places=5)
            # the reach itself still travels, as the numbers the dialog reads
            self.assertEqual(preview.box_max, (11.0, 17.0, 11.0))

    def test_tall_torch_reach_keeps_thin_corner_marks_away_from_the_flame(self) -> None:
        from cdmw.services.effect_placement_preview import reach_cage_mesh

        low, high = (-2.36, -501., -2.36), (2.34, 5.86, 2.34)
        cage = reach_cage_mesh(low, high)
        self.assertEqual((cage.bbox_min, cage.bbox_max), (low, high))
        for x, y, z in cage.submeshes[0].vertices:
            self.assertTrue(y < -500. or y > 4.86)
            self.assertLessEqual(max(abs(x), abs(z)), 2.38)


def _fire_preview():
    from cdmw.core.effect_binary import decode_effect_binary
    from cdmw.core.effect_edit import emitter_layout_of
    from cdmw.services.effect_preview_model import build_effect_preview

    fixtures = Path(__file__).parent / "fixtures" / "effects"
    trail_path = "effect/binary__/emitter/cdem_last_fire_circle_trail_001a.paem"
    trail = decode_effect_binary((fixtures / "cdem_last_fire_circle_trail_001a.paem").read_bytes())
    effect = decode_effect_binary((fixtures / "fx_hit_common_fire_attach_a_loop.pae").read_bytes())
    return build_effect_preview("fx_hit_common_fire_attach_a_loop", effect, emitter_documents={trail_path: trail}, layouts={trail_path: emitter_layout_of(trail)})


class EffectPreviewInPackageTests(unittest.TestCase):
    def test_the_description_and_its_textures_are_written_beside_the_mesh(self) -> None:
        from cdmw.services.effect_placement_preview import EFFECT_PREVIEW_FILE, EFFECT_TEXTURE_DIR, write_effect_preview

        preview = _fire_preview()
        with tempfile.TemporaryDirectory() as folder:
            texture = b"DDS " + (b"\0" * 124)
            digest = hashlib.sha256(texture).hexdigest()
            target, missing = write_effect_preview(Path(folder), preview, texture_reader=lambda path: texture if path.endswith("pafx_fire_003a_kjd.dds") else None)
            self.assertEqual(target.name, EFFECT_PREVIEW_FILE)
            self.assertEqual(missing, ())
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], 1)
            relative = f"{EFFECT_TEXTURE_DIR}/{digest}.dds"
            self.assertEqual(payload["texture_files"], {"effect/texture/pafx_fire_003a_kjd.dds": relative})
            self.assertEqual((Path(folder) / relative).read_bytes(), texture)
            self.assertEqual(len(payload["emitters"]), 2)
            # no reader: the JSON is still written, the texture is said to be missing
            target, missing = write_effect_preview(Path(folder), preview)
            self.assertEqual(missing, ("effect/texture/pafx_fire_003a_kjd.dds",))
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["texture_files"], {})

    def test_multi_layer_transforms_match_scene_space_when_item_rotated(self) -> None:
        from dataclasses import replace
        from cdmw.domain.new_item.effect_authoring import EffectLayer
        from cdmw.services.effect_character_reference import rotate_point
        from cdmw.services.effect_composition import layer_matrix
        from cdmw.services.effect_placement_rotation import euler_item_to_scene, euler_xyz_matrix
        from cdmw.services.effect_preview_model import EffectPreview
        from cdmw.ui.preview.dotnet_host_placement import placement_matrix

        base_preview = _fire_preview()
        layer0 = EffectLayer("fx_a", scale=0.65, offset=(0.15, -0.42, 0.88), rotation=(25.0, -40.0, 70.0))
        layer1 = EffectLayer("fx_b", scale=1.4, offset=(-0.3, 0.25, -0.15), rotation=(-15.0, 55.0, 12.0))
        composed = EffectPreview(
            "composition",
            (
                replace(base_preview.emitters[0], layer_index=0, layer_transform=layer_matrix(layer0)),
                replace(base_preview.emitters[1], layer_index=1, layer_transform=layer_matrix(layer1)),
            ),
            base_preview.box_min,
            base_preview.box_max,
            carriers=(replace(base_preview.emitters[0], layer_index=1, layer_transform=layer_matrix(layer1)),),
        )
        rot = euler_xyz_matrix((33.0, -57.0, 118.0))
        with tempfile.TemporaryDirectory() as folder:
            rotated = build_effect_placement_package(
                _blade(), (-1.0, -1.0, -1.0), (1.0, 1.0, 1.0),
                output_root=Path(folder) / "rotated",
                include_body=False,
                item_rotation=rot,
                effect_preview=composed,
            )
            _, scene = _rust_package_state(rotated)
            overlay = scene["effects_overlay"]
            self.assertIn("base_transform", overlay)
            for layer, entry in ((layer0, overlay["emitters"][0]), (layer1, overlay["emitters"][1]), (layer1, overlay["carriers"][0])):
                expected = placement_matrix(
                    rotate_point(layer.offset, rot),
                    euler_item_to_scene(layer.rotation, rot),
                    (layer.scale, layer.scale, layer.scale),
                )
                for actual_val, expected_val in zip(entry["layer_transform"], expected):
                    self.assertAlmostEqual(actual_val, expected_val, places=6)

            unrotated = build_effect_placement_package(
                _blade(), (-1.0, -1.0, -1.0), (1.0, 1.0, 1.0),
                output_root=Path(folder) / "unrotated",
                include_body=False,
                item_rotation=None,
                effect_preview=composed,
            )
            _, plain_scene = _rust_package_state(unrotated)
            plain_overlay = plain_scene["effects_overlay"]
            self.assertNotIn("base_transform", plain_overlay)
            self.assertEqual(plain_overlay["emitters"][0]["layer_transform"], list(layer_matrix(layer0)))
            self.assertEqual(plain_overlay["carriers"][0]["layer_transform"], list(layer_matrix(layer1)))

    def test_the_dialog_describes_the_emitters(self) -> None:
        from cdmw.ui.new_item.effect_placement_dialog import describe_effect_preview

        text = describe_effect_preview(_fire_preview())
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("cdem_last_fire_circle_trail_001a: billboard, "), lines[0])
        self.assertIn("loops", lines[0])
        self.assertIn("pafx_fire_003a_kjd.dds", lines[0])
        self.assertIn("#", lines[0])
        self.assertTrue(lines[1].startswith("cdem_material_firefly_alpha_uberstandard: billboard, "), lines[1])
        # its emitter file is missing, and a missing one is stood in for as looping
        self.assertIn("loops", lines[1])
        self.assertTrue(any("is not in the archives" in line for line in lines[2:]), "the missing firefly file is a note")
        self.assertEqual(describe_effect_preview(None), "")


class ReplayTests(unittest.TestCase):
    def test_only_an_effect_that_finishes_gets_a_replay_period(self) -> None:
        from dataclasses import replace

        from cdmw.services.effect_preview_model import REPLAY_PAUSE_SECONDS, replay_seconds

        preview = _fire_preview()
        self.assertEqual(replay_seconds(preview), 0.0, "a looping fire keeps running by itself")
        once = [replace(emitter, loop=False, infinite_life=False, spawn_time=0.5, loop_count=1,
                        start_delay=(0.0, 0.25), life=(0.5, 1.0), simulation_speed=2.0)
                for emitter in preview.emitters]
        # (0.25 delay + 0.5 s spawning once + 1.0 s life) at double speed, then the rest
        self.assertAlmostEqual(replay_seconds(replace(preview, emitters=tuple(once))), 0.875 + REPLAY_PAUSE_SECONDS)
        twice = [replace(emitter, loop_count=2) for emitter in once]
        # (0.25 delay + 0.5 s spawning twice + 1.0 s life) at double speed, then the rest
        self.assertAlmostEqual(replay_seconds(replace(preview, emitters=tuple(twice))), 1.125 + REPLAY_PAUSE_SECONDS)
        held = (replace(once[0], infinite_life=True), *once[1:])
        self.assertEqual(replay_seconds(replace(preview, emitters=held)), 0.0, "an infinite particle never finishes")
        self.assertEqual(replay_seconds(None), 0.0)

    def test_the_loop_control_sends_the_shown_effects_period(self) -> None:
        from PySide6.QtWidgets import QApplication, QPushButton, QWidget

        from cdmw.ui.new_item.effect_playback import EffectPlaybackControls

        QApplication.instance() or QApplication([])

        class _Host:
            def __init__(self) -> None:
                self.sent = []

            def set_effect_preview_controls(self, **values) -> bool:
                self.sent.append(values)
                return True

        placement = QWidget()
        self.addCleanup(placement.deleteLater)
        placement.host = _Host()
        placement.pause_button = QPushButton(placement)
        controls = EffectPlaybackControls(placement)
        self.assertTrue(controls.loop.isChecked(), "one-shot effects replay by default")
        controls.set_replay_seconds(2.5)
        self.assertEqual(placement.host.sent[-1], {"loop_seconds": 2.5})
        self.assertIn("2.50 s", controls.loop.toolTip())
        controls.loop.setChecked(False)
        self.assertEqual(placement.host.sent[-1], {"loop_seconds": 0.0})
        controls.loop.setChecked(True)
        controls.set_replay_seconds(0)
        self.assertEqual(placement.host.sent[-1], {"loop_seconds": 0.0}, "a continuous effect is not restarted")
        self.assertEqual(controls.surface.count(), 4)
        self.assertEqual(controls.surface.itemData(3), 3)
        self.assertTrue(controls.select_surface_target(3))
        self.assertEqual(placement.host.sent[-1], {"surface_target": 3})

    def test_dotnet_host_accepts_surface_target_3_and_rejects_out_of_range(self) -> None:
        from cdmw.ui.preview.dotnet_host import RustPreviewHostFrame

        dummy = RustPreviewHostFrame.__new__(RustPreviewHostFrame)
        dummy._presentation_state = {}
        remembered = []
        dummy._remember_presentation_state = lambda patch: remembered.append(patch) or True
        self.assertTrue(dummy.set_effect_preview_controls(surface_target=3))
        self.assertEqual(remembered[-1]["display"]["effect_surface_target"], 3)
        with self.assertRaises(ValueError):
            dummy.set_effect_preview_controls(surface_target=4)


class Phase5PreviewMaterialAndSecondaryTests(unittest.TestCase):
    def test_motion_and_separate_packed_opacity_reach_preview_json(self) -> None:
        import struct
        from cdmw.core.effect_binary import ReflectNode, ReflectValue
        from cdmw.core.effect_edit import EmitterLayout
        from cdmw.services.effect_preview_model import EffectPreview, _Source, _emitter_preview, effect_preview_json

        def texture(label, path):
            ref = ReflectNode("TextureRef", 0, values=[ReflectValue("_path", "String", 1, path, 0)])
            return ReflectNode("MaterialParameterTexture", 0, children=[("_value", ref)],
                               values=[ReflectValue("_name", "String", 1, label, 0)])

        def preview(mask):
            material = ReflectNode("EffectMaterialData2", 0, children=[("_parameters", (
                texture(b"_textureEmissive", b"effect/fire_4pack.dds"),
                texture(b"_textureMask", mask),
            ))])
            base = ReflectNode("EmitterData", 0, children=[
                ("_effectMaterialData2", material),
                ("_spawnData", ReflectNode("EmitterSpawnData", 0, values=[
                    ReflectValue("_spawnVolumeAbsAxis", "int", 0, struct.pack("<i", 2), 0)])),
                ("_simulationData", ReflectNode("EmitterSimulationData", 0, values=[
                    ReflectValue("_gravity", "float", 0, struct.pack("<f", 3.5), 0)])),
                ("_renderData", ReflectNode("EmitterRenderData", 0, values=[
                    ReflectValue(key, "int", 0, struct.pack("<i", value), 0)
                    for key, value in (("_sequenceCountX", 6), ("_sequenceCountY", 4), ("_initialSequenceIndex", 2))])),
            ])
            dynamic = ReflectNode("EmitterDynamicData", 0)
            override = ReflectNode("EmitterData", 0, children=[("_emitterDynamicData", dynamic)])
            sources = [_Source(node, EmitterLayout()) for node in (override, base)]
            self.assertEqual(_emitter_preview("burst", sources, {}, []).velocity_type, 2)
            dynamic.values.append(ReflectValue("_velocityType", "ParticleVelocityType", 2, b"\x00", 0))
            emitter = _emitter_preview("burst", sources, {}, [])
            result = EffectPreview("burst", (emitter,), (0., 0., 0.), (1., 1., 1.))
            self.assertIn(mask.decode(), result.secondary_textures)
            return json.loads(effect_preview_json(result))["emitters"][0]

        packed = preview(b"effect/fire_alpha_4pack.dds")
        self.assertTrue(packed["secondary"]["mask_fourpack"])
        self.assertEqual(packed["logical_sequence"], [6, 4])
        self.assertEqual(packed["initial_sequence_index"], 2)
        self.assertEqual(packed["sequence"], [3, 2])
        self.assertEqual(packed["velocity_type"], 0)
        self.assertEqual(packed["gravity"], 3.5)
        self.assertEqual(packed["spawn_volume_abs_axis"], 2)
        self.assertNotIn("mask_fourpack", preview(b"effect/static_mask.dds")["secondary"])

    def test_animated_self_distortion_spline_and_alpha_test_normalization(self) -> None:
        from cdmw.services.effect_secondary_layer import secondary_layer

        sec_dist, _ = secondary_layer({
            "name": "EffectUberStandard",
            "values": {"_selfDistortionIntensity": 0.5},
            "splines": {"_selfDistortionIntensitySpline": {"samples": ((0.0, 0.5, 1.0),)}},
            "textures": {"_textureDistortion": "effect/texture/noise.dds"},
        })
        self.assertIsInstance(sec_dist["distortion"], list)
        self.assertEqual(sec_dist["distortion"], [0.0, 0.25, 0.5])

        sec_ramp, _ = secondary_layer({
            "name": "EffectUberStandard",
            "values": {"_alphaTest": 1.0},
            "splines": {"_alphaTestSpline": {"samples": ((1.0, 2.5, 5.0),)}},
            "textures": {},
        })
        self.assertIsInstance(sec_ramp["dissolve"], list)
        self.assertEqual(sec_ramp["dissolve"], [0.2, 0.5, 1.0])

        sec_const, _ = secondary_layer({
            "name": "EffectUberStandard",
            "values": {"_alphaTest": 1.0},
            "splines": {"_alphaTestSpline": {"samples": ((5.0, 5.0, 5.0),)}},
            "textures": {},
        })
        self.assertIsInstance(sec_const["dissolve"], float)
        self.assertAlmostEqual(sec_const["dissolve"], 0.95)

    def test_blend_mode_use_4channel_distortion_only_loop_and_null_embedded(self) -> None:
        import copy
        import struct
        from dataclasses import replace
        from cdmw.core.effect_binary import ReflectNode, ReflectValue, decode_effect_binary
        from cdmw.services.effect_preview_model import (
            EmitterPreview,
            _Source,
            _emitter_preview,
            build_effect_preview,
            effect_preview_json,
            emitter_paths_of,
        )
        from cdmw.core.effect_edit import EmitterLayout

        def val(name, type_name, raw, kind=0):
            return ReflectValue(name, type_name, kind, raw, 0)

        def tex_param(label, path):
            tex = ReflectNode("TextureRef", 0, values=[val("_path", "String", path.encode("utf-8"), 1)])
            return ReflectNode("MaterialParameterTexture", 0, values=[val("_name", "String", label.encode("utf-8"), 1)], children=[("_value", tex)])

        def perm(name, value):
            return ReflectNode("Permutation", 0, values=[
                val("_name", "String", name.encode("utf-8"), 1),
                val("_value", "int", struct.pack("<i", value), 0),
            ])

        # 1) USE_4CHANNEL on a 4x4 grayscale texture must NOT set texture_channels=4 or halve sequence
        mat_gray = ReflectNode("EffectMaterialData2", 0, values=[val("_materialName", "String", b"EffectUberStandard", 1)], children=[
            ("_parameters", (tex_param("_textureEmissive", "effect/texture/pafx_water_splash_middle_001a_4x4_grayscale.dds"),)),
            ("_permutations", (perm("USE_4CHANNEL", 1),)),
        ])
        rd_gray = ReflectNode("EmitterRenderData", 0, values=[
            val("_sequenceCountX", "int", struct.pack("<i", 4)),
            val("_sequenceCountY", "int", struct.pack("<i", 4)),
        ])
        node_gray = ReflectNode("EmitterData", 0, children=[("_effectMaterialData2", mat_gray), ("_renderData", rd_gray)])
        ep_gray = _emitter_preview("gray", [_Source(node_gray, EmitterLayout())], {}, [])
        self.assertEqual(ep_gray.texture_channels, 1)
        self.assertEqual(ep_gray.sequence, (4, 4))
        self.assertEqual(ep_gray.loop_count, 1)
        self.assertFalse(ep_gray.loop)

        # 2) Explicit _blendMode=3 with zero emissive/brightness sets blend="alpha", uses_base_colour=True, lit_smoke=True
        mat_opaque = ReflectNode("EffectMaterialData2", 0, values=[val("_materialName", "String", b"EffectUberStandard", 1)], children=[
            ("_parameters", (tex_param("_textureEmissive", "effect/texture/smoke.dds"),)),
        ])
        rd_opaque = ReflectNode("EmitterRenderData", 0, values=[
            val("_blendMode", "int", struct.pack("<i", 3)),
            val("_emissiveColor", "float3", struct.pack("<3f", 0.0, 0.0, 0.0)),
            val("_emissiveBrightness", "float", struct.pack("<f", 0.0)),
            val("_color", "float3", struct.pack("<3f", 0.4, 0.5, 0.6)),
            val("_brightness", "float", struct.pack("<f", 1.0)),
        ])
        node_opaque = ReflectNode("EmitterData", 0, children=[("_effectMaterialData2", mat_opaque), ("_renderData", rd_opaque)])
        ep_opaque = _emitter_preview("smoke_opaque", [_Source(node_opaque, EmitterLayout())], {}, [])
        self.assertEqual(ep_opaque.blend, "alpha")
        self.assertEqual(ep_opaque.blend_mode, 3)
        self.assertTrue(ep_opaque.lit_smoke)
        for got, expected in zip(ep_opaque.color_over_life[0], (0.4, 0.5, 0.6)):
            self.assertAlmostEqual(got, expected, places=5)

        # 3) Sentinel _loopCount=0x07FFFFFF -> loop=True
        sp_sent = ReflectNode("EmitterSpawnData", 0, values=[val("_loopCount", "int", struct.pack("<i", 0x07FFFFFF))])
        ep_sent = _emitter_preview("sent", [_Source(ReflectNode("EmitterData", 0, children=[("_spawnData", sp_sent)]), EmitterLayout())], {}, [])
        self.assertTrue(ep_sent.loop)

        # 4) distortion_only sets flag and defaults secondary["scene_distortion"] = 0.25
        mat_dist = ReflectNode("EffectMaterialData2", 0, values=[val("_materialName", "String", b"EffectDistortion", 1)], children=[
            ("_parameters", (tex_param("_textureDistortion", "effect/texture/d.dds"),)),
        ])
        ep_dist = _emitter_preview("dist", [_Source(ReflectNode("EmitterData", 0, children=[("_effectMaterialData2", mat_dist)]), EmitterLayout())], {}, [])
        self.assertTrue(ep_dist.distortion_only)
        self.assertEqual(ep_dist.secondary["scene_distortion"], 0.25)

        # 5) Null _internalEmitterData resolves via emitter_documents in build_effect_preview and emitter_paths_of
        fixtures = Path(__file__).parent / "fixtures" / "effects"
        doc = decode_effect_binary((fixtures / "fx_hit_common_fire_attach_a_loop.pae").read_bytes())
        trail = decode_effect_binary((fixtures / "cdem_last_fire_circle_trail_001a.paem").read_bytes())
        root = copy.deepcopy(doc.root)
        v0 = root.child("_emitterVariationDataArray")[0]
        v0.children = [(k, None if k == "_internalEmitterData" else v) for k, v in v0.children]
        root.children = [(k, (v0,) if k == "_emitterVariationDataArray" else v) for k, v in root.children]
        null_doc = replace(doc, root=root)
        self.assertIn("effect/binary__/emitter/cdem_last_fire_circle_trail_001a.paem", emitter_paths_of(null_doc))
        built = build_effect_preview("null_emb", null_doc, emitter_documents={"custom/cdem_last_fire_circle_trail_001a.paem": trail})
        self.assertEqual(len(built.emitters), 1)
        self.assertEqual(built.emitters[0].name, "emitter/cdem_last_fire_circle_trail_001a")

        # 6) Emitter `_emissiveLightPreset` wins over render preset even without `_overridePresetColor`.
        def make_variation_doc(emitter_preset: str | None) -> object:
            rd_values = [
                val("_overridePresetColor", "bool", b"\x00"),
                val("_renderGroupPreset", "String", b"fx_lightning_beam_01", 1),
            ]
            if emitter_preset is not None:
                rd_values.append(val("_emissiveLightPreset", "String", emitter_preset.encode("utf-8"), 1))
            emb = ReflectNode(
                "EmitterData",
                0,
                values=[val("_renderGroupPreset", "String", b"fx_lightning_beam_01", 1)],
                children=[("_renderData", ReflectNode("EmitterRenderData", 0, values=rd_values))],
            )
            variation = ReflectNode(
                "EmitterVariationData",
                0,
                values=[val("_emitterDataName", "String", b"emitter/cdfx_last_beamextension", 1)],
                children=[("_internalEmitterData", emb)],
            )
            doc_root = ReflectNode("EffectData", 0, children=[("_emitterVariationDataArray", (variation,))])
            return replace(doc, root=doc_root)

        preset_doc = replace(
            doc,
            root=ReflectNode(
                "EmitterRenderGroupData",
                0,
                values=[val("_emissiveLightPreset", "String", b"Lightning", 1)],
            ),
        )
        spark_built = build_effect_preview(
            "shock_light_override",
            make_variation_doc("Spark"),
            preset_documents={"fx_lightning_beam_01": preset_doc},
        )
        self.assertEqual(spark_built.emitters[0].emissive_light_preset, "Spark")
        self.assertEqual(spark_built.emitters[0].emissive_preset_nits, 60000.0)

        inherited_built = build_effect_preview(
            "shock_light_inherit",
            make_variation_doc(None),
            preset_documents={"fx_lightning_beam_01": preset_doc},
        )
        self.assertEqual(inherited_built.emitters[0].emissive_light_preset, "Lightning")
        self.assertEqual(inherited_built.emitters[0].emissive_preset_nits, 1000.0)

        # 7) ParticleSimulationBeamExtension parameters & full scale width for textured beams.
        def mat_float(param_name: str, value: float) -> ReflectNode:
            return ReflectNode(
                "MaterialParameterFloat",
                0,
                values=[
                    val("_name", "String", param_name.encode("utf-8"), 1),
                    val("_value", "float", struct.pack("<f", value)),
                ],
            )

        def mat_tex(param_name: str, path_text: str) -> ReflectNode:
            return ReflectNode(
                "MaterialParameterTexture",
                0,
                values=[val("_name", "String", param_name.encode("utf-8"), 1)],
                children=[
                    (
                        "_value",
                        ReflectNode(
                            "ResourceReferencePath_ITexture",
                            0,
                            values=[val("_path", "String", path_text.encode("utf-8"), 1)],
                        ),
                    )
                ],
            )

        sim_mat = ReflectNode(
            "Material",
            0,
            values=[val("_materialName", "String", b"ParticleSimulationBeamExtension", 1)],
            children=[
                (
                    "_parameters",
                    (
                        mat_float("_limitedCurveLengthMin", 0.5),
                        mat_float("_limitedCurveLengthMax", 1.0),
                        mat_float("_curveHeightMin", 0.4),
                        mat_float("_curveHeightMax", 0.6),
                        mat_float("_curvePower", 0.5),
                        mat_float("_noiseIntensity", 0.4),
                    ),
                )
            ],
        )
        beam_scale_min = struct.pack("<3f", 0.1, 0.1, 0.1)
        beam_scale_max = struct.pack("<3f", 0.2, 0.2, 0.2)
        textured_beam_emb = ReflectNode(
            "EmitterData",
            0,
            children=[
                ("_renderData", ReflectNode("EmitterRenderData", 0, values=[val("_geometryType", "uint", b"\x06\x00\x00\x00")])),
                (
                    "_simulationData",
                    ReflectNode(
                        "EmitterSimulationData",
                        0,
                        values=[
                            val("_scaleMin", "float3", beam_scale_min),
                            val("_scaleMax", "float3", beam_scale_max),
                        ],
                    ),
                ),
                (
                    "_effectMaterialData2",
                    ReflectNode(
                        "Material",
                        0,
                        values=[val("_materialName", "String", b"EffectUberStandard", 1)],
                        children=[("_parameters", (mat_tex("_textureEmissive", "effect/texture/cdfx_lightning_high_001b_smh.dds"),))],
                    ),
                ),
                ("_simulationMaterial", sim_mat),
            ],
        )
        untextured_beam_emb = ReflectNode(
            "EmitterData",
            0,
            children=[
                ("_renderData", ReflectNode("EmitterRenderData", 0, values=[val("_geometryType", "uint", b"\x06\x00\x00\x00")])),
                (
                    "_simulationData",
                    ReflectNode(
                        "EmitterSimulationData",
                        0,
                        values=[
                            val("_scaleMin", "float3", beam_scale_min),
                            val("_scaleMax", "float3", beam_scale_max),
                        ],
                    ),
                ),
            ],
        )
        tex_var = ReflectNode(
            "EmitterVariationData",
            0,
            values=[val("_emitterDataName", "String", b"emitter/cdfx_last_beamextension", 1)],
            children=[("_internalEmitterData", textured_beam_emb)],
        )
        untex_var = ReflectNode(
            "EmitterVariationData",
            0,
            values=[val("_emitterDataName", "String", b"emitter/beam_fallback", 1)],
            children=[("_internalEmitterData", untextured_beam_emb)],
        )
        beam_built = build_effect_preview(
            "shock_beam_extension",
            replace(doc, root=ReflectNode("EffectData", 0, children=[("_emitterVariationDataArray", (tex_var, untex_var))])),
        )
        tex_em, untex_em = beam_built.emitters
        self.assertAlmostEqual(tex_em.beam_width, 0.2, places=4)
        self.assertAlmostEqual(tex_em.beam_length, 0.75, places=4)
        self.assertAlmostEqual(tex_em.beam_curve_height, 0.5, places=4)
        self.assertAlmostEqual(tex_em.beam_curve_power, 0.5, places=4)
        self.assertAlmostEqual(tex_em.beam_jitter, 0.4, places=4)
        self.assertAlmostEqual(untex_em.beam_width, 0.05, places=4)
        payload_data = json.loads(effect_preview_json(beam_built))
        self.assertAlmostEqual(payload_data["emitters"][0]["beam_curve_height"], 0.5, places=4)
        self.assertAlmostEqual(payload_data["emitters"][0]["beam_curve_power"], 0.5, places=4)


class TextureNamingTests(unittest.TestCase):
    """Whether an item draws with its own textures in the effect viewport turns on this,
    and it read only the field a `.pac` family uses. An imported model binds its files
    through the preview attributes instead, so the check found nothing and the item was
    painted flat grey -- the thing the reader asked about twice."""

    def test_every_place_a_submesh_can_name_a_texture_counts(self) -> None:
        from types import SimpleNamespace

        from cdmw.services.effect_placement_preview import mesh_names_textures

        def mesh(**attributes):
            return SimpleNamespace(submeshes=(SimpleNamespace(**attributes),))

        self.assertFalse(mesh_names_textures(mesh(texture="")))
        self.assertFalse(mesh_names_textures(SimpleNamespace(submeshes=())))
        self.assertTrue(mesh_names_textures(mesh(texture="cd_phm_01_sword_0001_base")), "a .pac family's own name")
        self.assertTrue(
            mesh_names_textures(mesh(texture="", preview_texture_path="/imports/axe_baseColor.png")),
            "an imported model binds a file, and leaves the name empty",
        )
        self.assertTrue(mesh_names_textures(mesh(texture="", preview_texture_dds_path="axe.dds")))
        self.assertFalse(mesh_names_textures(mesh(texture="   ", preview_texture_path="  ")), "blank is not a name")

    def test_the_character_frame_rotation_keeps_imported_texture_bindings(self) -> None:
        """The placement scene turns the weapon into the character's hand frame before
        packaging it. Those bindings are runtime SubMesh attributes, so a dataclass-only
        copy used to discard them and leave a neutral weapon in the effect viewport."""

        from cdmw.services.effect_character_reference import rotate_mesh

        blade = _blade()
        blade.submeshes[0].preview_texture_path = "C:/imports/axe_baseColor.png"
        blade.submeshes[0].preview_texture_dds_path = "C:/imports/axe_baseColor.dds"
        turned = rotate_mesh(
            blade,
            (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, -1.0, 0.0),
        )

        self.assertEqual(turned.submeshes[0].preview_texture_path, "C:/imports/axe_baseColor.png")
        self.assertEqual(turned.submeshes[0].preview_texture_dds_path, "C:/imports/axe_baseColor.dds")


class ViewerParticleLayerContractTests(unittest.TestCase):
    """The resident Rust preview consumes the effect schema the package writes."""

    ROOT = (
        Path(__file__).resolve().parents[1]
        / "tools"
        / "rust_mesh_lab"
        / "apps"
        / "cdmw_mesh_lab"
        / "src"
    )

    def test_the_viewer_reads_the_description_and_announces_the_capability(self) -> None:
        runtime = (self.ROOT / "cdmw_preview.rs").read_text(encoding="utf-8")
        simulation = (self.ROOT / "preview_effects.rs").read_text(encoding="utf-8").split("#[cfg(test)]\nmod tests", 1)[0]
        # Mass metadata does not scale authored force; Rust's low-mass torch test owns that behavior.
        for key in ("bursts_per_second", "life", "spawn", "spread", "points", "force", "damping", "speed_limit", "scale", "rotation",
                    "scale_over_life", "alpha_over_life", "color_over_life", "emissive_color", "beam_width", "beam_length", "beam_axis",
                    "simulation_speed", "sequence", "velocity_stretch", "texture", "blend", "infinite_life", "repeat_curves"):
            self.assertTrue(f'"{key}"' in simulation, key)
        self.assertTrue("fn effect_emitter_billboards_with_limit" in simulation)
        self.assertIn('"effect_particle_preview_v1"', runtime)
        self.assertTrue("max_particles_per_emitter" in simulation)
        self.assertTrue("max_instances_per_emitter" in simulation)

    def test_effect_output_is_deterministic_and_resource_bounded_in_rust(self) -> None:
        runtime = (self.ROOT / "cdmw_preview.rs").read_text(encoding="utf-8")
        self.assertIn(
            "effect_simulation_consumes_the_complete_emitter_shape_with_bounded_output",
            runtime,
        )
        self.assertIn("assert_eq!(first, repeated)", runtime)
        self.assertTrue("first.len() <= 256" in runtime)

    def test_the_simulation_can_be_held_where_it_is(self) -> None:
        """Pausing is not hiding: the particles stay drawn and stop moving, which is the
        only way to read where one of them actually is."""

        runtime = (self.ROOT / "cdmw_preview.rs").read_text(encoding="utf-8")
        self.assertIn('display.get("effect_particles_paused")', runtime)
        self.assertIn("self.effect_clock.sample(paused)", runtime)
        self.assertIn("if !paused", runtime)
        self.assertNotIn("if paused {\n            0.75", runtime)

    def test_a_viewport_backdrop_is_an_override_not_a_quality_field(self) -> None:
        """The host sets a colour override from the reader's remembered preference before
        its first frame, and `_backgroundColorOverride ?? settings.BackgroundColor` means
        that override wins. A backdrop sent in the quality payload changed nothing at all;
        it has to arrive as an override too."""

        runtime = (self.ROOT / "cdmw_preview.rs").read_text(encoding="utf-8")
        self.assertIn('"viewport_background_color"', runtime)
        self.assertIn("renderer.set_clear_colour(background)", runtime)

        from cdmw.ui.preview.dotnet_host import DotNetPreviewHostFrame

        source = inspect.getsource(DotNetPreviewHostFrame.set_viewport_backdrop)
        self.assertIn('display["viewport_background_color"]', source)
        self.assertNotIn("d3d11_background_color", source, "the quality field is the one that did nothing")

class HostPlacementMatrixTests(unittest.TestCase):
    """The host's placement numbers reach the helper as the editable role's model matrix."""

    def test_the_placement_composes_the_editable_model_matrix_and_bounds(self) -> None:
        from cdmw.ui.preview.dotnet_host import _apply_placement_to_editable_role, _placement_matrix

        matrix = _placement_matrix((1.0, 2.0, 3.0), (0.0, 0.0, 0.0), (0.2, 0.2, 0.2))
        self.assertEqual([round(v, 6) for v in matrix], [0.2, 0, 0, 0, 0, 0.2, 0, 0, 0, 0, 0.2, 0, 1.0, 2.0, 3.0, 1.0])
        scene = {"roles": {"editable": {"model_matrix": [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0], "world_bounds": {"min": [-1, -1, -1], "max": [1, 1, 1]}}}}
        _apply_placement_to_editable_role(scene, {"translation": (0.0, 0.0, 0.5), "rotation_degrees": (0.0, 0.0, 0.0), "scale": (0.5, 0.5, 0.5)})
        editable = scene["roles"]["editable"]
        self.assertEqual([round(v, 6) for v in editable["model_matrix"]][12:15], [0.0, 0.0, 0.5])
        self.assertEqual([round(v, 6) for v in editable["world_bounds"]["min"]], [-0.5, -0.5, 0.0])
        self.assertEqual([round(v, 6) for v in editable["world_bounds"]["max"]], [0.5, 0.5, 1.0])
        # a second placement starts from the remembered local bounds, not the moved ones
        _apply_placement_to_editable_role(scene, {"translation": (0.0, 0.0, 0.0), "rotation_degrees": (0.0, 0.0, 0.0), "scale": (1.0, 1.0, 1.0)})
        self.assertEqual([round(v, 6) for v in scene["roles"]["editable"]["world_bounds"]["max"]], [1.0, 1.0, 1.0])
        # a scene without the role is left alone
        _apply_placement_to_editable_role({}, {"translation": (0, 0, 0), "rotation_degrees": (0, 0, 0), "scale": (1, 1, 1)})


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_a_reach_that_dwarfs_the_item_starts_hidden(self) -> None:
        """A frame around a one-metre sword helps; a frame twenty metres across is a pair
        of columns crossing the view with the item a speck between them. Effects built for
        bosses reach that far, so their frame starts hidden and the label says why."""

        from cdmw.ui.new_item.effect_placement_dialog import EffectPlacementDialog

        near = EffectPlacementDialog(
            None, item_mesh=_blade(), box_min=(-0.5, -0.5, -0.5), box_max=(0.5, 0.5, 0.5),
            scale=1.0, effect_label="fx_small", host_factory=lambda parent: None,
        )
        try:
            self.assertTrue(near.show_reach.isChecked(), "a sword-sized reach is worth drawing")
            self.assertNotIn("starts hidden", near.size_label.text())
        finally:
            near.close()
        far = EffectPlacementDialog(
            None, item_mesh=_blade(), box_min=(-10.8, -9.6, -10.8), box_max=(9.8, 17.0, 10.4),
            scale=1.0, effect_label="fx_boss", host_factory=lambda parent: None,
        )
        try:
            self.assertFalse(far.show_reach.isChecked())
            self.assertIn("24.2x the item", far.size_label.text())
            self.assertIn("starts hidden", far.size_label.text())
        finally:
            far.close()

    def test_without_a_viewport_the_numbers_and_deltas_still_work(self) -> None:
        from cdmw.ui.new_item.effect_placement_dialog import EffectPlacementDialog

        dialog = EffectPlacementDialog(
            None, item_mesh=_blade(), box_min=(-1.0, -1.0, -1.0), box_max=(1.0, 1.0, 1.0),
            offset=(0.0, 0.0, 0.1), scale=0.5, effect_label="fx_test", host_factory=lambda parent: None,
            effect_preview=_fire_preview(),
        )
        try:
            self.assertIsNone(dialog.host)
            self.assertTrue(dialog.emitters_toggle.isVisibleTo(dialog), "the emitters are folded under a toggle")
            self.assertIn("cdem_last_fire_circle_trail_001a: billboard", dialog.emitters_label.text())
            # short by design: the panel carried four lines of this above the controls
            self.assertIn("Reach at 0.50: 1.0 x 1.0 x 1.0 m", dialog.size_label.text())
            self.assertIn("the item", dialog.size_label.text(), "the reach is told against the item's own length")
            self.assertIn("The effect's own reach is 2.00 x 2.00 x 2.00 m", dialog.size_label.toolTip())
            dialog.apply_deltas((0.0, 0.0, 0.2))
            self.assertEqual(dialog.offset, (0.0, 0.0, 0.3))
            dialog.apply_deltas((0.0, 0.0, 0.0), (0.1, 0.1, 0.1))
            self.assertAlmostEqual(dialog.scale, 0.6)
            self.assertIn("Reach at 0.60: 1.2 x 1.2 x 1.2 m", dialog.size_label.text())
            dialog.scale_spin.setValue(0.25)
            dialog.offset_spins[1].setValue(-0.05)
            self.assertEqual(dialog.scale, 0.25)
            self.assertEqual(dialog.offset, (0.0, -0.05, 0.3))
        finally:
            dialog.done(0)


if __name__ == "__main__":
    unittest.main()
