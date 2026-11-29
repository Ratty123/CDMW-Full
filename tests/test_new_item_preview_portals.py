"""A preview viewport moved into the Rust page stays in the page's control tree.

Create New Item's preview sits in a splitter row beside its Scene panel. Once the
viewport moved to the page, the splitter no longer held it, the next snapshot had
no viewport slot, the next layout hid it, and its preview never loaded.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QSplitter, QVBoxLayout, QWidget

from cdmw.ui.new_item.rust_ui_bridge import NewItemPresentationBridge
from cdmw.ui.new_item.rust_ui_portals import PreviewPortals
from cdmw.ui.preview.scene_panel_binding import attach_scene_panel

_APP = QApplication.instance() or QApplication([])


class _StubController(QObject):
    package_applied = Signal(str, int)


class RustPreviewHostFrame(QFrame):
    """Stands in for the preview host: the document knows it by this class name."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.controller = _StubController(self)


def _pump() -> None:
    for _ in range(3):
        _APP.processEvents()


@pytest.fixture
def scene():
    workflow = QWidget()
    workflow.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    QVBoxLayout(workflow).addWidget(QLabel("Preview", workflow))
    row = QSplitter(Qt.Orientation.Horizontal, workflow)  # the Scene panel's row
    workflow.layout().addWidget(row)
    host = RustPreviewHostFrame(row)
    row.addWidget(host)
    row.addWidget(QLabel("Scene", row))
    page = QWidget()
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    page.resize(800, 600)
    workflow.resize(800, 600)
    page.show()
    workflow.show()
    _pump()
    bridge = NewItemPresentationBridge(workflow)
    portals = PreviewPortals(page)
    try:
        yield bridge, portals, host, row, page
    finally:
        portals.restore()
        workflow.deleteLater()
        page.deleteLater()
        _pump()


def _slots(bridge) -> list[str]:
    bridge.snapshot()
    return list(bridge.document.portals)


def _layout(portals, bridge, page, ids, *, clip=(0, 0, 800, 600)) -> None:
    portals.update(bridge.document, {"pixels_per_point": page.devicePixelRatioF(), "portals": [
        {"id": identifier, "rect": [10, 10, 300, 200], "clip": list(clip)} for identifier in ids]})
    _pump()


def test_a_viewport_in_a_splitter_row_keeps_its_slot_once_moved_to_the_page(scene):
    bridge, portals, host, row, page = scene
    slots = _slots(bridge)
    assert len(slots) == 1
    _layout(portals, bridge, page, slots)
    assert host.parentWidget() is page and host.isVisible()
    assert _slots(bridge) == slots  # was empty: the moved viewport left the tree

    # A layout without it (scrolled away) hides it; the next one shows it again.
    _layout(portals, bridge, page, [])
    assert host.isHidden()
    assert _slots(bridge) == slots
    _layout(portals, bridge, page, slots)
    assert host.isVisible()


def test_restore_puts_the_viewport_back_in_its_splitter_slot(scene):
    bridge, portals, host, row, page = scene
    _layout(portals, bridge, page, _slots(bridge))
    portals.restore()
    _pump()
    assert host.parentWidget() is row and row.indexOf(host) == 0 and row.count() == 2
    assert not host.isHidden()


def test_leaving_a_preview_step_restores_the_viewport_and_returning_reattaches_it(scene):
    bridge, portals, host, row, page = scene
    workflow = row.parentWidget()
    slots = _slots(bridge)
    assert len(slots) == 1
    _layout(portals, bridge, page, slots)
    assert host.parentWidget() is page

    # Switching to a step without a preview (or opening a dialog) removes the slot.
    row.hide()
    assert _slots(bridge) == []
    _layout(portals, bridge, page, [])
    assert host.parentWidget() is row and row.indexOf(host) == 0 and row.count() == 2
    assert not host.isHidden()
    assert not portals._attached and not portals._placeholders

    # Returning to a step with the preview finds the slot again and re-attaches it.
    row.show()
    returned_slots = _slots(bridge)
    assert returned_slots == slots
    _layout(portals, bridge, page, returned_slots)
    assert host.parentWidget() is page and host.isVisible()


def test_lazy_attach_scene_panel_under_visible_workflow_keeps_portal_slot():
    workflow = QWidget()
    workflow.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    layout = QVBoxLayout(workflow)
    layout.addWidget(QLabel("Preview", workflow))
    page = QWidget()
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    page.resize(800, 600)
    workflow.resize(800, 600)
    page.show()
    workflow.show()
    _pump()

    host = RustPreviewHostFrame(workflow)
    layout.insertWidget(1, host, 1)
    binding = attach_scene_panel(host)
    assert binding is not None
    _pump()

    bridge = NewItemPresentationBridge(workflow)
    portals = PreviewPortals(page)
    try:
        slots = _slots(bridge)
        assert len(slots) == 1
        _layout(portals, bridge, page, slots)
        assert host.parentWidget() is page and host.isVisible()
        assert _slots(bridge) == slots
    finally:
        portals.restore()
        workflow.deleteLater()
        page.deleteLater()
        _pump()
