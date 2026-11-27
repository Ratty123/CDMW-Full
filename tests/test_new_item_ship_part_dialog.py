"""New ship part...: the dialog over a synthetic ship game (offscreen Qt), and the equipment-route guards.

The controller is a stand-in that answers synchronously with the real ship-parts planner
and export; the 3D view is a stand-in that records what it was asked to show.
"""

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.services import new_item_ship_parts as ship
from cdmw.services import ship_parts_service as service
from tests import ship_parts_fixtures as fx
from tests.test_new_item_p8_screens import creature_game  # noqa: F401 - the fixture
from tests.test_new_item_rust_ui import studio  # noqa: F401 - the fixture
from tests.test_new_item_wearers import wearer_game  # noqa: F401 - the fixture


def _app():
    return QApplication.instance() or QApplication([])


class Viewport(QWidget):
    ready = Signal()
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.shown = []

    def show(self, source=None, *, token=None, framing_key=None):  # noqa: A003 - the viewport's API
        self.shown.append((token, source(None) if callable(source) else source))

    def request_shutdown(self):
        self.stopped = True


class Controller(QObject):
    log_message = Signal(str)

    def __init__(self, game):
        super().__init__()
        self.game = game
        self.issued = []
        self._ready = None

    def start_ship_catalog(self, on_done, on_error):
        source = self.game.source()
        self._ready = (source, service.load_ship_catalog(source))
        on_done(self._ready)
        return True

    def ship_parts(self):
        return self._ready

    def ship_preview_source(self, part, gimmick=0):
        def build(stop):
            scene = ship.assembled_preview_scene(part, self._ready[0].has, gimmick=gimmick)
            return [p.mesh for p in scene.parts]
        return build

    def ship_preview_scene(self, part, gimmick=0):
        return ship.assembled_preview_scene(part, self._ready[0].has, gimmick=gimmick)

    def start_ship_mesh_for_editing(self, part, mesh, folder, on_done, on_error):
        try:
            on_done(ship.write_mesh_for_editing(part, mesh, self._ready[0].read_or_none, folder))
        except ship.ShipTemplateError as exc:
            on_error(str(exc))
        return True

    def start_ship_build(self, request, parent, title, on_done, on_error):
        source, catalog = self._ready
        try:
            plan = ship.build_ship_clone(source, catalog, request, title=title)
            on_done((plan, service.export_ship_mod(plan, source, parent=parent, title=title)))
        except (ship.ShipTemplateError, service.ShipPartsError) as exc:
            on_error(str(exc))
        return True

    def cancel_operation(self, lane=""):
        return False


@pytest.fixture
def dialog(tmp_path, monkeypatch):
    fx.install_fake_prefabs(monkeypatch)
    _app()
    from cdmw.ui.new_item.ship_part_dialog import ShipPartDialog

    controller = Controller(fx.Game(tmp_path / "game"))
    opened = []
    view = ShipPartDialog(controller, viewport_factory=Viewport, open_mesh_file=lambda path: opened.append(path) or True,
                          choose_folder=lambda: str(tmp_path / "mods"), work_folder=lambda: tmp_path / "work")
    view.opened = opened
    yield view, controller, tmp_path
    view.request_shutdown()
    view.deleteLater()


def test_the_dialog_lists_filters_and_assembles_the_chosen_part(dialog):
    view, _controller, _tmp = dialog
    view.open_for(fx.PROW)
    assert view.parts.count() == 4 and view.current_key() == fx.PROW
    assert "2 gimmick variant(s)" in view.notes.text()
    assert "DMM 5.2.2" not in view.notes.text()
    assert view.log.isHidden() and not view.log_toggle.isChecked()
    assert view.editor.minimumSizeHint().width() < 600
    view._log_line("Read 20 ship parts...")
    assert "Read 20 ship parts..." not in view.log.toPlainText()
    view.editor.parameter.setText("bad param")
    view.editor.value.setText("1 2 3")
    view.editor.add_material.click()
    assert view.editor.material_state.text()
    assert [view.subparts.item(i).text() for i in range(view.subparts.count())] == [
        "cd_gimmick_ship_bowdeco_0001", "cd_gimmick_ship_lamp_0001"]
    token, meshes = view._viewport.shown[-1]
    assert token == ("ship", fx.PROW, 0) and meshes == [fx.PROW_PAM, fx.PROW_LAMP_PAM]
    view.editor.variant.setCurrentIndex(view.editor.variant.findData(1013602))
    assert view._viewport.shown[-1][1] == [fx.PROW_PAM]
    view.slot.setCurrentIndex(view.slot.findData("ShipCannon"))
    view.hull.setCurrentIndex(view.hull.findData("turtleship"))
    assert view.parts.count() == 1 and view.current_key() == fx.TURTLE
    view.subparts.setCurrentRow(0)
    assert view.editor.mesh.currentData() == fx.CANNON_PAM


def test_building_a_copy_writes_a_dmm_mod(dialog):
    view, _controller, tmp = dialog
    view.open_for(fx.SAIL)
    view._build()
    assert "English name" in view.status.text()
    view.name.setText("Red Sail")
    view.editor.stats.item(0, 2).setText("4321")
    view.editor.parameter.setText("_tintColorR")
    view.editor.kind.setCurrentIndex(view.editor.kind.findData("color"))
    view.editor.value.setText("1 0 0")
    view.editor.add_material.click()
    view.editor.shop_boxes["Store_Del_Shipitem_01"].setChecked(True)
    request = view.request()
    assert request.stats == ((0, 1000002, 4321),) and request.shops == ("Store_Del_Shipitem_01",)
    view._build()
    assert "Wrote" in view.status.text() and "item 1990000" in view.status.text()
    manifest = json.loads((tmp / "mods" / "Red Sail" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["clones"]["clone-1005571"]["names"] == {"eng": "Red Sail"}
    assert "DMM 5.2.2" in view.log.toPlainText()


def test_hulls_need_the_unlock_and_a_refused_unlock_is_shown(dialog):
    view, _controller, _tmp = dialog
    view.open_for(fx.PROW)
    view.name.setText("Prow")
    assert not view.editor.hull_boxes["large"].isEnabled()
    view.editor.cross_hull.setChecked(True)
    assert not view.editor.hull_boxes["standard"].isEnabled()  # shipped hulls stay
    view.editor.hull_boxes["panokseon"].setChecked(True)
    view._build()
    assert "No shipped ShipFigurehead part fits the panokseon" in view.status.text()
    assert view.build_button.isEnabled()


def test_open_in_mesh_editor_hands_over_a_copy(dialog):
    view, _controller, _tmp = dialog
    view.open_for(fx.SAIL)
    view.editor.open_mesh_button.click()
    [path] = view.opened
    assert path.name == "cd_r0048_00_smallship_sail_0001.pac" and path.read_bytes().startswith(b"PAR ")
    assert path.parent == _tmp / "work" / str(fx.SAIL) and (path.parent / Path(fx.SAIL_XML).name).is_file()
    assert "Mesh Editor" in view.status.text()


def test_the_equipment_route_refuses_ship_templates(tmp_path, monkeypatch):
    from cdmw.core.iteminfo_row import parse_iteminfo_row
    from cdmw.services.new_item_planning import NewItemPlanError

    game = fx.Game(tmp_path)

    class Snapshot:
        def row(self, key):
            return parse_iteminfo_row(game.source().rows("iteminfo.dlc_01")[key])

        def equip_type_name(self, row):
            return fx.EQUIP.get(row.equip_type_key, "")

    with pytest.raises(NewItemPlanError, match="New ship part"):
        ship.refuse_equipment_route(Snapshot(), fx.SAIL)
    ship.refuse_equipment_route(Snapshot(), 1001)
    ship.refuse_equipment_route(Snapshot(), None)


def test_the_controller_refuses_a_cdmw_package_for_a_ship_template(tmp_path):
    from cdmw.ui.new_item.controller_ship_mixin import NewItemShipControllerMixin

    class Host(NewItemShipControllerMixin, QObject):
        status_message = Signal(str, bool)

    _app()
    host = Host()
    host.snapshot = object()
    host.draft = type("Draft", (), {"template_key": fx.SAIL})()
    said = []
    host.status_message.connect(lambda text, error: said.append((text, error)))
    import cdmw.services.new_item_ship_parts as module

    original = module.is_ship_template
    module.is_ship_template = lambda snapshot, key: key == fx.SAIL
    try:
        assert host.refuse_ship_package() and "DMM mod folders only" in said[0][0] and said[0][1]
        host.draft.template_key = 1001
        assert not host.refuse_ship_package()
    finally:
        module.is_ship_template = original


def test_the_real_controller_routes_a_ship_template_to_new_ship_part(studio, creature_game):  # noqa: F811
    from tests.test_new_item_p8_screens import TEMPLATES, _open

    _fixture, tab, _bridge = studio
    _service, snapshot = creature_game
    sail = TEMPLATES["ship sail"][0]
    _open(tab, snapshot, sail)
    controller = tab.controller
    assert controller.ship_template_key() == sail
    assert ship.SHIP_ROUTE_REFUSAL in controller.template_summary()
    failures = []
    controller.plan_failed.connect(lambda message, _issues: failures.append(message))
    assert controller.start_plan() is False and failures == [ship.SHIP_ROUTE_REFUSAL]
    assert controller.refuse_ship_package()
    read = []
    controller.start_ship_catalog(read.append, lambda message: read.append(("error", message)))
    deadline = __import__("time").monotonic() + 20
    while not read and __import__("time").monotonic() < deadline:
        QApplication.processEvents()
    (result,) = read
    assert not isinstance(result, tuple) or result[0] != "error", result
    source, catalog = result
    # The catalogue reads the snapshot's table files (it needs each row's layer); this fixture
    # adds its templates to the in-memory rows only, so here it proves the real snapshot is read.
    assert isinstance(catalog, service.ShipCatalog) and not catalog.left_out
    assert controller.ship_parts() == result and isinstance(source.display_names, dict)
    assert source.tables and "eng" in source.item_paloc
    panel = tab.template_panel
    assert panel.ship_part_button.objectName() == "new_item_new_ship_part"
    panel.open_ship_part_for(sail)
    try:
        assert panel._ship_part_dialog.isVisible() or not panel._ship_part_dialog.isHidden()
        assert "ship parts" in panel._ship_part_dialog.status.text()
    finally:
        panel._ship_part_dialog.request_shutdown()
        panel._ship_part_dialog.hide()
    # A non-ship template keeps the item steps.
    _open(tab, snapshot, TEMPLATES["humanoid chest"][0])
    assert controller.ship_template_key() is None and not controller.refuse_ship_package()


def test_ship_parts_mode_embeds_cleanly_and_projects_without_unsupported_widgets(studio, creature_game):  # noqa: F811
    from cdmw.ui.new_item.rust_ui_document import PresentationDocument
    from cdmw.ui.new_item.ship_part_dialog import ShipPartWorkspace
    from tests.test_new_item_p8_screens import TEMPLATES, _open

    _fixture, tab, _bridge = studio
    _service, snapshot = creature_game
    sail = TEMPLATES["ship sail"][0]
    _open(tab, snapshot, sail)

    tab.open_new_ship_part(sail)
    assert isinstance(tab.ship_part_workspace, ShipPartWorkspace)
    assert tab.ship_parts_mode_button.isChecked()
    assert tab._mode_stack.currentWidget() is tab.ship_part_workspace
    doc = PresentationDocument().snapshot(tab)
    assert not doc["unsupported"]

    tab.equipment_mode_button.click()
    assert tab.equipment_mode_button.isChecked()
    assert tab._mode_stack.currentIndex() == 0
    tab.ship_part_workspace.request_shutdown()
