"""The Scene panel beside the other 3D previews (P5, 2026-11-13).

Model Library, Create New Item's preview, Character Finder and the reference
preview window get the panel through cdmw.ui.preview.scene_panel_binding: it
lists the files and parts of the package the host applied, sends the ticks to
the host as hidden parts, and shows only while the host is shown and the model
has more than one part. Those previews cannot open the Mesh Editor, so the
panel there has the visibility actions only.
"""

from __future__ import annotations

import json

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QSplitter, QStackedWidget, QVBoxLayout, QWidget

from cdmw.ui.preview.scene_panel_binding import attach_scene_panel

SWORD = "character/model/cd_phm_02_sword_0015.pac"
SHEATH = "character/model/cd_phm_02_sword_0015_in.pac"


class _Controller(QObject):
    package_applied = Signal(str, int)


class _Host(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.controller = _Controller()
        self.hidden: list[list[int]] = []

    def set_hidden_source_submeshes(self, indices) -> bool:
        self.hidden.append(list(indices))
        return True


def _batch(index: int, path: str, local: int) -> dict:
    return {"index": index, "material_name": f"part {index}", "editor_identity": {
        "source_model_path": path, "source_submesh_index": index, "source_local_submesh_index": local}}


def _package(tmp_path, batches) -> str:
    folder = tmp_path / f"package-{len(batches)}"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps({"batches": batches}), encoding="utf-8")
    return str(folder)


def _window():
    QApplication.instance() or QApplication([])
    window = QWidget()
    layout = QVBoxLayout(window)
    stack = QStackedWidget()
    host, other = _Host(), QWidget()
    stack.addWidget(other)
    stack.addWidget(host)
    layout.addWidget(stack, 1)
    binding = attach_scene_panel(host, stack)
    stack.setCurrentWidget(host)
    window.show()
    QApplication.processEvents()
    return window, stack, host, other, binding


def test_the_panel_lists_the_applied_package_and_hides_parts_in_the_host(tmp_path) -> None:
    window, stack, host, other, binding = _window()
    panel = binding.panel
    host.controller.package_applied.emit(
        _package(tmp_path, [_batch(0, SWORD, 0), _batch(1, SWORD, 1), _batch(2, SHEATH, 0)]), 1)
    QApplication.processEvents()
    assert panel.isVisible() and panel.parentWidget().objectName() == "ScenePanelRow"
    assert stack.parentWidget() is panel.parentWidget()  # beside the stack, in its place
    panel.set_hidden_indices((2,))
    assert host.hidden[-1] == [2]
    # Visibility actions only: these previews do not open the Mesh Editor.
    labels = [label for label, _call, _enabled in panel.context_actions(None)]
    assert "Open in Mesh Editor" not in labels and not panel.edit_set_button.isVisible()
    # The panel follows the 3D page.
    stack.setCurrentWidget(other)
    QApplication.processEvents()
    assert not panel.isVisible()
    stack.setCurrentWidget(host)
    QApplication.processEvents()
    assert panel.isVisible()
    window.close()


def test_a_single_part_model_shows_no_panel(tmp_path) -> None:
    window, _stack, host, _other, binding = _window()
    host.controller.package_applied.emit(_package(tmp_path, [_batch(0, SWORD, 0)]), 1)
    QApplication.processEvents()
    assert not binding.panel.isVisible()
    window.close()


def test_ticks_carry_over_when_the_same_files_load_again(tmp_path) -> None:
    window, _stack, host, _other, binding = _window()
    batches = [_batch(0, SWORD, 0), _batch(1, SWORD, 1)]
    host.controller.package_applied.emit(_package(tmp_path, batches), 1)
    binding.panel.set_hidden_indices((1,))
    host.hidden.clear()
    (tmp_path / "again").mkdir()
    (tmp_path / "again" / "manifest.json").write_text(json.dumps({"batches": batches}), encoding="utf-8")
    host.controller.package_applied.emit(str(tmp_path / "again"), 2)
    assert host.hidden == [[1]] and binding.panel.hidden_indices == (1,)
    window.close()


def test_parts_hidden_in_one_model_are_not_hidden_in_the_next(tmp_path) -> None:
    """The host hides places in a package: a sword's scabbard was where the next one had the character's hands."""

    window, _stack, host, _other, binding = _window()
    host.controller.package_applied.emit(_package(tmp_path, [_batch(0, SWORD, 0), _batch(1, SHEATH, 0)]), 1)
    binding.panel.set_hidden_indices((1,))
    assert host.hidden == [[1]]
    for name, batches in (("next", [_batch(0, SWORD, 0), _batch(1, SWORD, 1)]), ("single", [_batch(0, SWORD, 0)])):
        (tmp_path / name).mkdir()
        (tmp_path / name / "manifest.json").write_text(json.dumps({"batches": batches}), encoding="utf-8")
        host.controller.package_applied.emit(str(tmp_path / name), 2)
    assert host.hidden == [[1], []], "told once that nothing is hidden"
    window.close()


def test_a_host_outside_a_box_layout_simply_has_no_panel(caplog) -> None:
    QApplication.instance() or QApplication([])
    host = _Host()  # no parent, no layout
    with caplog.at_level("DEBUG"):
        assert attach_scene_panel(host) is None
    assert not caplog.records


def _resident_package(tmp_path, source: str, count: int) -> str:
    """The resident preview's cached package: geometry without part file names,
    and a cache entry naming the canonical package it was made from."""

    cache = tmp_path / "rust_wgpu_v1" / "packages" / "key"
    (cache / "package").mkdir(parents=True)
    (cache / "package" / "manifest.json").write_text(json.dumps({"preview_core_geometry": {
        "batches": [{"index": index, "name": f"reference_prefab_0_{index}"} for index in range(count)]}}),
        encoding="utf-8")
    (cache / "cache_entry.json").write_text(json.dumps({"source_package": source}), encoding="utf-8")
    return str(cache / "package")


def test_a_set_shown_from_the_preview_cache_lists_its_files_and_parts(tmp_path) -> None:
    """The built app's set pass (2026-11-15): the resident package Browse applies has no
    part file names, so a set's Scene panel listed nothing and "Open ticked parts in Mesh
    Editor" refused it. The parts come from the canonical package it was made from."""
    from cdmw.ui.preview.part_manifest import read_part_manifest

    batches = [_batch(0, SWORD, 0), _batch(1, SWORD, 1), _batch(2, SHEATH, 0)]
    canonical = _package(tmp_path, batches)
    resident = _resident_package(tmp_path, canonical, 3)
    assert read_part_manifest(__import__("pathlib").Path(resident))["batches"] == batches
    window, _stack, host, _other, binding = _window()
    host.controller.package_applied.emit(resident, 1)
    QApplication.processEvents()
    assert [path for path, _unticked in binding.panel.ticked_files()] == [SWORD, SHEATH]
    window.close()
    # A source with another part count is not trusted: its indices would not match.
    other = _resident_package(tmp_path / "other", canonical, 2)
    assert "batches" not in read_part_manifest(__import__("pathlib").Path(other))


def test_the_part_list_outlives_the_package_it_was_read_from(tmp_path) -> None:
    """Create New Item's previews push Browse's canonical package out of its cache; the
    model Browse still shows then came back without its part list (2026-12-24)."""
    import shutil
    from pathlib import Path

    from cdmw.services.mesh_rust_preview_cache import _PreviewCorePackageRequest
    from cdmw.ui.preview import part_manifest

    batches = [_batch(0, SWORD, 0), _batch(1, SHEATH, 0)]
    canonical = _package(tmp_path, batches)
    resident = Path(_resident_package(tmp_path, canonical, 2))
    names = [batch["editor_identity"]["source_model_path"] for batch in batches]

    def listed() -> list[str]:
        found = part_manifest.read_part_manifest(resident).get("batches") or []
        return [batch["editor_identity"]["source_model_path"] for batch in found]

    assert listed() == names
    source = json.loads((Path(canonical) / "manifest.json").read_text(encoding="utf-8"))
    shutil.rmtree(canonical)
    assert listed() == names  # an entry of an earlier version: what this run has read
    part_manifest._READ_LISTS.clear()
    assert listed() == []

    request = _PreviewCorePackageRequest(
        source_package=Path(canonical), source_manifest=source, cache_root=tmp_path, archive_identity="",
        sidecar_generation=0, cache_mode="balanced", max_bytes=1, target_bytes=1, cancelled=None, metadata=None)
    (resident.parent / "cache_entry.json").write_text(
        json.dumps(request.cache_metadata("full")), encoding="utf-8")
    assert listed() == names  # the entry holds the list itself


def test_attaching_to_an_already_visible_box_layout_keeps_the_host_visible(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    window = QWidget()
    layout = QVBoxLayout(window)
    window.show()
    QApplication.processEvents()

    host = _Host()
    layout.addWidget(host, 1)
    binding = attach_scene_panel(host)
    assert binding is not None
    QApplication.processEvents()

    row = host.parentWidget()
    assert row is not None and row.objectName() == "ScenePanelRow"
    assert not row.isHidden() and row.isVisible()
    assert host.isVisible()
    assert not binding.panel.isVisible()

    host.controller.package_applied.emit(
        _package(tmp_path, [_batch(0, SWORD, 0), _batch(1, SWORD, 1)]),
        1,
    )
    QApplication.processEvents()
    assert binding.panel.isVisible()
    window.close()


def test_attaching_to_an_already_visible_splitter_replaces_slot_in_place() -> None:
    QApplication.instance() or QApplication([])
    splitter = QSplitter(Qt.Orientation.Horizontal)
    host = _Host()
    sibling = QWidget()
    splitter.addWidget(host)
    splitter.addWidget(sibling)
    splitter.show()
    QApplication.processEvents()

    binding = attach_scene_panel(host)
    assert binding is not None
    QApplication.processEvents()

    row = host.parentWidget()
    assert row is not None and row.objectName() == "ScenePanelRow"
    assert splitter.count() == 2
    assert splitter.indexOf(row) == 0
    assert row.isVisible()
    assert host.isVisible()
    splitter.close()
