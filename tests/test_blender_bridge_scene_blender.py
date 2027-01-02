"""Real Blender in `--background`: pieces, fixes, weights, compare, clipping and outfits in one scene.

Set CDMW_TEST_BLENDER_EXE; without it these skip, and a skip is not a pass.
"""

from __future__ import annotations

import json
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from tests.blender_bridge_helpers import ADDON_PARENT, blender_executable, publish_link

DRIVER = Path(__file__).with_name("blender_bridge_scene_driver.py")
ARMOR = "character/model/1_pc/1_phm/armor/"
UPPER, LOWER, GLOVES = (f"{ARMOR}cd_phm_00_{slot}_0001.pac" for slot in ("ub", "lb", "hand"))
FOREIGN = "character/model/1_pc/2_phw/armor/cd_phw_00_ub_0001.pac"


@pytest.fixture
def cdmw(tmp_path):
    """CDMW's hub over a small archive with armor for two characters and one outfit."""

    blender_executable()
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.outfits import parse_worn_items
    from tests.test_blender_bridge_bodies import FakeIndex, _archive, _body_pac

    bodies, index = _archive(tmp_path)
    files = {**index.files, **dict.fromkeys((UPPER, LOWER, GLOVES, FOREIGN), _body_pac())}
    index = FakeIndex(files)
    bodies = ArchiveBodies(index=index, read_entry=lambda entry: index.files[entry.path])
    bodies._dmm_library = lambda: None
    worn = parse_worn_items([
        {"item_id": 1, "internal_name": "Solas_PlateArmor_Armor", "display_name": "Solas Plate Armor",
         "equip_type": "Upperbody", "pac_files": [Path(UPPER).name]},
        {"item_id": 2, "internal_name": "Solas_PlateArmor_Gloves", "display_name": "Solas Plate Gloves",
         "equip_type": "Hand", "pac_files": [Path(GLOVES).name]},
    ])

    class Names:
        def worn_items(self):
            return worn

        def display_name_for(self, _path):
            return ""

        def search_maps(self):
            return {}, {}

    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets,
                           catalog=ArchiveMeshCatalog(bodies, name_resolver=Names()), alive=lambda _pid: True)
    yield hub
    hub.close()


def in_blender(root: Path, code: str, *, hub=None, beside=None, startup_scene=False, **names) -> None:
    """Run `code` in a background Blender, with CDMW answering when the test has a hub."""

    script, job, log = root / "scene.py", root / "job.json", root / "blender.log"
    script.write_text(textwrap.dedent(code), encoding="utf-8")
    job.write_text(json.dumps({
        "addon_parent": str(ADDON_PARENT), "script": str(script), "names": names,
        "link_root": str(hub.link.root) if hub else "", "link_id": hub.link.link_id if hub else "",
        "startup_scene": startup_scene,
    }), encoding="utf-8")
    with log.open("wb") as output:
        process = subprocess.Popen([blender_executable(), "--background", "--factory-startup", "--python-exit-code",
                                    "31", "--python", str(DRIVER), "--", str(job)],
                                   stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 100
            while process.poll() is None and time.monotonic() < deadline:
                if hub is not None:
                    hub.poll()
                if beside is not None:
                    beside()
                time.sleep(0.02)
        finally:
            if process.poll() is None:
                process.kill()  # only the Blender this test started
            process.wait(timeout=10)
    text = log.read_text(encoding="utf-8", errors="replace")
    assert process.returncode == 0 and "SCENE TEST FINISHED" in text, text[-3000:]


# -- pieces from the game ---------------------------------------------------------------

def test_the_cube_of_an_empty_blender_is_never_the_artists_work(tmp_path, cdmw):
    in_blender(tmp_path, """
        cube = bpy.data.objects["Cube"]
        assert blender_io.is_startup_cube(cube)
        pull(UPPER)
        assert [row.kind for row in pieces.rows()] == ["game"], [row.label for row in pieces.rows()]

        # Select All takes the cube along; it is still no part of the piece.
        select(cube, *parts())
        pieces.refresh(force=True)
        assert [(row.kind, row.extras) for row in pieces.rows()] == [("game", ())]
        select(cube)
        assert hub.own_models() == [] and hub.detect_export_context()["kind"] == "mesh_edit"

        # Changed, or added by hand, it counts like any other mesh.
        cube.location.z = 1.0
        bpy.context.view_layer.update()
        assert hub.own_models() == [cube]
        cube.location.z = 0.0
        cube.data.vertices[0].co.z += 0.5
        bpy.context.view_layer.update()
        pieces.refresh(force=True)
        assert [row.kind for row in pieces.rows()] == ["game", "model"]
        bpy.data.objects.remove(cube)
        bpy.ops.mesh.primitive_cube_add()
        assert not blender_io.is_startup_cube(bpy.context.object)
    """, hub=cdmw, startup_scene=True, UPPER=UPPER)


def test_pieces_share_one_rig_and_an_edit_survives_the_same_import(tmp_path, cdmw):
    in_blender(tmp_path, """
        pull(UPPER); pull(LOWER)
        assert len(hub.pulled_assets) == 2 and len(rigs()) == 1, [rig.name for rig in rigs()]
        assert rigs()[0].name == "Kliff Rig"
        assert all(obj.find_armature() is rigs()[0] for obj in parts())
        pull(FOREIGN)
        assert len(rigs()) == 1, "the fixture gives both characters the same skeleton"

        upper = next(asset for asset, row in hub.pulled_assets.items() if "ub" in row["stem"])
        piece = parts(upper)[0]
        untouched, count = points(piece), len(parts())
        assert hub.dirty_assets() == []
        piece.data.vertices[0].co.z += 0.05
        piece.data.update()
        edited = points(piece)

        pull(UPPER)
        assert points(parts(upper)[0]) == edited and len(parts()) == count, "the edit was overwritten"
        assert hub.notice, "nothing says why the piece did not change"

        pull(UPPER, on_existing="copy")
        assert len(parts()) == count + 1 and points(parts(upper)[0]) == edited
        copy = (set(hub.pulled_assets) - {upper}).pop() if len(hub.pulled_assets) == 2 else next(
            asset for asset in hub.pulled_assets if asset != upper and "ub" in asset and points(parts(asset)[0]) == untouched
            and hub.pulled_assets[asset]["source_path"] == UPPER)
        assert copy != upper and len(rigs()) == 1

        pull(UPPER, on_existing="replace")
        assert points(parts(upper)[0]) == untouched and len(parts()) == count + 1
        assert upper not in hub.dirty_assets()

        # The same while the piece is open in Edit Mode: it opens again, with nothing else in it.
        select(parts(upper)[0])
        bpy.ops.object.mode_set(mode="EDIT")
        pull(UPPER, on_existing="replace")
        editing = [obj.name for obj in bpy.context.view_layer.objects if obj.mode == "EDIT"]
        assert hub.last_error == "" and editing == [parts(upper)[0].name], (bpy.context.mode, editing, [obj.name for obj in parts()])
    """, hub=cdmw, UPPER=UPPER, LOWER=LOWER, FOREIGN=FOREIGN)


def test_a_rig_is_shared_only_when_every_bone_matches(tmp_path):
    in_blender(tmp_path, """
        first, same = rig_with("Hip", "Spine"), rig_with("Hip", "Spine")
        assert shared_rig.same_rig(first, same) and shared_rig.find_match(same) is first
        same.location.x = 0.5
        bpy.context.view_layer.update()
        assert not shared_rig.same_rig(first, same), "it stands somewhere else"
        assert not shared_rig.same_rig(first, rig_with("Hip", "Neck"))
        assert not shared_rig.same_rig(first, rig_with("Hip", "Spine", "Neck"))
        first["cdmw_reference"] = True
        assert shared_rig.find_match(rig_with("Hip", "Spine")) is None, "a reference body's rig is not the artist's"
        assert shared_rig.rig_name("character/model/1_pc/5_pom/nude/x.pac") == "Oongka Rig"
        assert shared_rig.rig_name("object/cd_door_01.pac") == "cd_door_01 Rig"
    """)


def test_connected_bones_are_drawn_to_their_children_and_change_nothing_real(tmp_path):
    in_blender(tmp_path, """
        import math
        from mathutils import Matrix, Vector

        # Bones that point sideways, as the game's do, with a body that forks and a face full of end bones.
        rig = rig_with("Hip")
        bpy.ops.object.mode_set(mode="EDIT")
        def add(name, parent, *head):
            bone = rig.data.edit_bones.new(name)
            bone.head, bone.tail = head, (head[0] + 0.1, head[1], head[2])
            bone.parent = rig.data.edit_bones[parent]
        add("Same Place", "Hip", 0, 0, 0)
        add("Spine", "Same Place", 0, 0, 1)
        for side, x in (("L", 0.3), ("R", -0.3)):
            add(f"{side} Arm", "Spine", x, 0, 1.5)
            add(f"{side} Hand", f"{side} Arm", 3 * x, 0, 1.5)
        add("Spine Helper", "Spine", 0, 0.2, 1.2)
        add("Head", "Spine", 0, 0, 1.8)
        for number in range(6):
            add(f"Face {number}", "Head", number / 50, 0, 1.9)
        bpy.ops.object.mode_set(mode="OBJECT")
        worn = grid("Shirt", cdmw_part_index=0, cdmw_asset_id="a", cdmw_link_id="x")
        worn.vertex_groups.new(name="Spine").add(range(25), 1.0, "REPLACE")
        worn.modifiers.new("Armature", "ARMATURE").object = rig
        worn.parent = rig
        own = bpy.data.objects.new("Artist's shape", bpy.data.meshes.new("Artist's shape"))
        rig.pose.bones["L Hand"].custom_shape = own

        def files(tag):
            rig.animation_data_clear()
            rig.pose.bones["Spine"].rotation_mode = "QUATERNION"
            for frame, turn in ((0, 0.0), (10, 0.5)):
                rig.pose.bones["Spine"].rotation_quaternion = (math.cos(turn), math.sin(turn), 0, 0)
                rig.pose.bones["Spine"].keyframe_insert("rotation_quaternion", frame=frame)
            bpy.context.scene.frame_set(0)
            model, clip = Path(folder) / f"{tag}-model.glb", Path(folder) / f"{tag}-clip.glb"
            blender_io.export_parts([worn], model)
            blender_io.export_animation([rig], clip)
            return model.read_bytes(), clip.read_bytes()

        from pathlib import Path
        rest = {bone.name: (bone.matrix_local.copy(), bone.length) for bone in rig.data.bones}
        before = files("stick")
        objects, meshes = len(bpy.data.objects), len(bpy.data.meshes)
        blender_io.set_rig_display_type(rig, "CONNECTED")
        assert bone_shapes.is_connected(rig)
        assert {bone.name: (bone.matrix_local.copy(), bone.length) for bone in rig.data.bones} == rest
        assert files("connected") == before, "the drawing got into what goes back to CDMW"

        # In any pose, a line ends where the child bone starts.
        bpy.context.scene.frame_set(10)
        rig.pose.bones["L Arm"].matrix_basis = Matrix.Rotation(0.7, 4, "Y")
        bpy.context.view_layer.update()
        def ends(name):
            bone = rig.pose.bones[name]
            assert not bone.use_custom_shape_bone_size
            shape = bone.custom_shape.data
            assert len(shape.vertices[0].co) == 3 and shape.vertices[0].co.length == 0
            return [bone.matrix @ vertex.co for vertex in shape.vertices[1:]]
        def reaches(name, *children):
            found = ends(name)
            return len(found) == len(children) and all(
                (point - rig.pose.bones[child].head).length < 1e-5 for point, child in zip(found, children))
        assert reaches("Same Place", "Spine")
        assert reaches("Spine", "L Arm", "R Arm", "Head"), "it goes on through these, not through its helper"
        assert reaches("L Arm", "L Hand") and reaches("R Arm", "R Hand")

        # Bones without a line share one small mark, and a shape the artist chose stays.
        marks = {rig.pose.bones[name].custom_shape for name in ("Hip", "Head", "R Hand", "Spine Helper", "Face 3")}
        assert len(marks) == 1 and max(marks.pop().dimensions) < 0.05
        assert rig.pose.bones["L Hand"].custom_shape == own

        # Nothing takes the shapes for the artist's meshes.
        shapes = [obj for obj in bpy.data.objects if obj.get(bone_shapes.KEY)]
        assert shapes and not any(obj.name in bpy.context.scene.objects for obj in shapes)
        pieces.refresh(force=True)
        assert not any(set(row.parts) & {obj.name for obj in shapes} for row in pieces.rows())
        assert not set(blender_io.user_models("x")) & set(shapes)

        # Choosing it again does not pile shapes up; the other displays take them away.
        blender_io.set_rig_display_type(rig, "CONNECTED")
        assert len([obj for obj in bpy.data.objects if obj.get(bone_shapes.KEY)]) == len(shapes)
        blender_io.configure_imported_armatures([rig], rig_display="hidden")
        assert rig.hide_get() and bone_shapes.is_connected(rig)
        blender_io.toggle_rig_visibility(rig)
        assert not rig.hide_get()
        for display in ("OCTAHEDRAL", "STICK"):
            blender_io.set_rig_display_type(rig, "CONNECTED")
            blender_io.set_rig_display_type(rig, display)
            assert rig.data.display_type == display and not bone_shapes.is_connected(rig)
            assert (len(bpy.data.objects), len(bpy.data.meshes)) == (objects, meshes)
            assert rig.pose.bones["L Hand"].custom_shape == own
            assert rig.pose.bones["Spine"].use_custom_shape_bone_size
        blender_io.set_rig_display_type(rig, "CONNECTED")
        blender_io.remove_objects([rig])
        assert len(bpy.data.objects) == objects - 1 and len(bpy.data.meshes) == meshes
    """, folder=str(tmp_path))


def test_every_rig_that_arrives_is_drawn_as_chosen(tmp_path, cdmw, monkeypatch):
    # A CDMW from before 3.4 does not know Connected and answers with sticks; the choice made in Blender counts.
    monkeypatch.setattr("cdmw.services.blender_bridge.hub.rig_display_mode", lambda _value: "stick")
    in_blender(tmp_path, """
        def shapes():
            return [obj for obj in bpy.data.objects if obj.get(bone_shapes.KEY)]
        def used():
            return {bone.custom_shape for rig in rigs() for bone in rig.pose.bones} - {None}

        state = bpy.context.scene.cdmw_bridge
        assert state.rig_display == "connected"
        pull(UPPER); pull(LOWER)
        assert len(rigs()) == 1 and bone_shapes.is_connected(rigs()[0])
        assert set(shapes()) == used(), "the rig of the second piece left its shapes behind"
        pieces.refresh(force=True)
        assert [row.kind for row in pieces.rows()] == ["game", "game"], [row.label for row in pieces.rows()]
        assert hub.own_models() == []

        # The choice reaches a rig from Edit in Blender too, which only its pieces give away.
        del rigs()[0]["cdmw_rig"]
        state.rig_display = "octahedral"
        assert rigs()[0].data.display_type == "OCTAHEDRAL" and not shapes()
        rigs()[0]["cdmw_rig"] = True

        # A character's body follows the same choice.
        for obj in [*parts(), *rigs()]:
            blender_io.remove_objects([obj])
        hub.pull_rig("Kliff 1_phm")
        wait(lambda: not hub.batch_status()["active"])
        assert hub.last_error == "" and [rig.data.display_type for rig in rigs()] == ["OCTAHEDRAL"] and not shapes()

        # The numbers a saved .blend holds still mean the same.
        items = state.bl_rna.properties["rig_display"].enum_items
        assert {item.identifier: item.value for item in items} == {
            "stick": 0, "hidden": 1, "octahedral": 2, "connected": 3}
    """, hub=cdmw, UPPER=UPPER, LOWER=LOWER)


def test_an_outfit_arrives_piece_by_piece_under_its_item_names(tmp_path, cdmw):
    in_blender(tmp_path, """
        hub.request_search("outfit", "solas", category="sets")
        wait(lambda: not hub.search_pending)
        assert [row["display_name"] for row in hub.search_results] == [
            "Solas Plate", "Solas Plate Armor", "Solas Plate Gloves"], hub.search_results
        pull(hub.search_results[0]["path"], kind="outfit")
        assert hub.last_error == "" and hub.batch_done == hub.batch_total == 2
        assert sorted(row["display_name"] for row in hub.pulled_assets.values()) == [
            "Solas Plate Armor", "Solas Plate Gloves"]
        assert len(rigs()) == 1 and len({obj.users_collection[0].name for obj in parts()}) == 2
        # Build Mod offers one name for the whole outfit, so its pieces go into one mod.
        from cdmw_blender_bridge import ui
        names = {ui._mod_name(hub.detect_export_context(piece)) for piece in hub.pulled_assets}
        assert names == {"Solas Plate"}, names
        pull("outfit:1+99", kind="outfit")
        assert "no longer" in hub.last_error and len(hub.pulled_assets) == 2
    """, hub=cdmw)


def test_an_ai_connection_reads_adds_compares_and_restores(tmp_path, cdmw):
    steps = [
        ("report", {}), ("add", {"path": UPPER, "load_textures": False}), ("report", {}), ("fit", {}),
        ("add", {"path": "Kliff", "kind": "body"}), ("report", {}), ("fit", {"poses": True}),
        ("show", {"original": True, "clipping": True}), ("show", {"original": False, "clipping": False}),
        ("show", {"rig_display": "octahedral"}), ("restore", {}), ("restore", {"piece": "nothing"}), ("show", {}), ("add", {}),
        ("add", {"path": UPPER, "on_existing": "merge"}), ("add", {"path": "Nobody", "kind": "body"}),
        ("show", {"rig_display": "dotted"}),
    ]
    answers, waiting = [], {}

    def ask():
        if waiting:
            answer = cdmw.take_scene_report(waiting["id"])
            if answer is None:
                return
            busy = answer.get("ok") and waiting["action"] == "report" and answer["result"]["importing"]["active"]
            waiting.clear()
            if not busy:
                answers.append(answer)
        if len(answers) < len(steps) and cdmw.link.status.state == "connected":
            action, arguments = steps[len(answers)]
            waiting.update(id=cdmw.request_scene(action, arguments), action=action)

    in_blender(tmp_path, """
        from cdmw_blender_bridge import remote
        seen = []
        run = remote.run
        remote.run = lambda *given: seen.append(1) or run(*given)
        wait(lambda: hub.pulled_assets, 40)
        piece = parts()[0]
        untouched = points(piece)
        piece.data.vertices[0].co.z += 0.05
        piece.data.update()
        # Every command after the first import: three more reports at most while something still loads.
        limit = 0
        while limit < 150 and not blender_io.bpy.context.scene.get("done"):
            hub.pump()
            limit = limit + 1 if points(parts()[0]) == untouched else 0
            __import__("time").sleep(0.02)
        assert points(parts()[0]) == untouched and not originals.ghosts() and not clipping.is_on()
    """, hub=cdmw, beside=ask)

    from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import SCENE_ACTIONS

    assert {action for action, _arguments in steps} == set(SCENE_ACTIONS)
    empty, added, one, fit, body_added, two, posed, shown, hidden, drawn, restored, *refused = answers
    assert empty["result"]["pieces"] == [] and empty["result"]["bodies"] == []
    assert added["ok"] and [piece["source_path"] for piece in one["result"]["pieces"]] == [UPPER]
    assert fit["result"]["pieces"][0]["moved"] == 1 and "Add Kliff" in fit["result"]["note"]
    assert body_added["ok"] and two["result"]["bodies"]
    assert "body_points_through" in posed["result"] and set(posed["result"]["by_pose"]) == set(two["result"]["poses"])
    assert shown["result"]["original_shown"]["shown"] and shown["result"]["clipping_shown"]
    assert not hidden["result"]["original_shown"]["shown"] and not hidden["result"]["clipping_shown"]
    assert empty["result"]["rig_display"] == "connected"
    assert drawn["result"] == {"rig_display": "octahedral"}
    assert restored["result"]["meshes"] == 1
    assert len(refused) == 6 and all(not answer["ok"] and answer["error"] for answer in refused), refused


# -- fixes --------------------------------------------------------------------------------

def test_fixes_keep_the_shape_that_is_on_screen(tmp_path):
    in_blender(tmp_path, """
        def seen(obj):
            bpy.context.view_layer.update()
            shape = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
            return [tuple(round(value, 4) for value in vertex.co) for vertex in shape.vertices]

        obj = grid("Shirt")
        obj.shape_key_add(name="Basis")
        for name, value in (("Wide", 0.5), ("Off", 0.0), ("Tall", 1.0)):
            key = obj.shape_key_add(name=name, from_mix=False)
            key.data[0].co.z += 0.1
            key.value = value
        before = seen(obj)
        assert autofix.run_fixer("bake_shape_keys", [obj], {}, confirmed=True)["total"] == 2
        assert seen(obj) == before and points(obj)[0][2] == 0.15
        assert [key.name for key in obj.data.shape_keys.key_blocks] == ["Basis", "Off"]
        obj.data.shape_keys.key_blocks["Off"].value = 1.0
        assert round(seen(obj)[0][2], 3) == 0.25, "a key that was off still adds its own offset"
        assert autofix.run_fixer("reset_shape_keys", [obj], {}, confirmed=True)["total"] == 1
        assert seen(obj) == before

        obj = grid("Skirt")
        other = grid("Linked")
        other.data = obj.data
        obj.modifiers.new("Subdivide", "SUBSURF").levels = 1
        obj.modifiers.new("Off", "SOLIDIFY").show_viewport = False
        obj.modifiers["Off"].show_render = False
        before = seen(obj)
        assert autofix.run_fixer("apply_topology_modifiers", [obj], {}, confirmed=True)["total"] == 1
        assert [tuple(round(value, 4) for value in row) for row in points(obj)] == before and len(before) == 81
        assert len(other.data.vertices) == 25, "another object that shared the mesh changed as well"
        assert [modifier.name for modifier in obj.modifiers] == ["Off"]
        for fixer in ("bake_shape_keys", "apply_topology_modifiers", "remove_topology_modifiers"):
            if fixer in autofix.CONFIRM_FIXERS:
                try:
                    autofix.run_fixer(fixer, [obj], {})
                except PermissionError:
                    continue
                raise AssertionError(f"{fixer} did not ask first")
    """)


def test_a_shape_key_that_came_with_the_piece_is_not_an_edit(tmp_path, cdmw):
    in_blender(tmp_path, """
        pull(UPPER)
        piece = parts()[0]
        piece.shape_key_add(name="Basis")
        key = piece.shape_key_add(name="Neutral")
        key.data[0].co.z += 0.1
        key.value = 1.0
        assert "SHAPE_KEY_ACTIVE" in {row["code"] for row in hub.check("edit")["findings"]}
        piece.data[blender_io.SHAPE_VALUES_KEY] = {"Neutral": 1.0}
        assert "SHAPE_KEY_ACTIVE" not in {row["code"] for row in hub.check("edit")["findings"]}
        key.value = 0.4
        assert "SHAPE_KEY_ACTIVE" in {row["code"] for row in hub.check("edit")["findings"]}
    """, hub=cdmw, UPPER=UPPER)


def test_weights_come_from_the_picked_mesh_and_the_active_one_receives_them(tmp_path):
    in_blender(tmp_path, """
        def weighted(name, bone, **tags):
            obj = grid(name, **tags)
            if bone:
                obj.vertex_groups.new(name=bone).add(range(25), 1.0, "REPLACE")
            return obj

        def bones(obj):
            return sorted(group.name for group in obj.vertex_groups)

        sleeve, glove = weighted("Sleeve", ""), weighted("Glove", "Hand", height=0.001)
        body = weighted("Body", "Spine", cdmw_reference=True)
        for active, giver, receiver in ((sleeve, glove, sleeve),):
            select(active, giver)
            assert rig_tools.weight_transfer_pair(bpy.context) == ([receiver], giver)
        rig_tools.transfer_weights([sleeve], glove)
        assert bones(sleeve) == ["Hand"] and bones(glove) == ["Hand"], "the source lost its own weights"
        select(glove, sleeve)
        assert rig_tools.weight_transfer_pair(bpy.context) == ([glove], sleeve)
        select(sleeve)
        assert rig_tools.weight_transfer_pair(bpy.context) == ([sleeve], body)
        assert rig_tools.weight_transfer_pair(bpy.context, glove) == ([sleeve], glove)
        select(sleeve, glove)
        assert rig_tools.weight_transfer_pair(bpy.context, body) == ([sleeve, glove], body)

        # A game piece has weights of its own: only the body may replace them unasked.
        bpy.data.objects.remove(body)
        piece = weighted("Piece", "Hip", cdmw_part_index=0)
        select(piece)
        assert rig_tools.weight_transfer_pair(bpy.context) == ([piece], None)
    """)


def test_flat_faces_become_smooth_without_turning_a_normal(tmp_path):
    in_blender(tmp_path, """
        import bmesh
        mesh = bpy.data.meshes.new("Box")
        cage = bmesh.new()
        bmesh.ops.create_cube(cage, size=1.0)
        cage.to_mesh(mesh)
        assert not any(face.use_smooth for face in mesh.polygons)
        mesh.normals_split_custom_set([(0.6, 0.0, 0.8) if corner % 2 else (0.0, 0.0, 1.0)
                                       for corner in range(len(mesh.loops))])
        before = [tuple(corner.vector) for corner in mesh.corner_normals]
        blender_io._shade_smooth(mesh)
        assert all(face.use_smooth for face in mesh.polygons)
        worst = max(abs(a - b) for left, right in zip(before, mesh.corner_normals) for a, b in zip(left, right.vector))
        assert worst < 1e-3, worst
    """)


# -- compare and body clipping --------------------------------------------------------------

def test_the_original_shows_over_the_edit_follows_the_rig_and_comes_back(tmp_path):
    in_blender(tmp_path, """
        import math
        import numpy as np

        rig = rig_with("Hip", "Spine")
        coat = grid("Coat", height=1.5, cdmw_part_index=0, cdmw_asset_id="coat")
        for name, share in (("Hip", 0.25), ("Spine", 0.75)):
            coat.vertex_groups.new(name=name).add(range(25), share, "REPLACE")
        coat.modifiers.new("Armature", "ARMATURE").object = rig
        coat["cdmw_matrix"] = [value for row in coat.matrix_world for value in row]
        assert not originals.has_original([coat]) and originals.world_shape(coat) is None
        assert originals.remember([coat]) == 1
        untouched = points(coat)

        rig.pose.bones["Spine"].rotation_mode = "XYZ"
        rig.pose.bones["Spine"].rotation_euler.x = math.radians(40)
        bpy.context.view_layer.update()
        blender = clipping._world_triangles(coat, bpy.context.evaluated_depsgraph_get())[0]
        assert np.abs(blender - originals.world_shape(coat)[0]).max() < 1e-5

        coat.data.vertices[3].co.z += 0.2
        coat.data.update()
        coat.vertex_groups["Hip"].remove([0])
        coat.modifiers.new("Smooth", "SMOOTH")
        coat.location.x = 1.0
        found = originals.difference([coat])
        assert (found["vertices"], found["moved"], found["largest_move"]) == (25, 1, 0.2), found
        originals.show([coat], "coat")
        ghost, = originals.show([coat], "coat")
        assert len(originals.ghosts()) == 1 and ghost.hide_select and ghost.find_armature() is rig
        assert points(originals.ghosts()[0]) == untouched
        assert ghost not in blender_io.tagged_parts(), "the see-through copy would be sent to CDMW"

        assert originals.revert([coat]) == 1
        assert points(coat) == untouched and coat.location.x == 0.0
        assert [modifier.type for modifier in coat.modifiers] == ["ARMATURE"]
        assert [round(entry.weight, 2) for entry in coat.data.vertices[0].groups] == [0.25, 0.75]
        assert originals.difference([coat])["moved"] == 0
        assert originals.hide("coat") == 1 and originals.GHOST_COLLECTION not in bpy.data.collections
    """)


def test_only_clipping_the_edit_caused_counts_as_new(tmp_path):
    in_blender(tmp_path, """
        grid("Body", cdmw_reference=True)
        shirt = grid("Shirt", height=0.005, cdmw_part_index=0, cdmw_asset_id="shirt")
        shirt["cdmw_matrix"] = [value for row in shirt.matrix_world for value in row]
        # The game's own shirt already lets one corner of the skin through.
        shirt.data.vertices[0].co.z = -0.005
        originals.remember([shirt])
        found = clipping.measure()
        assert (len(found.points), len(found.before)) == (0, 1), found

        for index in (12, 13):
            shirt.data.vertices[index].co.z = -0.005
        shirt.data.update()
        found = clipping.turn_on()
        assert found.count == 2 and dict(found.by_piece) == {"shirt": 2} and len(found.before) == 1
        select(shirt)
        bpy.ops.object.mode_set(mode="EDIT")
        import bmesh
        cage = bmesh.from_edit_mesh(shirt.data)
        cage.verts.ensure_lookup_table()
        cage.verts[12].co.z = 0.005
        bmesh.update_edit_mesh(shirt.data)
        assert clipping.measure().count == 1, "an edit in Edit Mode is not seen"
        bpy.ops.object.mode_set(mode="OBJECT")
        shirt.hide_set(True)
        assert clipping.measure().count == 0, "a hidden piece covers nothing"
        shirt.hide_set(False)

        # Another layer over the hole covers it, and skin without clothing under it stays quiet.
        grid("Jacket", height=0.03)
        assert clipping.measure().count == 0
        clipping.turn_off()
        assert not clipping.is_on() and clipping.result() is None
    """)


def test_a_check_of_every_pose_ends_in_the_pose_it_started_in(tmp_path, cdmw):
    in_blender(tmp_path, """
        pull(UPPER)
        hub.pull_rig("Kliff 1_phm")
        wait(lambda: not hub.batch_status()["active"])
        names = poses.pose_names(hub.package)
        assert len(names) > 1 and clipping.bodies()
        poses.apply_pose([*parts(), *clipping.bodies()], hub.package, names[-1])
        clipping.turn_on()
        counts = clipping.check_poses(parts(), hub.package)
        assert list(counts) == names and clipping.pose_counts() == counts
        assert poses.active_pose(parts()) == names[-1]
        clipping.note_changed(only_posed=True)
        assert clipping.pose_counts() == counts, "changing the pose threw the counts away"
        clipping.note_changed()
        assert clipping.pose_counts() == {}
    """, hub=cdmw, UPPER=UPPER)


def test_what_cannot_go_back_as_an_edit_is_said_in_blender(tmp_path, cdmw):
    in_blender(tmp_path, """
        import json
        from cdmw_blender_bridge import session as bridge_session

        def refused(route):
            try:
                hub.send_return(route)
            except bridge_session.SendRefused as exc:
                return exc.summary["blocking_codes"]
            return []

        pull(UPPER)
        piece = parts()[0]
        select(piece)
        extra = bpy.data.materials.new("Extra")
        while len(piece.data.materials) < 2:
            piece.data.materials.append(extra)
        piece.data.polygons[0].material_index = 1
        assert "EXTRA_MATERIAL" in refused("edit")
        piece.data.polygons[0].material_index = 0

        # Blender turns every face of a mirrored object around when it exports it.
        piece.scale.x = -1
        bpy.context.view_layer.update()
        assert "TOPOLOGY_CHANGED" in refused("edit")
        piece.scale.x = 1
        bpy.context.view_layer.update()

        piece.data.clear_geometry()
        assert "EMPTY_PART" in refused("edit") and "EMPTY_PART" in refused("replacement")
    """, hub=cdmw, UPPER=UPPER)


def test_a_replacement_without_any_mesh_left_is_refused(tmp_path):
    from tests.test_blender_bridge_blender import _cloth_mesh

    blender_executable()
    raw, mesh = _cloth_mesh()
    link, _prepared = publish_link(tmp_path / "ws", mesh, original_data=raw)
    in_blender(tmp_path, """
        from cdmw_blender_bridge import session as bridge_session

        link = bridge_session.open_link(ROOT, LINK)
        link.pump()
        for obj in parts():
            bpy.data.objects.remove(obj)
        try:
            link.send_return("replacement")
        except bridge_session.SendRefused as exc:
            assert exc.summary["blocking_codes"] == ["PART_MISSING"]
        else:
            raise AssertionError("sent")
    """, ROOT=str(link.root), LINK=link.link_id)
