"""Headless input-through-workflow checks for Create New Item's Rust presentation."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))

import pytest
from PySide6.QtCore import QEvent, QProcess, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QListWidget, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from cdmw.services.new_item_rust_protocol import (
    JsonLineReader, PROTOCOL, PresentationProtocolError, decode_message, encode_message,
)
from cdmw.ui.new_item.rust_ui_bridge import NewItemPresentationBridge
from cdmw.ui.new_item.rust_ui_document import PresentationDocument, theme_snapshot
import test_new_item_studio_tab as _support

TEMPLATE = _support.TEMPLATE


@pytest.fixture
def studio():
    _support.TabTests.setUpClass()
    fixture = _support.TabTests("runTest")
    fixture.setUp()
    tab = fixture._tab()
    tab.prefill_template(TEMPLATE)
    tab.resize(1440, 960)
    tab.show()
    QApplication.processEvents()
    try:
        yield fixture, tab, NewItemPresentationBridge(tab)
    finally:
        fixture.tearDown()
        # setUp's addCleanup patches (the mod folder tools policy among them) only stop
        # through doCleanups, which TestCase.run calls but a hand-run fixture must.
        fixture.doCleanups()


def _input(bridge, widget, action, value=None, *, revision=None):
    bridge.snapshot()
    identifier = bridge.document.registry.identify(widget)
    node = bridge.document.registry.current[identifier]
    return {"protocol": PROTOCOL, "type": "input", "session": bridge.session,
            "request": bridge._last_request + 1, "control": identifier,
            "revision": node["revision"] if revision is None else revision,
            "action": action, "value": value}


def _send(bridge, widget, action, value=None):
    result = bridge.dispatch(_input(bridge, widget, action, value))
    QApplication.processEvents()
    return result


def test_json_lines_preserve_split_unicode_and_reject_oversize_duplicate_and_nonfinite():
    reader = JsonLineReader()
    packet = encode_message({"type": "test", "text": "中文 – Ö"})
    messages = []
    for byte in packet:
        messages.extend(reader.feed(bytes([byte])))
    assert messages[0]["text"] == "中文 – Ö"
    with pytest.raises(PresentationProtocolError, match="limit"):
        JsonLineReader(limit=5).feed(b"123456")
    for suffix in ('"x": NaN', '"x": 1, "x": 2'):
        with pytest.raises(PresentationProtocolError):
            decode_message(('{"protocol":"' + PROTOCOL + '",' + suffix + '}').encode())


@pytest.mark.parametrize("shape_lods", [False, True])
def test_saved_replacement_picker_applies_only_the_selected_draft(studio, tmp_path, monkeypatch, shape_lods):
    import threading
    from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog
    from cdmw.services.new_item_replacement import replacement_drafts
    from cdmw.services.new_item_variants import xml_path
    from tests.test_new_item_replacement import SOURCE, game, save_replacement

    _, tab, bridge = studio
    controller, panel = tab.controller, tab.model_panel
    _, controller.snapshot = game(monkeypatch, tmp_path)
    root = controller.saved_work_root = tmp_path / "drafts"
    first, expected = save_replacement(root, controller.snapshot, SOURCE, imported=not shape_lods, sculpt=shape_lods)
    if shape_lods:
        from cdmw.modding.pac_lod_shape import transfer_pac_lod_positions
        expected, _ = transfer_pac_lod_positions(controller.snapshot.payload(SOURCE), expected)
    second, _ = save_replacement(root, controller.snapshot)
    tab.show_step(2)
    QApplication.processEvents()

    def pick(dialog):
        combo = dialog.findChild(QComboBox)
        assert combo.count() == 2
        assert not dialog.findChild(QCheckBox).isChecked()
        dialog.findChild(QCheckBox).setChecked(shape_lods)
        combo.setCurrentIndex(next(i for i in range(2) if first.workspace_dir.name in combo.itemText(i)))
        return QDialog.DialogCode.Accepted

    with patch.object(QDialog, "exec", pick):
        _send(bridge, panel.replacement_button, "activate")
    assert not controller.replacement_error
    result = controller.model_result
    assert result.pac_data == expected and result.replacement_source[0] == SOURCE

    _, preview = controller.item_preview_source()
    stop = threading.Event()
    assert preview.geometry(stop).total_vertices
    staged = {}

    def render(entry, dependencies, *_args, **_kwargs):
        assert entry.path == SOURCE
        staged.update({file.path: file.prepared_path for file in dependencies if file.prepared_path})
        assert staged[SOURCE].read_bytes() == expected
        assert staged[xml_path(SOURCE)].read_bytes() == result.side_files[xml_path(SOURCE)]
        return tmp_path

    with patch("cdmw.ui.new_item.template_preview_cache.build_native_template_preview", render):
        assert preview.materials(stop, output_root=tmp_path, native_preview_core_cache_root=tmp_path) == tmp_path
    assert all(not path.exists() for path in staged.values())
    # A failed second selection must leave the usable model in place.
    stale = next(row for row in replacement_drafts(root) if row.row_id == second.workspace_dir.name)
    second.project_path.write_text("{}")
    assert controller.start_replacement_draft(stale)
    assert controller.replacement_error and controller.model_result is result
    controller.reset_variants()
    assert not controller.replacement_error


def test_independent_output_preserves_draft_and_exports_through_rust_input(studio, tmp_path):
    import weakref
    from cdmw.services import independent_item_package as package_owner
    from cdmw.services.independent_item_package import read_package
    from tests.test_independent_items import setup_game
    _fixture, tab, bridge = studio
    controller, output = tab.controller, tab.output_panel
    _service, controller.snapshot, _entries = setup_game(tmp_path / 'source')
    controller.draft.internal_name = 'OriginalName'
    controller.draft.display_names['eng'] = 'Independent test'
    controller.draft.item_key = 1990420
    controller.draft.stem = 'cd_phm_01_sword_9876'
    controller.draft.manager = 'DMM'
    output.manager.setCurrentText('DMM')
    tab.show_step(6)
    _send(bridge, output.independent_mode_button, 'activate')
    assert controller.independent_mode
    assert output.export_button.text() == 'Write item package (.cdmw)'
    assert '.cdmw' in output.independent_mode_button.text()
    assert output.independent_mode_button.toolTip() and output.update_package_button.toolTip()
    assert not output.folder_controls.isVisible() and not hasattr(output, 'overlay_controls')
    managed = controller.current_spec()
    assert managed.item_key is None and managed.stem is None and managed.internal_name.startswith('CDI_')
    assert controller.draft.item_key == 1990420 and controller.draft.internal_name == 'OriginalName'
    _send(bridge, output.build_button, 'activate')
    assert controller.has_current_plan, output.summary.toPlainText()
    target = tmp_path / 'item.cditem'
    with patch('cdmw.ui.new_item.panels_output.QFileDialog.getSaveFileName', return_value=(str(target), '')), \
            patch.object(QMessageBox, 'information'):
        _send(bridge, output.export_button, 'activate')
    package = read_package(target)
    assert package.identity == controller.draft.independent_identity
    duplicate = tmp_path / 'duplicate.cditem'
    with patch('cdmw.ui.new_item.panels_output.QFileDialog.getSaveFileName', return_value=(str(duplicate), '')), \
            patch.object(QMessageBox, 'information'):
        _send(bridge, output.export_button, 'activate')
    assert read_package(duplicate).identity != package.identity
    read, build = package_owner.read_package, package_owner.from_plan
    previous_objects, released_before_build = [], []
    def tracked_read(*args, **kwargs):
        result = read(*args, **kwargs)
        previous_objects.append(weakref.ref(result))
        return result
    def tracked_build(*args, **kwargs):
        released_before_build.append(bool(previous_objects) and all(ref() is None for ref in previous_objects))
        return build(*args, **kwargs)
    with patch('cdmw.ui.new_item.panels_output.QFileDialog.getOpenFileName', return_value=(str(target), '')), \
            patch.object(QMessageBox, 'information'), patch.object(package_owner, 'read_package', tracked_read), \
            patch.object(package_owner, 'from_plan', tracked_build):
        _send(bridge, output.update_package_button, 'activate')
    assert released_before_build == [True]
    assert read_package(target).identity == package.identity == controller.draft.independent_identity
    _send(bridge, output.folder_mode_button, 'activate')
    assert not controller.independent_mode and output.manager.currentText() == 'DMM'
    assert controller.current_spec().item_key == 1990420
    assert controller.draft.display_names['eng'] == 'Independent test'


@pytest.fixture
def placement_ui(studio):
    _fixture, tab, bridge = studio
    panel = tab.model_panel
    with patch.object(type(panel.preview), "showing_placement", new_callable=PropertyMock, return_value=True), \
            patch.object(panel, "refresh_preview"):
        tab.show_step(2)
        panel._set_placement_visible(True)
        panel.inspector_tabs.setCurrentWidget(panel.placement_group)
        panel._refresh_placement_enabled()
        QApplication.processEvents()
        yield tab.controller, panel, bridge


def test_placement_axes_and_scale_directions_reach_the_rust_controls(placement_ui):
    _controller, panel, bridge = placement_ui
    state = bridge.snapshot()
    nodes = bridge.document.registry.current
    for spins in (panel.offset_spins, panel.rotation_spins, panel.scale_spins):
        for spin, axis in zip(spins, "XYZ"):
            node = nodes[bridge.document.registry.identify(spin)]
            assert node["kind"] == "number"
            assert node["props"]["prefix"] == f"{axis}: "
            assert node["enabled"]
    scale_ids = [bridge.document.registry.identify(spin) for spin in panel.scale_spins]
    projected, pending = [], [state["root"]]
    while pending:
        node = pending.pop()
        projected.append(node)
        pending.extend(node.get("children", []))
    grid = next(node for node in projected if node["kind"] == "grid"
                and any(child.get("id") == scale_ids[0] for child in node["children"]))
    for column, (identifier, direction) in enumerate(zip(scale_ids, ("Width", "Height", "Depth"))):
        number = next(child for child in grid["children"] if child["id"] == identifier)
        # One line: the name in front, then its three boxes; the tooltip says which way each goes.
        assert number["cell"] == [number["cell"][0], column + 1, 1, 1]
        assert number["tooltip"].startswith(f"{direction}. ") and "before rotation" in number["tooltip"]
    name = next(child for child in grid["children"] if child["props"].get("text") == "Scale")
    assert name["cell"][:2] == [number["cell"][0], 0]
    uniform = nodes[bridge.document.registry.identify(panel.uniform_scale)]
    assert uniform["kind"] == "check"
    assert uniform["label"] == "Uniform scale"
    assert not uniform["props"]["checked"]


@pytest.mark.parametrize("initial,axis,value,expected", [
    ((1, 1, 1), 0, 2, (2, 2, 2)),
    ((2, 3, 4), 0, 6, (6, 9, 12)),
    ((2, 3, 4), 1, 6, (4, 6, 8)),
    ((2, 3, 4), 2, 6, (3, 4.5, 6)),
    ((500, 250, 125), 2, 1000, (1000, 500, 250)),
    ((1, 2, 4), 2, 0.0001, (0.0001, 0.0002, 0.0004)),
])
def test_uniform_scale_input_keeps_proportions_and_publishes_once(placement_ui, initial, axis, value, expected):
    from cdmw.ui.new_item.model_import import ModelPlacement

    controller, panel, bridge = placement_ui
    original = ModelPlacement(offset=(0.125, -0.25, 0.5), rotation=(10, 20, 30), scale=initial)
    controller.set_model_placement(original)
    _send(bridge, panel.uniform_scale, "toggle", True)
    assert controller.model_placement == original
    with patch.object(controller, "set_model_placement", wraps=controller.set_model_placement) as publish, \
            patch.object(controller, "invalidate_plan", wraps=controller.invalidate_plan) as invalidate:
        _send(bridge, panel.scale_spins[axis], "number", value)
    assert publish.call_count == 1
    assert invalidate.call_count == 1
    assert controller.model_placement.scale == pytest.approx(expected)
    assert controller.model_placement.offset == original.offset
    assert controller.model_placement.rotation == original.rotation
    assert tuple(spin.value() for spin in panel.scale_spins) == pytest.approx(expected)
    bridge.snapshot()
    for spin, expected_value in zip(panel.scale_spins, expected):
        node = bridge.document.registry.current[bridge.document.registry.identify(spin)]
        assert node["props"]["value"] == pytest.approx(expected_value)


def test_an_item_that_was_never_placed_has_its_own_size_and_keeps_it_when_moved(placement_ui):
    controller, panel, bridge = placement_ui
    assert controller.model_placement.scale == (1.0, 1.0, 1.0)
    assert [spin.value() for spin in panel.scale_spins] == [1.0, 1.0, 1.0]
    _send(bridge, panel.offset_spins[0], "number", 0.25)
    assert controller.model_placement.offset == (0.25, 0.0, 0.0)
    assert controller.model_placement.scale == (1.0, 1.0, 1.0)


def test_uniform_toggle_and_external_placement_keep_independent_edits_intact(placement_ui):
    from cdmw.ui.new_item.model_import import ModelPlacement

    controller, panel, bridge = placement_ui
    controller.set_model_placement(ModelPlacement())
    _send(bridge, panel.scale_spins[1], "number", 3)
    assert controller.model_placement.scale == (1, 3, 1)
    with patch.object(controller, "set_model_placement", wraps=controller.set_model_placement) as publish:
        _send(bridge, panel.uniform_scale, "toggle", True)
        publish.assert_not_called()
        external = ModelPlacement(scale=(2, 4, 8))
        panel._gizmo_moved(external, False)
        publish.assert_not_called()
        assert tuple(spin.value() for spin in panel.scale_spins) == external.scale
        panel._gizmo_moved(external, True)
        assert publish.call_count == 1
        assert controller.model_placement == external
    _send(bridge, panel.offset_spins[0], "number", 0.5)
    _send(bridge, panel.rotation_spins[2], "number", 45)
    assert controller.model_placement.scale == external.scale
    _send(bridge, panel.scale_spins[0], "number", 4)
    assert controller.model_placement.scale == (4, 8, 16)
    _send(bridge, panel.uniform_scale, "toggle", False)
    _send(bridge, panel.scale_spins[2], "number", 5)
    assert controller.model_placement.scale == (4, 8, 5)
    _send(bridge, panel.uniform_scale, "toggle", True)
    _send(bridge, panel.fit_button, "activate")
    assert controller.model_placement == ModelPlacement()
    _send(bridge, panel.scale_spins[2], "number", 2)
    assert controller.model_placement.scale == (2, 2, 2)


def test_model_projection_keeps_cell_colours_independent_between_snapshots():
    from cdmw.ui.new_item.rust_ui_models import ModelProjection

    app = QApplication.instance() or QApplication([])
    table = QTableWidget(1, 2)
    item = QTableWidgetItem("Upper body")
    item.setBackground(QColor("#112233"))
    item.setForeground(QColor("#ffeedd"))
    table.setItem(0, 0, item)
    table.setItem(0, 1, QTableWidgetItem("Lower body"))
    projection = ModelProjection()
    try:
        def cells():
            return projection.view(table, "parts", None)["rows"][0]["cells"]

        first, second = cells()
        assert (first["background"], first["foreground"]) == ("#112233", "#ffeedd")
        assert "background" not in second and "foreground" not in second
        item.setBackground(QBrush())
        first, _ = cells()
        assert "background" not in first and first["foreground"] == "#ffeedd"
    finally:
        table.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)


def test_rust_new_item_tab_omits_unchanged_png_hex_and_resends_after_eviction(studio):
    from cdmw.ui.new_item.rust_ui_tab import RustNewItemStudioTab

    _fixture, tab, _bridge = studio
    host_tab = RustNewItemStudioTab(workflow=tab)
    sent: list[dict] = []
    fake_proc = SimpleNamespace(state=lambda: QProcess.Running, bytesToWrite=lambda: 0)
    asset_payload = {"png_hex": "89504e47", "width": 2, "height": 2}
    asset_state = [
        {"protocol": PROTOCOL, "type": "state", "session": "s", "generation": 1,
         "root": {"id": "root", "kind": "column"}, "dialogs": [], "assets": {"img-a": asset_payload},
         "theme": {}},
    ]

    class _FakeBridge:
        session = "s"

        def snapshot(self):
            return dict(asset_state[0])

    host_tab._bridge = _FakeBridge()
    host_tab._process = fake_proc
    host_tab._rust_mode = True
    host_tab._ready = True
    host_tab._send = lambda msg: sent.append(dict(msg))
    host_tab.show()
    try:
        # First send includes full png_hex.
        host_tab._publish_state()
        assert len(sent) == 1
        assert sent[0]["assets"]["img-a"]["png_hex"] == "89504e47"
        host_tab._received_generation = host_tab._sent_generation

        # Same state snapshot skips sending completely.
        asset_state[0]["generation"] = 2
        host_tab._publish_state()
        assert len(sent) == 1

        # UI change keeping img-a sends dimensions only without png_hex.
        asset_state[0] = {
            **asset_state[0], "generation": 3,
            "root": {"id": "root", "kind": "column", "title": "changed"},
            "assets": {"img-a": dict(asset_payload), "img-b": {"png_hex": "deadbeef", "width": 4, "height": 4}},
        }
        host_tab._publish_state()
        assert len(sent) == 2
        assert "png_hex" not in sent[1]["assets"]["img-a"]
        assert sent[1]["assets"]["img-a"] == {"width": 2, "height": 2}
        assert sent[1]["assets"]["img-b"]["png_hex"] == "deadbeef"
        host_tab._received_generation = host_tab._sent_generation

        # Evict img-b in frame 3, then bring it back in frame 4 -> png_hex must be re-sent.
        asset_state[0] = {
            **asset_state[0], "generation": 4,
            "assets": {"img-a": dict(asset_payload)},
        }
        host_tab._publish_state()
        host_tab._received_generation = host_tab._sent_generation
        asset_state[0] = {
            **asset_state[0], "generation": 5,
            "assets": {"img-a": dict(asset_payload), "img-b": {"png_hex": "deadbeef", "width": 4, "height": 4}},
        }
        host_tab._publish_state()
        assert sent[-1]["assets"]["img-b"]["png_hex"] == "deadbeef"
    finally:
        host_tab._timer.stop()
        host_tab._startup_deadline.stop()


def test_rust_new_item_tab_auto_recovers_recoverable_surface_failures_before_showing_error(studio, monkeypatch):
    from cdmw.ui.new_item.rust_ui_tab import RustNewItemStudioTab

    _fixture, tab, _bridge = studio
    host_tab = RustNewItemStudioTab(workflow=tab)
    errors = []
    statuses = []
    scheduled = []
    host_tab._host.show_error = errors.append
    host_tab.status_message_requested.connect(lambda msg, is_err: statuses.append((msg, is_err)))
    host_tab._bridge = SimpleNamespace(session="s", close=lambda: None)
    host_tab._rust_mode = True
    monkeypatch.setattr(QTimer, "singleShot", lambda ms, *_args: scheduled.append(ms))
    try:
        for _ in range(3):
            host_tab._handle_message({"protocol": PROTOCOL, "session": "s", "type": "failed",
                                      "message": "GPU rendering stopped: In Surface::configure Invalid surface"})
        assert errors == []
        assert len(host_tab._device_resets) == 3
        assert len(scheduled) == 3
        assert any("graphics driver was reset" in msg for msg, is_err in statuses if not is_err)

        # Fourth reset inside the 60s window surfaces the error panel cleanly.
        host_tab._handle_message({"protocol": PROTOCOL, "session": "s", "type": "failed",
                                  "message": "GPU rendering stopped: In Surface::configure Invalid surface"})
        assert len(errors) == 1
        assert "Invalid surface" in errors[0]
    finally:
        host_tab._timer.stop()
        host_tab._startup_deadline.stop()
        host_tab._closed = True
        host_tab._stop_deadline.stop()
        host_tab.deleteLater()
        QApplication.processEvents()


def test_output_loading_indicator_renders_beside_destination_actions_in_rust_ui(studio):
    _fixture, tab, bridge = studio
    panel = tab.output_panel
    tab.show_step(6)
    QApplication.processEvents()

    def walk(node):
        if isinstance(node, dict):
            yield node
            for child in node.get("children") or ():
                yield from walk(child)

    def destination_group(doc):
        return next(
            node for node in walk(doc["root"])
            if node.get("kind") == "group" and node.get("label") == "Destination"
        )

    idle_dest = destination_group(bridge.snapshot())
    assert [n for n in walk(idle_dest) if n.get("kind") == "progress"] == []

    tab.controller._lane = "export"
    panel._busy_changed(True)
    QApplication.processEvents()
    try:
        busy_dest = destination_group(bridge.snapshot())
        action_rows = [
            node for node in walk(busy_dest)
            if node.get("kind") == "row"
            and any(child.get("label") == "Send to DMM" for child in walk(node))
            and any(child.get("kind") == "progress" for child in walk(node))
        ]
        assert len(action_rows) == 1
        assert any(
            child.get("kind") == "label"
            and "Writing the mod folder..." in str(child.get("props", {}).get("text", ""))
            for child in walk(action_rows[0])
        )
    finally:
        tab.controller._lane = ""
        panel._busy_changed(False)
        QApplication.processEvents()

    settled_dest = destination_group(bridge.snapshot())
    assert [n for n in walk(settled_dest) if n.get("kind") == "progress"] == []


def test_progress_protocol_respects_text_visibility_and_compact_height(studio):
    from PySide6.QtWidgets import QProgressBar

    _fixture, tab, bridge = studio
    panel = tab.output_panel
    tab.show_step(6)
    QApplication.processEvents()

    def find_progress(doc):
        def walk(node):
            if isinstance(node, dict):
                yield node
                for child in node.get("children") or ():
                    yield from walk(child)

        return next(n for n in walk(doc["root"]) if n.get("kind") == "progress")

    tab.controller._thread = object()
    tab.controller._lane = "plan"
    panel._busy_changed(True)
    panel._operation_progress("plan", 1, 4, "Prepared materials: 1/4.")
    QApplication.processEvents()
    try:
        node = find_progress(bridge.snapshot())
        assert node["props"]["indeterminate"] is False
        assert node["props"]["text_visible"] is False
        assert node["props"]["text"] == ""
        assert node["props"]["height"] == 6
    finally:
        tab.controller._thread = None
        tab.controller._lane = ""
        panel._busy_changed(False)
        QApplication.processEvents()

    visible_bar = QProgressBar()
    visible_bar.setRange(0, 100)
    visible_bar.setValue(50)
    visible_bar.setTextVisible(True)
    described = bridge.document._describe(visible_bar, "bar-1", {"id": "bar-1", "name": "", "props": {}, "children": []})
    assert described is None
    node = {"id": "bar-1", "name": "", "props": {}, "children": []}
    bridge.document._describe(visible_bar, "bar-1", node)
    assert node["props"]["text_visible"] is True
    assert node["props"]["text"] == "50%"
    assert "height" not in node["props"]


def test_a_wide_window_shows_pages_beside_each_other_and_takes_input_for_all_of_them(studio):
    _fixture, tab, bridge = studio

    def pages(tabs):
        """The tabs' node with the panes under it, and how many of its pages are open."""

        QApplication.processEvents()
        bridge.snapshot()
        node = bridge.document.registry.current[bridge.document.registry.identify(tabs)]
        content = node["children"][0]
        panes = content["children"] if content["id"].endswith("/pages") else []
        return node["props"].get("open_pages", 1), panes

    stats, perks, placement = tab.stats_panel, tab.perks_panel, tab.placement_panel
    tab.show_step(3)
    assert pages(stats.views)[0] == 1, "1440 pixels are too few for the stats and the perks"
    tab.resize(2200, 960)
    count, panes = pages(stats.views)
    assert count == len(panes) == 2
    # The perks take input although the stats are the page that is open in Qt.
    assert stats.views.currentWidget() is stats._stats_page
    _send(bridge, perks.own_perks, "toggle", True)
    assert perks.own_perks.isChecked()
    _send(bridge, stats.views, "tab", 1)
    assert [pane["id"] for pane in pages(stats.views)[1]] == [pane["id"] for pane in panes], "the order stays"

    tab.show_step(5)
    count, panes = pages(placement.routes_view)
    assert count == len(panes) >= 3
    assert "Recipes" in panes[1]["label"], "a page without a heading gets its name"
    assert panes[0]["kind"] == "split"
    _send(bridge, placement.routes_view, "tab", placement.routes_view.count() - 1)
    tab.resize(1200, 960)
    assert pages(placement.routes_view)[0] == 1
