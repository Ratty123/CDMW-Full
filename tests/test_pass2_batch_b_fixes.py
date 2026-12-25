"""Focused regression tests for Pass-2 Batch B fixes (Wave P5)."""

from __future__ import annotations

import importlib
import math
import os
import struct
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QThread
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QLabel, QLineEdit, QPushButton
import shiboken6


def _app():
    return QApplication.instance() or QApplication([])


def test_mocap_worker_lazy_cv2_and_safe_teardown(monkeypatch) -> None:
    app = _app()
    saved_cv2 = sys.modules.pop("cv2", None)
    try:
        import cdmw.workers.mocap_worker as mw

        importlib.reload(mw)
        assert "cv2" not in sys.modules
    finally:
        if saved_cv2 is not None:
            sys.modules["cv2"] = saved_cv2

    from cdmw.workers.mocap_worker import MocapWorkerOwner

    owner = MocapWorkerOwner()
    dead = QThread()
    owner._thread = dead
    owner._worker = QObject()
    shiboken6.delete(dead)
    app.processEvents()
    owner.stop_active()
    assert owner._thread is None
    assert owner.begin_webcam_recording() is False
    owner.deleteLater()
    app.processEvents()


def test_background_schedule_release_reaps_already_finished_thread() -> None:
    app = _app()
    from tools.placement_studio import background

    t = QThread()
    t.start()
    t.quit()
    assert t.wait(2000)
    w = QObject()
    background.schedule_release(t, w)
    app.processEvents()
    assert t not in background._retained


def test_mocap_import_dialog_handles_deleted_thread() -> None:
    app = _app()
    from tools.placement_studio.mocap_import_dialog import MocapImportDialog

    dlg = MocapImportDialog(skeleton=None)
    try:
        dead = QThread()
        dlg._active_thread = dead
        dlg._stopping_threads.append((dead, None))
        shiboken6.delete(dead)
        app.processEvents()
        assert dlg.iter_shutdown_workers() == ()
        dlg.request_shutdown()
        dlg._cancel_worker()
    finally:
        dlg.close()
        dlg.deleteLater()
        app.processEvents()


def test_motion_mod_draft_unlocks_listeners_and_adds_reorder_barrier(tmp_path: Path) -> None:
    from cdmw.services.motion_mod_draft import MotionModDraft

    draft = MotionModDraft(tmp_path / "draft.json")
    nonblocking_ok = False

    def _listener() -> None:
        nonlocal nonblocking_ok
        err: list[BaseException] = []

        def _probe() -> None:
            try:
                _ = draft.empty
            except BaseException as exc:  # noqa: BLE001
                err.append(exc)

        th = threading.Thread(target=_probe)
        th.start()
        th.join(timeout=1.5)
        nonblocking_ok = (not th.is_alive()) and (not err)

    unsub = draft.subscribe(_listener)
    try:
        edits = (
            {"type": "value", "field": "event.end", "value": 0.4, "animation": 0, "item": 1},
            {"type": "value", "field": "event.begin", "value": 0.05, "animation": 0, "item": 1},
            {"type": "value", "field": "event.end", "value": 0.8, "animation": 0, "item": 1},
        )
        for edit in edits:
            draft.add_combat_edit("a/b.paac", "Test", edit)
        assert nonblocking_ok is True
        # Both pre-reorder and post-reorder event.end edits must be preserved across the event.begin barrier.
        assert [e["value"] for e in draft.combat["a/b.paac"].edits] == [0.4, 0.05, 0.8]
        # One batch is applied in one go, so its later value of a field replaces the earlier one.
        draft.add_combat_edits("a/c.paac", "Test", edits)
        assert [e["value"] for e in draft.combat["a/c.paac"].edits] == [0.05, 0.8]
    finally:
        unsub()


def test_motion_mod_compose_coalesces_left_slide_and_batch_edits(monkeypatch) -> None:
    from cdmw.core import action_chart_binary as acb
    from cdmw.services.motion_mod_compose import _combat_step

    calls: list[tuple[list[tuple[str, float, int]], bool]] = []

    def fake_apply(data, chart_edits, *, virtual_path="", keep_event_order=False):
        calls.append(([(e.field, e.value, e.item) for e in chart_edits], keep_event_order))
        return data

    monkeypatch.setattr(acb, "apply_chart_value_edits", fake_apply)
    step = _combat_step(
        "x.paac",
        [
            {"type": "value", "field": "event.begin", "value": 0.1, "animation": 0, "item": 1},
            {"type": "value", "field": "event.end", "value": 0.3, "animation": 0, "item": 1},
            {"type": "value", "field": "event.begin", "value": 0.2, "animation": 0, "item": 0, "batch": "sync-1"},
            {"type": "value", "field": "event.begin", "value": 0.4, "animation": 0, "item": 2, "batch": "sync-1"},
        ],
    )
    assert step(b"raw") == b"raw"
    assert len(calls) == 2
    assert calls[0] == ([("event.begin", 0.1, 1), ("event.end", 0.3, 1)], True)
    assert calls[1] == ([("event.begin", 0.2, 0), ("event.begin", 0.4, 2)], True)


def test_window_combat_all_and_inspector_negative_sentinel() -> None:
    app = _app()
    from tools.placement_studio import window_combat
    from tools.placement_studio.window_combat_inspector import CombatInspectorMixin

    assert "NO_MIRROR" not in window_combat.__all__
    for sym in window_combat.__all__:
        assert hasattr(window_combat, sym)

    class _Host(CombatInspectorMixin):
        def __init__(self) -> None:
            self._combat_title = QLabel()
            self._combat_shared = QLabel()
            self._combat_apply_all = QPushButton()
            self._combat_start_spin = QDoubleSpinBox()
            self._combat_start_spin.setRange(0.0, 3600.0)
            self._combat_end_spin = QDoubleSpinBox()
            self._combat_end_spin.setRange(0.0, 3600.0)
            self._combat_apply_timing_button = QPushButton()
            self._combat_field_box = QComboBox()
            self._combat_value_edit = QLineEdit()
            self._combat_apply_button = QPushButton()
            self._combat_only_this = QCheckBox()
            self._combat_play_button = QPushButton()
            self._combat_duplicate_button = QPushButton()
            self._combat_delete_button = QPushButton()

        def _rebuild_friendly_controls(self, _bar) -> None:
            pass

        def _services(self):
            return None

    host = _Host()
    bar = SimpleNamespace(
        source="event",
        kind_name="Hit",
        kind=1,
        label="Hit",
        begin=-1.0,
        end=-1.0,
        begin_field="event.begin",
        end_field="event.end",
        shared_by=(),
        fields=(),
        is_sound=False,
        event_key=0,
    )
    host._show_combat_bar(bar)
    assert host._combat_start_spin.value() == pytest.approx(-1.0)
    assert host._combat_end_spin.value() == pytest.approx(-1.0)
    app.processEvents()


def test_mocap_models_corrupt_sidecar_returns_none(tmp_path: Path) -> None:
    from cdmw.services.mocap_models import MOCAP_MODEL_SPECS, mocap_models_dir, resolve_model_path

    spec = MOCAP_MODEL_SPECS[0]
    tier = spec.tier_id
    models_dir = mocap_models_dir(tmp_path)
    models_dir.mkdir(parents=True, exist_ok=True)
    cached = models_dir / spec.filename
    cached.write_bytes(b"not-official-onnx")
    sidecar = Path(str(cached) + ".local.sha256")
    sidecar.write_bytes(b"\xff\xfe\xfd")
    assert resolve_model_path(tier, cache_dir=tmp_path) is None


def test_pa_xml_utf16le_and_utf16be_anonymous_closes() -> None:
    from cdmw.core.pa_xml import expand_anonymous_closes_bytes, parse_pa_xml

    xml = '<Root><Node Key="1"><Leaf /></></Root>'
    for codec, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff"), ("utf-16-le", b"")):
        raw = bom + xml.encode(codec)
        root = parse_pa_xml(raw)
        assert root.tag == "Root"
        assert root.find("Node/Leaf") is not None
        expanded = expand_anonymous_closes_bytes(raw)
        assert expanded.startswith(bom)


def test_iteminfo_composition_preserves_2byte_count_width() -> None:
    from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header, parse_pabgh_table
    from cdmw.domain.archives.iteminfo_composition import replace_rows_with_header

    key = (100).to_bytes(4, "little")
    sk = "item_100"
    sk_bytes = sk.encode("utf-8")
    row = key + (0).to_bytes(4, "little") + bytes([0]) + struct.pack("<I", len(sk_bytes)) + sk_bytes
    header = encode_staticinfo_3840_header(2, [(key, sk, 0, len(row))])
    table = parse_pabgh_table(header, payload=row)
    assert table.header_format == "indexed_3840" and table.header_size == 2

    new_body, new_header = replace_rows_with_header(row, header, {100: row})
    assert new_body == row
    assert len(new_header[:2]) == 2
    assert parse_pabgh_table(new_header, payload=new_body).header_size == 2


def test_iteminfo_dependency_graph_and_new_item_behavior_forward_key_layout(monkeypatch) -> None:
    from cdmw.services import iteminfo_dependency_graph as idg
    from cdmw.services import new_item_behavior as nib

    seen_kl: list[object] = []
    monkeypatch.setattr(idg, "read_behavior_fields", lambda raw, *, key_layout=None: (seen_kl.append(("beh", key_layout)), {"drop_defaults": {"socket_items": (), "socket_materials": ()}, "inspections": (), "docking": None})[1])
    monkeypatch.setattr(idg, "read_definition_fields", lambda raw, *, key_layout=None: (seen_kl.append(("def", key_layout)), {"packed_item": 0, "unpacked_item": 0, "drop_npc_item": 0, "sealable_items": (), "sealable_characters": (), "sealable_gimmicks": (), "sealable_tags": (), "sealable_tribes": (), "faction": {"costs": (), "prices": ()}})[1])
    monkeypatch.setattr(idg, "read_item_inventory", lambda raw, *, key_layout=None: (seen_kl.append(("inv", key_layout)), SimpleNamespace(material_items=()))[1])
    monkeypatch.setattr(idg, "read_item_settings", lambda raw, *, key_layout=None: (seen_kl.append(("set", key_layout)), (SimpleNamespace(repairs=()), None))[1])
    monkeypatch.setattr(idg, "read_field", lambda raw, path, *, key_layout=None: (seen_kl.append(("fld", key_layout)), ())[1])
    idg.item_references(b"raw", key_layout="indexed")
    assert all(kl == "indexed" for _, kl in seen_kl) and len(seen_kl) == 6

    captured_val: list[object] = []
    monkeypatch.setattr(nib, "set_behavior_fields", lambda raw, fields, *, key_layout=None: raw)
    monkeypatch.setattr(idg, "validate_item_graph", lambda raw, snap, *, stop_event=None, key_layout=None: captured_val.append(key_layout))
    nib.apply_behavior(b"raw", SimpleNamespace(fields={}), SimpleNamespace(), key_layout="indexed")
    assert captured_val == ["indexed"]


def test_paa_motion_reduce_keys_sanitizes_endpoint_nan_quaternions() -> None:
    from tools.paa_motion.edit import reduce_keys

    keys = [
        (0, (float("nan"), 0.0, 0.0, 1.0)),
        (10, (0.0, 0.70710678, 0.0, 0.70710678)),
        (20, (0.0, 0.0, 0.0, 0.0)),
    ]
    out = reduce_keys(keys, "rotation")
    assert out[0] == (0, (0.0, 0.0, 0.0, 1.0))
    assert out[-1] == (20, (0.0, 0.0, 0.0, 1.0))
    assert all(all(math.isfinite(v) for v in vals) for _, vals in out)


def test_xmldoc_tag_boundary_and_close_indent() -> None:
    from tools.placement_studio.xmldoc import XmlDocument

    doc = XmlDocument('<Root>\n\t<Socket-Extra/>\n\t<Socket>\n\t\t<Item Name="A"/>\n\t</Socket>\n</Root>\n')
    assert [e.get("Name") for e in doc.elements("Name", container="Socket")] == ["A"]

    sc = XmlDocument('<Root>\n\t<SocketList Count="0" />\n</Root>\n')
    sc.add_element("Name", '\n\t\t<Item Name="B"/>\n', container="SocketList")
    assert '\n\t</SocketList>' in sc.text


def test_dmm_item_export_base_before_dlc_raises_on_conflicting_added_keys(monkeypatch) -> None:
    from cdmw.core.dmm_item_fields import RecordError
    from cdmw.services import dmm_item_export as die

    fake_export = SimpleNamespace(
        validate=lambda _stop=None: None,
        files=[
            ("gamedata/iteminfo.dlc_01.staticinfoheader", b"h1", 0),
            ("gamedata/iteminfo.dlc_01.staticinfobody", b"b1", 0),
            ("gamedata/iteminfo.staticinfoheader", b"h0", 0),
            ("gamedata/iteminfo.staticinfobody", b"b0", 0),
        ],
        originals={
            "gamedata/iteminfo.dlc_01.staticinfoheader": b"oh1",
            "gamedata/iteminfo.dlc_01.staticinfobody": b"ob1",
            "gamedata/iteminfo.staticinfoheader": b"oh0",
            "gamedata/iteminfo.staticinfobody": b"ob0",
        },
    )

    seen_order: list[bytes] = []

    def fake_table_rows(body, _header):
        seen_order.append(body)
        if body in (b"ob0", b"ob1"):
            return "indexed_3840", {}, {}
        if body == b"b0":
            return "indexed_3840", {999: b"row_from_base"}, {999: "sk_base"}
        return "indexed_3840", {999: b"row_from_dlc"}, {999: "sk_dlc"}

    monkeypatch.setattr(die, "_table_rows", fake_table_rows)
    with pytest.raises(RecordError, match="conflicting layer edits"):
        die.build_field_json(fake_export, "Title")
    assert seen_order[:2] == [b"ob0", b"b0"]
