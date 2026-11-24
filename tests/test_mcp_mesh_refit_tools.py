"""``mesh_refit_*`` MCP tools: effects and approval classes, reads, session edits and the batch queue."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from cdmw.mcp.errors import ToolError
from cdmw.mcp.names import EDIT, OUTPUT, READ
from cdmw.models import ArchiveEntry
from tests.test_new_item_body_visibility import SHRINK


def _tools():
    from cdmw.mcp.mesh_refit_tools import mesh_refit_tools

    return {tool.name: tool for tool in mesh_refit_tools()}


def _call(name, arguments=None, *, context=None):
    from cdmw.mcp.server import ToolCall

    return ToolCall(_tools()[name], dict(arguments or {}), context or SimpleNamespace())


def test_effects_put_writes_and_exports_behind_approval():
    tools = _tools()
    reads = {"mesh.refit_body_sources", "mesh.refit_shrink_tags", "mesh.refit_bone_match", "mesh.refit_settings",
             "mesh.refit_batch_status"}
    assert {name for name, tool in tools.items() if tool.effect == READ} == reads
    assert tools["mesh.refit_batch_start"].effect == OUTPUT
    assert tools["mesh.refit_batch_start"].output_folders == ("bundle_folder",)
    assert {name for name, tool in tools.items() if tool.effect == EDIT} == {
        "mesh.refit_set_settings", "mesh.refit_highlight_shrink_band", "mesh.refit_batch_cancel",
        "mesh.refit_open_flagged"}
    from cdmw.mcp.catalogue import typed_tools

    assert set(tools) <= {tool.name for tool in typed_tools()}
    assert all(tool.built for tool in tools.values())


def test_the_approval_policy_asks_for_an_output_by_default():
    from cdmw.mcp.approvals import ApprovalPolicy

    class Settings(dict):
        def value(self, key, default=None, type=None):  # noqa: A002 - QSettings signature
            return self.get(key, default)

    policy = ApprovalPolicy(Settings())
    assert policy.needs_prompt(OUTPUT, "mesh.refit_batch_start", set())
    assert not policy.needs_prompt(READ, "mesh.refit_shrink_tags", set())


class _Index:
    def __init__(self, files):
        self.files = files
        entries = {path: (ArchiveEntry(path, Path("p"), Path("p"), 0, len(data), len(data), 0, 0),)
                   for path, data in files.items()}
        self.by_path = MappingProxyType(entries)
        self.by_basename = MappingProxyType({})


def _reading(monkeypatch, files):
    index = _Index(files)
    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, stop_event=None, **_k: (files[entry.path], None))
    return SimpleNamespace(resident_index=lambda cancel=None: index, ui_call=lambda fn: fn())


def test_shrink_tags_reads_the_descriptor(monkeypatch):
    from cdmw.core.equipment_visibility import SHRINK_PATH

    context = _reading(monkeypatch, {SHRINK_PATH: SHRINK})
    result = _tools()["mesh.refit_shrink_tags"].handler(_call("mesh.refit_shrink_tags", context=context))
    assert result["count"] == 3
    hands = next(group for group in result["groups"] if group["group"] == "Hands")
    assert hands["tags"][0] == {"tag": "Hand", "hides": ["Nude", "Underwear"], "approximate_band": (0.38, 0.62)}


def test_body_sources_reads_dmm_without_writing(tmp_path):
    from tests.test_mesh_refit_body_sources import _dmm, _witness

    install = _dmm(tmp_path)
    before = _witness(install)
    result = _tools()["mesh.refit_body_sources"].handler(
        _call("mesh.refit_body_sources", {"dmm_folder": str(install)}))
    assert _witness(install) == before
    assert {row["mod"] for row in result["bodies"]} == {"Heroine Body", "Female Armor Fit"}
    with pytest.raises(ToolError):
        _tools()["mesh.refit_body_sources"].handler(_call("mesh.refit_body_sources", {"dmm_folder": str(tmp_path)}))


def test_bone_match_compares_two_rigs(monkeypatch):
    from cdmw.modding.skeleton_parser import Bone, Skeleton

    skeletons = {
        "character/model/1_pc/1_phm/phm_01.pab": Skeleton(bones=[Bone(index=0, name="Root", parent_index=-1),
                                                                  Bone(index=1, name="Bip01 L ForeTwist1", parent_index=0)]),
        "character/model/1_pc/2_phw/phw_01.pab": Skeleton(bones=[Bone(index=0, name="Root", parent_index=-1),
                                                                  Bone(index=1, name="Bip01 L ForeTwist01", parent_index=0)]),
    }
    context = _reading(monkeypatch, {path: b"x" for path in skeletons})
    monkeypatch.setattr("cdmw.modding.skeleton_parser.parse_pab", lambda data, path: skeletons[path])
    result = _tools()["mesh.refit_bone_match"].handler(_call("mesh.refit_bone_match", {
        "source_rig": "character/model/1_pc/1_phm", "target_rig": "character/model/1_pc/2_phw"}, context=context))
    assert result["exact"] == 1 and result["alias"] == 1
    assert result["aliases"] == [{"source": "Bip01 L ForeTwist1", "target": "Bip01 L ForeTwist01"}]
    with pytest.raises(ToolError):
        _tools()["mesh.refit_bone_match"].handler(_call("mesh.refit_bone_match", {
            "source_rig": "character/model/1_pc/1_phm", "target_rig": "character/model/1_pc/1_phm"}, context=context))


def _session_with_context(monkeypatch):
    from cdmw.services.mesh_asset_context import MeshAssetContext

    owned = SimpleNamespace(archive_refit_context=MeshAssetContext(()), export_lock=threading.RLock())
    monkeypatch.setattr("cdmw.mcp.mesh_shape_tools._shown_session", lambda call: (owned, []))
    return owned


def test_set_settings_validates_stores_and_clears(monkeypatch):
    owned = _session_with_context(monkeypatch)
    tools = _tools()
    result = tools["mesh.refit_set_settings"].handler(_call("mesh.refit_set_settings", {
        "jiggle_transfer": {"strength": 0.5}, "body_hiding": {"tag": "Hand"},
        "cross_body": {"source_rig": "character/model/1_pc/1_phm", "target_rig": "character/model/1_pc/2_phw"}}))
    assert set(result["settings"]) == {"jiggle_transfer", "body_hiding", "cross_body"}
    assert owned.archive_refit_context.refit_extension("jiggle_transfer")["strength"] == 0.5
    assert tools["mesh.refit_settings"].handler(_call("mesh.refit_settings"))["settings"] == result["settings"]
    tools["mesh.refit_set_settings"].handler(_call("mesh.refit_set_settings", {"jiggle_transfer": None}))
    assert owned.archive_refit_context.refit_extension("jiggle_transfer") is None
    with pytest.raises(ToolError, match="strength"):
        tools["mesh.refit_set_settings"].handler(_call("mesh.refit_set_settings", {"jiggle_transfer": {"strength": 4}}))
    with pytest.raises(ToolError):
        tools["mesh.refit_set_settings"].handler(_call("mesh.refit_set_settings", {}))


def test_set_settings_needs_a_refit_session(monkeypatch):
    monkeypatch.setattr("cdmw.mcp.mesh_shape_tools._shown_session",
                        lambda call: (SimpleNamespace(archive_refit_context=None), []))
    with pytest.raises(ToolError, match="Morph & Refit"):
        _tools()["mesh.refit_set_settings"].handler(_call("mesh.refit_set_settings", {"body_hiding": {"tag": "Hand"}}))


def test_batch_tools_start_report_cancel_and_open_flagged(monkeypatch, tmp_path):
    from cdmw.domain.mesh.refit_batch import FAILED, PASS, RefitBatchItemResult
    from cdmw.mcp import mesh_refit_tools as module
    from cdmw.services.mesh_refit_batch import RefitBatchReport

    started = []

    class Queue:
        busy = False
        results = {}
        last_report = None
        _id = 0

        def next_request_id(self):
            self._id += 1
            return self._id

        def start(self, request):
            started.append(request)

        def cancel(self):
            started.append("cancel")

    queue = Queue()
    monkeypatch.setattr(module, "_QUEUE", [queue])
    files = {"character/model/1_pc/2_phw/nude/b.pac": b"body", "character/model/1_pc/1_phm/armor/a.pac": b"a",
             "character/model/1_pc/1_phm/armor/c.pac": b"c"}
    context = _reading(monkeypatch, files)
    context.window = SimpleNamespace(settings=SimpleNamespace(fileName=lambda: str(tmp_path / "settings.ini")))
    result = module._batch_start(_call("mesh.refit_batch_start", {
        "body_path": "character/model/1_pc/2_phw/nude/b.pac",
        "outfit_paths": ["character/model/1_pc/1_phm/armor/a.pac", "character/model/1_pc/1_phm/armor/c.pac"],
        "recipe": {"reference_body": False, "jiggle_transfer": {"version": 1, "strength": 0.5}},
        "bundle_folder": str(tmp_path), "bundle_name": "Pack"}, context=context))
    request = started[0]
    assert result["request_id"] == 1 and len(request.outfits) == 2 and request.recipe.jiggle.strength == 0.5
    assert request.bundle_root == tmp_path / "Pack" and request.body_data == b"body"
    with pytest.raises(ToolError, match="recipe"):
        module._batch_start(_call("mesh.refit_batch_start", {
            "body_path": "character/model/1_pc/2_phw/nude/b.pac", "outfit_paths": ["character/model/1_pc/1_phm/armor/a.pac"],
            "recipe": {"jiggle_transfer": {"version": 1, "strength": 9}}}, context=context))
    with pytest.raises(ToolError, match="no file"):
        module._batch_start(_call("mesh.refit_batch_start", {
            "body_path": "missing.pac", "outfit_paths": ["character/model/1_pc/1_phm/armor/a.pac"]}, context=context))
    module._batch_cancel(_call("mesh.refit_batch_cancel", context=context))
    assert started[-1] == "cancel"
    queue.last_report = RefitBatchReport(1, [RefitBatchItemResult("character/model/1_pc/1_phm/armor/a.pac", PASS),
                                             RefitBatchItemResult("character/model/1_pc/1_phm/armor/c.pac", FAILED)])
    status = module._batch_status(_call("mesh.refit_batch_status", context=context))
    assert status["report"]["counts"]["failed"] == 1
    opened = []
    monkeypatch.setattr("cdmw.mcp.mesh_tools._open", lambda call: opened.append(call.arguments) or {"opened": True})
    assert module._open_flagged(_call("mesh.refit_open_flagged", context=context))["outfit"].endswith("c.pac")
    assert opened == [{"path": "character/model/1_pc/1_phm/armor/c.pac"}]
    with pytest.raises(ToolError, match="not flagged"):
        module._open_flagged(_call("mesh.refit_open_flagged", {"outfit": "character/model/1_pc/1_phm/armor/a.pac"},
                                   context=context))


def test_highlight_selects_the_body_band_only(monkeypatch):
    from cdmw.core.equipment_visibility import SHRINK_PATH
    from cdmw.services.mesh_asset_context import MeshAssetContext

    body = SimpleNamespace(vertices=[(0.0, y / 10, 0.0) for y in range(11)])
    garment = SimpleNamespace(vertices=[(0.0, 1.0, 0.0)])
    owned = SimpleNamespace(archive_refit_context=MeshAssetContext(()), export_lock=threading.RLock())
    monkeypatch.setattr("cdmw.mcp.mesh_shape_tools._shown_session", lambda call: (owned, [garment, body]))
    monkeypatch.setattr("cdmw.services.mesh_archive_refit.archive_refit_body_assets",
                        lambda context, state: (SimpleNamespace(part_indices=(1,)),))
    sent = []
    monkeypatch.setattr("cdmw.mcp.mesh_edit_tools.selection_payload", lambda selection, parts: selection)
    monkeypatch.setattr("cdmw.mcp.mesh_edit_tools._send_edit",
                        lambda call, command, arguments: sent.append((command, arguments)) or {"ok": True})
    context = _reading(monkeypatch, {SHRINK_PATH: SHRINK})
    result = _tools()["mesh.refit_highlight_shrink_band"].handler(
        _call("mesh.refit_highlight_shrink_band", {"tag": "Helm"}, context=context))
    assert sent == [("select", {"selection": {"vertices": {"1": [9, 10]}}, "operation": "replace"})]
    assert result["selected"] == 2 and "Approximate" in result["note"]
    with pytest.raises(ToolError, match="not a shipped"):
        _tools()["mesh.refit_highlight_shrink_band"].handler(
            _call("mesh.refit_highlight_shrink_band", {"tag": "Nope"}, context=context))


def test_an_ai_jiggle_setting_joins_the_panels_undo_history(monkeypatch):
    from cdmw.domain.mesh.jiggle_transfer import JiggleTransferSettings
    from cdmw.services.mesh_service_morph_jiggle import JiggleTransferHistory

    owned = _session_with_context(monkeypatch)
    owned.jiggle_transfer_history = JiggleTransferHistory()
    tools = _tools()
    tools["mesh.refit_set_settings"].handler(_call("mesh.refit_set_settings", {"jiggle_transfer": {"strength": 0.3}}))
    assert owned.jiggle_transfer_history.current == JiggleTransferSettings(0.3)
    tools["mesh.refit_set_settings"].handler(_call("mesh.refit_set_settings", {"jiggle_transfer": None}))
    assert owned.jiggle_transfer_history.current is None and owned.jiggle_transfer_history.can_undo
