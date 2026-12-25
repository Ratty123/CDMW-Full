"""The Blender Bridge after something went wrong: CDMW's side, without Blender.

A failed request, a message that cannot be read, a slow or restarted Blender, a cancelled apply, a file
with no skeleton of its own: each must leave the link working and the artist's edit where it was.
"""

from __future__ import annotations

import json
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox, protocol
from cdmw.services.blender_bridge.controller import _HubReturnLinkAdapter
from cdmw.services.blender_bridge.link import CdmwLink
from tests.blender_bridge_helpers import FakeBlender, move_glb_vertex
from tests.test_blender_bridge_bodies import RIG, _archive, _body_pac, _clip, pab_bytes
from tests.test_blender_bridge_link import Clock, bridge, exact, fake_blender_exe, run  # noqa: F401
from tests.test_blender_bridge_returns import _send_moved, _working, linked  # noqa: F401
from tests.test_blender_bridge_textures import _send_with_texture

NUDE = "character/model/1_pc/1_phm/nude/cd_phm_00_nude_00_0001.pac"
OTHER_RIG = [(f"Tail {index}", 0xB7000000 + index, parent, position)
             for index, (_name, _hash, parent, position) in enumerate(RIG)]


@pytest.fixture
def hub(tmp_path):
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    bodies, _index = _archive(tmp_path)
    bodies._dmm_library = lambda: None
    made = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets,
                            catalog=ArchiveMeshCatalog(bodies), alive=lambda _pid: True)
    yield made
    made.close()


@pytest.fixture
def joined(hub):
    peer = FakeBlender(hub.link.root, hub.link.link_id)
    peer.hello()
    hub.poll()
    peer.receive()
    return hub, peer


def _body(peer, kind):
    return [message["body"] for message in peer.receive() if message["type"] == kind][-1]


# -- one request that fails ---------------------------------------------------------

@pytest.mark.parametrize("request_type, body, broken, reply", [
    ("search_request", {"request_id": 5, "kind": "mesh", "query": "nude"}, "_answer_search", "search_results"),
    ("preview_request", {"request_id": 5, "kind": "mesh", "path": NUDE}, "_answer_preview_request", "preview_ready"),
    ("export_request", {"request_id": 5, "mode": "live_preview", "route": "edit", "asset_id": "a",
                        "source_path": NUDE}, "_answer_export_request", "export_result"),
    ("asset_pull_request", {"kind": "mesh", "path": NUDE}, "_answer_asset_pull", "package_ready"),
])
def test_a_request_that_fails_is_answered_and_the_next_one_still_works(joined, monkeypatch, request_type, body,
                                                                       broken, reply):
    hub, peer = joined

    def fail(*_args, **_kwargs):
        raise TypeError("the index changed underneath")

    with monkeypatch.context() as patch:
        patch.setattr(hub, broken, fail)
        peer.mailbox.send(request_type, body)
        events = hub.poll()
    assert [event["kind"] for event in events] == ["request_failed"]
    assert "underneath" in events[0]["text"]
    answer = _body(peer, reply)
    assert "underneath" in str(answer.get("error") or answer.get("message"))
    assert answer.get("request_id", 5) == 5

    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": NUDE})
    assert [event["kind"] for event in hub.poll()] == ["asset_sent"]


def test_a_body_that_cannot_be_used_does_not_stop_the_messages_after_it(joined, monkeypatch):
    hub, peer = joined
    take = hub.link._on_message

    def picky(message):
        if message["type"] == "status":
            raise KeyError("dirty")
        return take(message)

    monkeypatch.setattr(hub.link, "_on_message", picky)
    peer.mailbox.send("status", {"dirty": True, "sync": "in_sync", "dirty_assets": []})
    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": NUDE})
    assert [event["kind"] for event in hub.poll()] == ["refused", "asset_sent"]
    assert hub.poll() == [], "the bad message was read again"


# -- messages that cannot be read ----------------------------------------------------

def test_a_message_that_cannot_be_read_costs_that_message_and_not_the_link(joined):
    hub, peer = joined
    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": NUDE})
    bad = peer.root / protocol.TO_CDMW / f"{peer.mailbox.last_sent + 1:08d}-status.json"
    bad.write_bytes(b"{ half a mess")
    kinds = [event["kind"] for event in hub.poll()]
    assert kinds == ["asset_sent", "faulted"], "the request before the bad message was lost"
    assert hub.link.status.state == "faulted"

    closing = _body(peer, "link_closing")
    assert closing["restart"] is True, "Blender is asked to say hello again"
    peer.hello()
    assert "hello" in [event["kind"] for event in hub.poll()]
    assert hub.link.status.state == "connected"
    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": NUDE})
    assert "asset_sent" in [event["kind"] for event in hub.poll()]


def test_the_mailbox_can_go_on_after_a_bad_message(tmp_path):
    link_id = protocol.make_link_id("thing", "deadbeef")
    sender = mailbox.Mailbox(tmp_path, link_id, outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
    reader = mailbox.Mailbox(tmp_path, link_id, outbox=protocol.TO_CDMW, inbox=protocol.TO_BLENDER)
    sender.send("link_closing", {})
    bad = sender.send("link_closing", {})["seq"]
    assert sender.was_sent("link_closing", after=bad - 1) and not sender.was_sent("link_closing", after=bad)
    assert not reader.resume_at("hub_status", after=0) and reader.last_received == 0
    assert reader.resume_at("link_closing", after=0)
    assert [message["seq"] for message in reader.receive()] == [bad]
    sender.send("link_closing", {})
    reader.skip_all()
    assert reader.receive() == []
    sender.send("link_closing", {"restart": True})
    assert [message["body"] for message in reader.receive()] == [{"restart": True}]


def test_messages_sent_from_two_threads_get_their_own_numbers(tmp_path):
    link_id = protocol.make_link_id("thing", "deadbeef")
    sender = mailbox.Mailbox(tmp_path, link_id, outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
    numbers = []

    def send_some():
        numbers.extend(sender.send("link_closing", {})["seq"] for _ in range(15))

    threads = [threading.Thread(target=send_some) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(numbers) == list(range(1, 61))


def test_polling_goes_on_after_a_file_was_locked_for_a_moment(monkeypatch):
    from cdmw.workers import blender_bridge_workers as workers

    class Controller:
        polls = 0

        def poll(self):
            self.polls += 1
            if self.polls <= 2 or 4 <= self.polls <= 3 + workers.FAILURES_BEFORE_REPORT:
                raise PermissionError("locked")
            return [{"kind": "hello"}]

        def state(self, mesh_revision=None):
            return {"link": "connected"}

    controller = Controller()
    worker = workers.BlenderBridgePollWorker(controller, 1, interval=0.001)
    delivered, failed = [], []

    def on_changed(_generation, payload):
        delivered.append(payload["events"])
        if len(delivered) == 2:
            worker.stop()

    worker.changed.connect(on_changed)
    worker.failed.connect(lambda _generation, text: failed.append(text))
    threading.Timer(10, worker.stop).start()
    worker.run()
    assert len(delivered) == 2, "the loop ended with the first error"
    assert failed == ["PermissionError: locked"], "told once, and only when it lasts"


# -- a slow, closed or restarted Blender ------------------------------------------------

def test_a_blender_that_starts_slowly_still_joins(tmp_path):
    clock = Clock()
    link = CdmwLink(tmp_path / "ws", "Body", clock=clock, alive=lambda _pid: True)
    link.begin_export()
    link.mark_launch()
    link.mark_launched(77)
    clock.now += 61
    assert [event["kind"] for event in link.poll()] == ["blender_missing"]
    assert not link.can_start_again(), "a second Blender on one link would take this one's messages"
    peer = FakeBlender(link.root, link.link_id, pid=77)
    peer.hello(now=clock.now)
    assert [event["kind"] for event in link.poll()][0] == "hello" and link.status.state == "connected"


def test_clicking_edit_in_blender_twice_keeps_the_first_blender(tmp_path, exact):  # noqa: F811
    _source, _service, session = exact
    controller, launches = bridge(session, tmp_path / "ws")
    blender = {"_blender": fake_blender_exe(tmp_path)}
    assert run(session, "blender_bridge_edit", blender)["result"]["launched"] is True
    second = run(session, "blender_bridge_edit", blender)["result"]
    assert second["launched"] is False and len(launches) == 1
    assert "still starting" in controller.message
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.receive()
    assert peer.generation == 2, "the Blender that is starting opens the newest mesh"


def test_an_import_that_failed_in_blender_is_told_in_cdmw(tmp_path):
    link = CdmwLink(tmp_path / "ws", "Body", alive=lambda _pid: True)
    link.begin_export()
    link.mark_attach()
    peer = FakeBlender(link.root, link.link_id)
    peer.hello()
    link.poll()
    peer.mailbox.send("loaded", {"generation": 1, "assets": [], "parts": [], "error": "No glTF importer."})
    events = [event for event in link.poll() if event["kind"] != "hello"]
    assert events == [{"kind": "load_failed", "generation": 1, "text": "No glTF importer."}]


# -- edits that must not get lost -------------------------------------------------------

def test_a_piece_blender_kept_can_still_be_sent_after_it_was_added_again(joined):
    hub, peer = joined
    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": NUDE})
    hub.poll()
    peer.receive()
    asset, kept = peer.package["assets"][0]["asset_id"], peer.generation
    edited = move_glb_vertex(peer.original_glb(asset), peer.package["parts"][0]["mesh"], 1, (0.0, 0.0, 0.05))
    # Added again: CDMW sends a newer package, and Blender keeps the edited piece.
    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": NUDE})
    hub.poll()
    peer.receive()
    assert peer.generation > kept
    peer.send_glb(edited, asset_id=asset, generation=kept)
    events = hub.poll()
    assert [event["kind"] for event in events] == ["hub_mesh_return_ready"], events
    assert events[0]["package"]["generation"] == kept


def test_an_edit_of_a_piece_cdmw_no_longer_has_says_what_to_do(joined):
    hub, peer = joined
    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": NUDE})
    hub.poll()
    peer.receive()
    glb = peer.original_glb(peer.package["assets"][0]["asset_id"])
    peer.send_glb(glb, asset_id="gone", source_path="character/model/lost/cd_lost.pac")
    peer.send_glb(glb, asset_id="stranger")
    assert [event["kind"] for event in hub.poll()] == ["refused", "refused"]
    peer.receive()
    lost, stranger = (" ".join(result["reasons"]) for result in peer.results())
    assert "cd_lost.pac" in lost and "Add it to Blender again" in lost
    assert "Add the piece from the CDMW panel first" in stranger


def test_closing_the_mesh_editor_answers_the_edit_under_review(tmp_path):
    link = CdmwLink(tmp_path / "ws", "Body", alive=lambda _pid: True)
    answers = []
    staged = SimpleNamespace(seq=4, route="edit", generation=1)
    adapter = _HubReturnLinkAdapter(link, {}, staged, lambda seq, **result: answers.append((seq, result["outcome"])))
    adapter.close()
    adapter.close()
    assert answers == [(4, "discarded")]


def test_a_cancelled_apply_leaves_the_edit_ready_to_apply(linked, monkeypatch):  # noqa: F811
    from cdmw.services.blender_bridge import controller as module

    _source, _service, session, controller, peer = linked
    before = _working(session).vertices
    _send_moved(peer, controller)
    token = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]["token"]
    stop = threading.Event()

    def cancelled(*_args, **_kwargs):
        stop.set()
        raise RuntimeError("Cancelled.")

    with monkeypatch.context() as patch:
        patch.setattr(module, "apply_staged_edit", cancelled)
        with pytest.raises(RuntimeError, match="Cancelled"):
            controller.apply_return(session, {"token": token}, stop)
    peer.receive()
    assert peer.results() == [] and controller.staged is not None
    run(session, "blender_bridge_apply", {"token": token})
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied" and _working(session).vertices != before


def test_a_texture_with_no_place_does_not_keep_the_shape_from_being_applied(linked, tmp_path):  # noqa: F811
    _source, _service, session, controller, peer = linked
    before = _working(session).vertices
    moved = move_glb_vertex(peer.original_glb(), peer.package["parts"][0]["mesh"], 1, (0.0, 0.0, 0.05))
    _send_with_texture(peer, tmp_path, glb_data=moved)
    controller.poll()
    token = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]["token"]
    context = ("document", {}, {})  # the open mesh has no texture for this material
    with pytest.raises(Exception, match="texture"):
        run(session, "blender_bridge_apply", {"token": token, "_texture_context": context})
    assert "Apply without Textures" in controller.message
    result = run(session, "blender_bridge_apply", {"token": token, "_texture_context": context,
                                                   "skip_textures": True})["result"]
    assert result["blender_bridge_textures"] == []
    assert _working(session).vertices != before
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied"


# -- returns that wait for Mesh Editor ----------------------------------------------------

@pytest.fixture
def handoffs(monkeypatch):
    from cdmw.ui.mesh_editor import blender_bridge_flow as flow

    answers, opened, later = [], [], []
    queue = flow._Hub()
    queue.hub = SimpleNamespace(
        complete_mesh_return=lambda seq, *, outcome, reasons: answers.append((seq, outcome)))
    monkeypatch.setattr(flow, "_HUB", queue)
    monkeypatch.setattr(flow, "_hand_to_mesh_editor", lambda event: opened.append(event["seq"]))
    monkeypatch.setattr(flow, "_emit_hub_status", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(flow.QTimer, "singleShot", lambda delay, call: later.append((delay, call)))
    return SimpleNamespace(queue=queue, answers=answers, opened=opened, later=later, flow=flow)


def test_two_returns_open_one_after_the_other(handoffs):
    queue = handoffs.queue
    assert queue.take_handoff_turn("a.pac", {"seq": 1})
    assert not queue.take_handoff_turn("b.pac", {"seq": 2})
    assert not queue.take_handoff_turn("b.pac", {"seq": 3}), "a newer edit of the piece that waits"
    assert handoffs.answers == [(2, "superseded")]
    assert queue.end_handoff("a.pac") == {"seq": 1}
    delay, start_next = handoffs.later[-1]
    assert delay == 0
    start_next()
    assert handoffs.opened == [3] and handoffs.answers == [(2, "superseded")]


def test_a_newer_edit_of_the_mesh_that_is_opening_takes_the_place_of_the_first(handoffs):
    queue = handoffs.queue
    assert queue.take_handoff_turn("a.pac", {"seq": 1})
    assert not queue.take_handoff_turn("a.pac", {"seq": 2})
    assert handoffs.answers == [(1, "superseded")] and queue.end_handoff("a.pac") == {"seq": 2}


def test_blender_hears_when_mesh_editor_never_opens_the_mesh(handoffs):
    queue = handoffs.queue
    queue.take_handoff_turn("a.pac", {"seq": 1})
    delay, too_slow = handoffs.later[-1]
    assert delay == handoffs.flow.HANDOFF_SECONDS * 1000
    too_slow()
    assert handoffs.answers == [(1, "refused")] and not queue.pending_mesh_handoff
    queue.take_handoff_turn("b.pac", {"seq": 2})
    too_slow()  # the timer of a turn that is over
    assert handoffs.answers == [(1, "refused")] and queue.pending_mesh_handoff


# -- mod folders --------------------------------------------------------------------------

def test_build_mod_adds_to_its_own_folder_and_leaves_any_other_alone(tmp_path):
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter, mod_pieces

    def build(path, data, title="Knight"):
        return BlenderDirectExporter.build_dmm_mod(entries_payloads=[(None, path, data)],
                                                   output_root=tmp_path / "mods", mod_title=title)[0]

    folder = build("character/armor/knight.pac", b"one")
    assert build("character/armor/knight.pac", b"two") == folder
    assert (folder / "character/armor/knight.pac").read_bytes() == b"two"
    # Another piece of the outfit joins the mod, and building one again changes only that one.
    build("character/armor/Other.pac", b"three")
    build("character/armor/knight.pac", b"four")
    assert (folder / "character/armor/knight.pac").read_bytes() == b"four"
    assert (folder / "character/armor/Other.pac").read_bytes() == b"three"
    assert sorted(mod_pieces(folder)) == ["character/armor/Other.pac", "character/armor/knight.pac"]
    listed = json.loads((folder / "cdmw_mod_manifest.json").read_text(encoding="utf-8"))["files"]
    assert [row["size"] for row in listed] == [5, 4]

    # A mod made elsewhere is not CDMW's to change, also when it is for the same piece.
    theirs = tmp_path / "mods" / "Theirs"
    theirs.mkdir()
    (theirs / "manifest.json").write_text(json.dumps({"overrides": ["character/armor/knight.pac"]}))
    with pytest.raises(ValueError, match="already holds a mod for knight.pac. Choose another Mod Name"):
        build("character/armor/knight.pac", b"one", title="Theirs")

    mine = tmp_path / "mods" / "Handmade"
    mine.mkdir()
    (mine / "notes.txt").write_text("not from CDMW")
    with pytest.raises(ValueError, match="already holds other files"):
        build("character/armor/knight.pac", b"one", title="Handmade")
    assert [path.name for path in mine.iterdir()] == ["notes.txt"]


def test_build_mod_packs_the_pieces_of_an_outfit_into_one_archive(tmp_path):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter, mod_pieces
    from cdmw.models import ArchiveEntry

    first, second, material = (
        ArchiveEntry(path=path, pamt_path=tmp_path / "0.pamt", paz_file=tmp_path / "0.paz", offset=0, comp_size=0,
                     orig_size=0, flags=flags, paz_index=0)
        for path, flags in (("character/model/armor/hel_01.pac", 0), ("character/model/armor/foot_01.pac", 2),
                            ("character/modelproperty/armor/hel_01.pac_xml", 0x32)))
    entries = {str(entry.path).lower(): entry for entry in (first, second, material)}

    def build(*rows):
        folder, warnings = BlenderDirectExporter.build_dmm_mod(
            entries_payloads=[(entry, str(entry.path), data) for entry, data in rows],
            output_root=tmp_path / "mods", mod_title="Outfit", entry_for=entries.get)
        assert not warnings
        held = {entry.path: read_archive_entry_data(entry)[0] for entry in parse_archive_pamt(folder / "0036" / "0.pamt")}
        return folder, held

    build((first, b"helmet"), (material, b"its new colours"))
    folder, held = build((second, b"boots"))
    assert held == {first.path: b"helmet", second.path: b"boots", material.path: b"its new colours"}
    assert sorted(mod_pieces(folder)) == sorted([first.path, second.path])

    # Built again without new materials, a piece takes its old ones out of the mod.
    _folder, held = build((first, b"helmet, wider"))
    assert held == {first.path: b"helmet, wider", second.path: b"boots"}


# -- vertices made in Blender ------------------------------------------------------------

def test_a_vertex_made_in_blender_gets_the_number_of_its_nearest_neighbour():
    from cdmw.modding.mesh_interchange_identity import NEW_VERTEX_ID, number_new_vertices

    source = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [5, 5, 0]], dtype=float)
    # A cut edge (no number of its own), an extruded copy of vertex 1, and an original that was moved.
    points = np.array([[0, 0, 0], [1, 0, 0], [0, 1.2, 0], [5, 5, 0], [0.9, 0.05, 0], [4.8, 5, 0]], dtype=float)
    ids = [0, 1, 2, 3, NEW_VERTEX_ID, 1]
    assert number_new_vertices(ids, points, source) == [0, 1, 2, 3, 1, 3]
    # The two copies glTF writes of one vertex on a UV seam keep their number.
    seam = np.vstack([points[:4], points[1]])
    assert number_new_vertices([0, 1, 2, 3, 1], seam, source) == [0, 1, 2, 3, 1]
    assert number_new_vertices([NEW_VERTEX_ID] * 2, source[[3, 0]], source) == [3, 0]


# -- skeletons of files outside the game --------------------------------------------------

def _pac_on(rig):
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette

    return _with_resolvable_bone_palette(_pac_fixture(skinned=True), tuple(row[1] for row in rig))


def _loose(joined, path):
    hub, peer = joined
    peer.mailbox.send("local_import_request", {"path": str(path), "options": {"load_textures": False}})
    events = hub.poll()
    peer.receive()
    return events, peer.package


def test_a_loose_mesh_no_skeleton_fits_comes_without_a_rig(tmp_path, joined):
    monster = tmp_path / "loose" / "cd_m0001_monster.pac"
    monster.parent.mkdir()
    monster.write_bytes(_pac_on(OTHER_RIG))
    events, package = _loose(joined, monster)
    assert [event["kind"] for event in events] == ["asset_sent"]
    assert package["rig_missing"] is True
    assert all(part["weights_omitted"] and not part["skinned"] for part in package["parts"])


def test_a_loose_mesh_takes_the_skeleton_beside_it_that_has_its_bones(tmp_path, joined):
    folder = tmp_path / "loose"
    folder.mkdir()
    (folder / "a_player.pab").write_bytes(pab_bytes(RIG))
    (folder / "b_monster.pab").write_bytes(pab_bytes(OTHER_RIG))
    (folder / "cd_m0001_monster.pac").write_bytes(_pac_on(OTHER_RIG))
    _events, package = _loose(joined, folder / "cd_m0001_monster.pac")
    assert "rig_missing" not in package
    _hub, peer = joined
    names = peer.original_glb(package["assets"][0]["asset_id"])
    assert b"Tail 3" in names and b"Bip01" not in names


def test_a_loose_player_mesh_still_gets_the_player_skeleton(tmp_path, joined):
    armor = tmp_path / "loose" / "cd_phm_00_ub_0001.pac"
    armor.parent.mkdir()
    armor.write_bytes(_body_pac())
    _events, package = _loose(joined, armor)
    assert "rig_missing" not in package and all(part["skinned"] for part in package["parts"])


def test_a_mod_file_with_several_models_says_how_many_it_holds(tmp_path, joined):
    packed = tmp_path / "two.cdmw"
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("files/cd_phm_00_ub_0001.pac", _body_pac())
        archive.writestr("files/cd_phm_00_lb_0001.pac", _body_pac())
        archive.writestr("readme.txt", "two pieces")
    _events, package = _loose(joined, packed)
    assert package["models_in_file"] == 2 and len(package["assets"]) == 1


def test_a_loose_animation_takes_the_skeleton_it_moves_or_says_there_is_none(tmp_path, joined):
    hub, peer = joined
    folder = tmp_path / "loose"
    folder.mkdir()
    clip = folder / "cd_m0001_walk.paa"
    clip.write_bytes(_clip(OTHER_RIG[2][1]))
    peer.mailbox.send("local_import_request", {"path": str(clip)})
    assert [event["kind"] for event in hub.poll()] == ["rig_refused"]
    assert "no skeleton that cd_m0001_walk.paa moves" in _body(peer, "package_ready")["error"]
    (folder / "a_player.pab").write_bytes(pab_bytes(RIG))
    (folder / "b_monster.pab").write_bytes(pab_bytes(OTHER_RIG))
    peer.mailbox.send("local_import_request", {"path": str(clip)})
    assert [event["kind"] for event in hub.poll()] == ["animation_sent"]
    peer.receive()
    assert Path(peer.package["skeleton_path"]).name == "b_monster.pab"


# -- an add-on that does not match -----------------------------------------------------------

def test_cdmw_says_which_side_to_update_when_the_add_on_does_not_match(hub):
    from cdmw.services.blender_bridge import launcher

    ours = launcher.addon_version()
    assert launcher.addon_version_note(ours) == ""
    assert "Install / Update Bridge in Blender" in launcher.addon_version_note("3.0.4")
    assert "Install / Update Bridge in Blender" in launcher.addon_version_note("")
    assert "newer than this CDMW" in launcher.addon_version_note("99.0.0")
    peer = mailbox.Mailbox(hub.link.root, hub.link.link_id, outbox="to_cdmw", inbox="to_blender")
    for version, kinds in (("3.2.0", {"addon_version_mismatch", "hello"}), (ours, {"hello"})):
        peer.send("hello", {"blender": "5.3.1", "pid": 7, "addon_version": version})
        assert {event["kind"] for event in hub.poll()} == kinds
