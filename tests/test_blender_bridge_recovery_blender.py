"""Real Blender in `--background`: edits, animations and the link itself after something went wrong.

Set CDMW_TEST_BLENDER_EXE; without it these skip, and a skip is not a pass.
"""

from __future__ import annotations

import copy
import os
import subprocess
import sys
import time
from pathlib import Path

from tests.blender_bridge_helpers import blender_executable
from tests.test_blender_bridge_scene_blender import LOWER, UPPER, cdmw, in_blender  # noqa: F401

CLIP = "character/motion/1_pc/1_phm/cd_phm_longsword_01_00_normal_move_walkfast_f_weapon_out_000.paa"


class Answering:
    """CDMW's hub with a Mesh Editor that applies every edit, and a list of what happened."""

    def __init__(self, hub) -> None:
        self.hub, self.link, self.events = hub, hub.link, []

    def poll(self) -> None:
        for event in self.hub.poll():
            self.events.append(event)
            if event["kind"] == "hub_mesh_return_ready":
                self.hub.complete_mesh_return(event["seq"], outcome="applied", reasons=[])


# -- edits --------------------------------------------------------------------------------

def test_a_replace_that_fails_keeps_the_edited_piece(tmp_path, cdmw):  # noqa: F811
    in_blender(tmp_path, """
        pull(UPPER)
        piece = parts()[0]
        piece.data.vertices[0].co.z += 0.05
        piece.data.update()
        name, edited, rig, count = piece.name, points(piece), rigs()[0], len(bpy.data.objects)

        load = blender_io.load_asset
        def broken(*args, **kwargs):
            load(*args, **kwargs)
            raise RuntimeError("Error: the disk is full")
        blender_io.load_asset = broken
        pull(UPPER, on_existing="replace")
        blender_io.load_asset = load
        assert "the disk is full" in hub.last_error and "Error:" not in hub.last_error, hub.last_error
        assert [obj.name for obj in parts()] == [name] and points(parts()[0]) == edited, "the edited piece is gone"
        assert rigs() == [rig] and len(bpy.data.objects) == count, "half an import stayed in the scene"
        assert parts()[0].find_armature() is rig and hub.dirty_assets()

        pull(UPPER, on_existing="replace")
        assert points(parts()[0]) != edited and len(bpy.data.objects) == count
    """, hub=cdmw, UPPER=UPPER)


def test_hidden_and_locked_pieces_can_be_sent(tmp_path, cdmw):  # noqa: F811
    in_blender(tmp_path, """
        pull(UPPER); pull(LOWER)
        upper = next(asset for asset, row in hub.pulled_assets.items() if "ub" in row["stem"])
        folder = parts(upper)[0].users_collection[0]

        def layer(of, where=None):
            where = where or bpy.context.view_layer.layer_collection
            if where.collection == of:
                return where
            return next((found for child in where.children if (found := layer(of, child))), None)

        ways = {
            "collection hidden": (folder, "hide_viewport"), "collection locked": (folder, "hide_select"),
            "collection off": (layer(folder), "exclude"), "eye closed": (layer(folder), "hide_viewport"),
            "object hidden": (parts(upper)[0], "hide_viewport"), "object locked": (parts(upper)[0], "hide_select"),
        }
        for name, (owner, setting) in ways.items():
            piece = parts(upper)[0]
            piece.data.vertices[0].co.z += 0.01
            piece.data.update()
            hub.touched.add(upper)
            setattr(owner, setting, True)
            hub.send_return("edit", asset_id=upper)
            assert getattr(owner, setting), f"{name}: sending changed what the artist had set"
            setattr(owner, setting, False)
            wait(lambda: hub.last_result)
            assert hub.last_result["outcome"] == "applied", (name, hub.last_result)
        assert hub.dirty_assets() == []
    """, hub=Answering(cdmw), UPPER=UPPER, LOWER=LOWER)


def test_shape_keys_modifiers_and_groups_count_as_edits(tmp_path, cdmw):  # noqa: F811
    in_blender(tmp_path, """
        pull(UPPER)
        asset, piece = next(iter(hub.pulled_assets)), parts()[0]

        def edited():
            changed = asset in hub.dirty_assets()
            hub.baseline.update(hub._fingerprints())
            return changed

        assert not edited()
        piece.shape_key_add(name="Basis")
        wider = piece.shape_key_add(name="Wider")
        wider.value = 1.0
        edited()
        wider.data[0].co.x += 0.05
        piece.data.update()
        assert edited(), "moving a shape key"
        wider.value = 0.5
        assert edited(), "changing a shape key's value"
        solid = piece.modifiers.new("Solidify", "SOLIDIFY")
        assert edited(), "a new modifier"
        solid.thickness = 0.3
        assert edited(), "a modifier's setting"
        piece.vertex_groups[0].name = "Renamed"
        assert edited(), "a renamed vertex group"
        assert not edited()
    """, hub=cdmw, UPPER=UPPER)


def test_an_edited_piece_that_was_kept_can_be_sent(tmp_path, cdmw):  # noqa: F811
    in_blender(tmp_path, """
        pull(UPPER)
        asset, piece = next(iter(hub.pulled_assets)), parts()[0]
        for step in ("first", "kept"):
            piece.data.vertices[1].co.z += 0.05
            piece.data.update()
            hub.touched.add(asset)
            if step == "kept":
                pull(UPPER, on_existing="keep")
            hub.send_return("edit", asset_id=asset)
            wait(lambda: hub.last_result)
            assert hub.last_result["outcome"] == "applied", (step, hub.last_result)
            assert hub.last_result["piece"] == asset and not hub.waiting_for
    """, hub=Answering(cdmw), UPPER=UPPER)


def test_a_refresh_brings_a_deleted_part_back_and_says_what_it_replaced(tmp_path):
    blender_executable()
    from cdmw.services.blender_bridge.package import write_package
    from tests.blender_bridge_helpers import publish_link
    from tests.test_blender_bridge_blender import _cloth_mesh

    _raw, mesh = _cloth_mesh()
    second = copy.deepcopy(mesh.submeshes[0])
    second.name = "second"
    mesh.submeshes.append(second)
    link, prepared = publish_link(tmp_path / "ws", mesh)
    sidecar = next((link.private_root / "export").glob("*.meta.json"))
    again = tmp_path / "again"

    def cdmw_sends_it_again():
        link.poll()
        if again.exists():
            again.unlink()
            generation = link.next_generation()
            body = write_package(link.root, link.private_root, generation, [prepared], sidecars={"asset": sidecar},
                                 extras={"mesh_revision": 1})
            link.publish_package(body, link.load_package_json(generation), mesh_revision=1)

    in_blender(tmp_path, """
        from pathlib import Path
        import time
        from cdmw_blender_bridge import session
        link = session.open_link(Path(ROOT), LINK)

        def until(done):
            limit = time.monotonic() + 30
            while not done():
                assert time.monotonic() < limit, link.last_error
                link.pump()
                time.sleep(0.02)

        def ask_again():
            before = link.generation
            Path(AGAIN).touch()
            until(lambda: link.generation > before)

        until(lambda: parts())
        names, rig = sorted(obj.name for obj in parts()), rigs()[0]
        assert len(names) == 2
        ask_again()
        assert link.notice == "" and sorted(obj.name for obj in parts()) == names, link.notice

        for deleted in (1, 2):
            for obj in parts()[:deleted]:
                bpy.data.objects.remove(obj)
            link._last_status = 0.0
            link.pump()
            assert (link.sync == "edited_in_blender") == (deleted == 1), link.sync
            ask_again()
            assert sorted(obj.name for obj in parts()) == names, "what was deleted did not come back"
            assert rigs() == [rig] and all(obj.find_armature() is rig for obj in parts()), "a second rig"
            assert ("took the place of your changes" in link.notice) == (deleted == 1), link.notice
            link.notice = ""
        assert link.last_error == ""
    """, beside=cdmw_sends_it_again, ROOT=str(link.root), LINK=link.link_id, AGAIN=str(again))
    link.close()


# -- animations ---------------------------------------------------------------------------

def test_a_clip_plays_on_the_characters_rig_and_comes_back_the_same(tmp_path, cdmw):  # noqa: F811
    from cdmw.modding.skeleton_parser import parse_pab
    from tests.test_blender_bridge_bodies import RIG, _clip, pab_bytes
    from tools.paa_motion import parse_paa
    from tools.paa_motion.gltf_import import import_animation

    answering = Answering(cdmw)
    in_blender(tmp_path, """
        pull(UPPER)
        rig, piece = rigs()[0], parts()[0]
        select(piece)
        def shape():
            bpy.context.view_layer.update()
            return [tuple(round(value, 3) for row in bone.matrix for value in row) for bone in rig.pose.bones]
        still = shape()
        pull(CLIP, kind="animation")
        assert hub.last_error == "" and rigs() == [rig], [other.name for other in rigs()]
        scene = bpy.context.scene
        scene.frame_set((scene.frame_start + scene.frame_end) // 2)
        assert shape() != still, "the clip does not move the rig"
        assert abs((scene.frame_end - scene.frame_start) / scene.render.fps - 1.0) < 0.05
        hub.send_return("animation")
        blender_io.take_off_clip([rig])
        assert rigs() == [rig] and shape() == still, "taking the clip off leaves the pose behind"
    """, hub=answering, UPPER=UPPER, CLIP=CLIP)
    answering.poll()
    sent = [event for event in answering.events if event["kind"] == "hub_animation_return_ready"]
    assert len(sent) == 1, answering.events
    skeleton = parse_pab(pab_bytes(RIG), "phm_01.pab")
    template = parse_paa(_clip(RIG[4][1]), name="walk")
    report = import_animation(Path(sent[0]["glb_path"]), skeleton, template)
    clip = report.clip
    assert abs(clip.duration - template.duration) < 0.02, (clip.duration, template.duration)
    track = next(track for track in clip.tracks if track.name_hash == RIG[4][1])
    turned = track.rotation[0][1]
    expected = template.tracks[0].rotation[0][1]
    assert abs(abs(sum(a * b for a, b in zip(turned, expected))) - 1.0) < 1e-3, (turned, expected)


# -- the link -----------------------------------------------------------------------------

def test_a_package_blender_cannot_open_is_tried_once_and_reported(tmp_path):
    in_blender(tmp_path, """
        import json, time
        from pathlib import Path
        from cdmw_blender_bridge import session
        from cdmw_blender_bridge.core import mailbox, protocol
        link_id = protocol.make_link_id("thing", "deadbeef")
        root = Path(ROOT) / link_id
        cdmw = mailbox.Mailbox(root, link_id, outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
        (root / "one.glb").write_bytes(b"not a glb" * 20)
        (root / "package.json").write_text(json.dumps(
            {"kind": "mesh", "generation": 1, "assets": [{"asset_id": "a", "stem": "a"}], "parts": []}))
        cdmw.send("package_ready", {"generation": 1, "mesh_revision": 1, "files": [
            protocol.file_ref(root, root / "package.json", role="package"),
            protocol.file_ref(root, root / "one.glb", role="asset", asset_id="a")]})
        tries = []
        load = session.BridgeSession._load_package
        session.BridgeSession._load_package = lambda self, body: tries.append(1) or load(self, body)
        link = session.open_link(root, link_id)
        for _ in range(10):
            link.pump()
            time.sleep(0.02)
        assert len(tries) == 1, "the same package was opened again and again"
        assert link.last_error.startswith("Blender could not open what CDMW sent:"), link.last_error
        assert link.state == "connected" and not link.closed
        told = [message["body"] for message in cdmw.receive() if message["type"] == "loaded"]
        assert len(told) == 1 and told[0]["error"] == link.last_error
    """, ROOT=str(tmp_path / "bridge"))


def test_blender_notices_a_cdmw_that_crashed_and_joins_the_next_one(tmp_path, cdmw):  # noqa: F811
    from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    crash, crashed, restart = tmp_path / "crash", [], tmp_path / "restart"
    started = []

    class Crashing(Answering):
        def poll(self):
            if not crash.exists():
                super().poll()
            elif not crashed:
                crashed.append(True)
                mailbox.write_heartbeat(self.link.root, "cdmw", pid=ended.pid, now=time.time() - 600)
            if restart.exists() and not started:
                started.append(BlenderBridgeHub(tmp_path / "ws", resolve_body=cdmw.resolve_body,
                                                list_targets=cdmw.list_targets, catalog=cdmw.catalog,
                                                alive=lambda _pid: True))
            for hub in started:
                hub.poll()

    try:
        in_blender(tmp_path, """
            import time
            from pathlib import Path
            from cdmw_blender_bridge import session, ui
            ui.bridge_root = lambda: Path(ROOT)
            session._maybe_start_daemon = lambda: None

            def until(done, seconds=30):
                limit = time.monotonic() + seconds
                while not done():
                    assert time.monotonic() < limit
                    session.pump_all()
                    time.sleep(0.05)

            pull(UPPER)
            asset = next(iter(hub.pulled_assets))
            Path(CRASH).touch()
            hub.pull_batch([{"kind": "mesh", "path": LOWER, "label": "Lower"}], options={"load_textures": False})
            until(lambda: hub.closed)
            assert session.hub_session() is None and len(parts()) == 1
            assert "ended before this was added: Lower" in session.cut_off_message(), session.cut_off_message()

            Path(RESTART).touch()
            until(lambda: session.hub_session() and session.hub_session().archives_loaded)
            joined = session.hub_session()
            assert joined is not hub and joined.link_id != hub.link_id
            assert list(joined.pulled_assets) == [asset], "the piece in the scene lost its link"
            assert [entry["path"] for entry in joined.failed_pulls] == [LOWER], "Try Again has nothing to try"
        """, hub=Crashing(cdmw), UPPER=UPPER, LOWER=LOWER, ROOT=str(cdmw.link.bridge_root), CRASH=str(crash),
                   RESTART=str(restart))
    finally:
        for hub in started:
            hub.close()


def test_a_second_blender_takes_the_link_and_the_first_one_steps_back(tmp_path, cdmw):  # noqa: F811
    in_blender(tmp_path, """
        import time
        from cdmw_blender_bridge import session
        from cdmw_blender_bridge.core import mailbox
        pull(UPPER)
        sent = hub.mailbox.last_sent
        limit = time.monotonic() + 30
        while not hub.closed:
            assert time.monotonic() < limit, "two Blenders share one link"
            mailbox.write_heartbeat(hub.root, "blender", pid=OTHER, now=time.time())
            hub.pump()
            time.sleep(0.05)
        assert not hub.mailbox.was_sent("goodbye", after=sent), "CDMW would close the other Blender's link"
        assert len(parts()) == 1
    """, hub=cdmw, UPPER=UPPER, OTHER=os.getpid())
