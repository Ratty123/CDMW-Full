"""Updating a package keeps its identity, content type and v2 provenance."""

import pytest

from cdmw.services.independent_item_package import package_bytes, package_metadata, read_package
from cdmw.services.item_package_saved_work import read_item_package_file
from cdmw.services.mesh_saved_work_service import list_saved_work
from cdmw.ui.new_item.continue_launch import prepare_item_package_launch
from tests.test_independent_item_behavior import behavior_game, definition_game, extended_game  # noqa: F401
from tests.test_item_package_saved_work import game, _author, _continue, _pump, _export


def _attempt_update(app, editor, path):
    errors, completed = [], []
    editor.export_finished.connect(completed.append)
    editor.status_message.connect(lambda message, failed: errors.append(message) if failed else None)
    editor.start_independent_export(str(path), update=True)
    _pump(app, lambda: not editor.busy)
    return errors, completed


def test_update_cannot_erase_a_stock_override_package(behavior_game, game, tmp_path):
    app, studio, spec = game
    editor = studio()
    _author(app, editor, spec)
    editor.draft.item_tier = 5
    editor.invalidate_plan()
    assert editor.start_plan()
    _pump(app, lambda: editor.has_current_plan)
    stock_editor = studio()
    stock_editor.set_template(spec.template_key)
    from cdmw.domain.new_item.item_behavior import ItemBehaviorSettings
    stock_editor.draft.behavior_settings = ItemBehaviorSettings({"memo": "Important stock change"})
    path = tmp_path / "StockSettings.cdmw"
    written, failures = [], []
    stock_editor.export_finished.connect(written.append)
    stock_editor.status_message.connect(lambda message, failed: failures.append(message) if failed else None)
    assert stock_editor.start_stock_item_export(str(path))
    _pump(app, lambda: not stock_editor.busy)
    assert written, failures
    stock = read_package(path)
    assert stock.manifest["requires"] == {"item.overrides": 1}
    before = path.read_bytes()
    with pytest.raises(ValueError, match="not written by Create New Item"):
        read_item_package_file(path)
    errors, completed = _attempt_update(app, editor, path)
    after = read_package(path)
    assert any("item.overrides" in error for error in errors)
    assert before == path.read_bytes() and not completed, (
        f"Replaced {stock.manifest['requires']} with {after.manifest['requires']}, "
        f"retained stock identity={after.identity == stock.identity}, errors={errors}")


@pytest.mark.parametrize("required_level", (None, 42))
def test_update_after_resetting_a_v2_property(extended_game, game, tmp_path, required_level):
    app, studio, spec = game
    author = studio()
    _author(app, author, spec)
    author.draft.item_tier = 5
    author.draft.required_level = required_level
    author.invalidate_plan()
    assert author.start_plan()
    _pump(app, lambda: author.has_current_plan)
    path = tmp_path / "Blade.cdmw"
    written = _export(app, author, path)
    assert read_item_package_file(path).spec.item_tier == 5
    assert package_metadata(read_package(path))["version"] == 2
    (row,) = list_saved_work(tmp_path / "drafts")
    editor = studio()
    _continue(app, editor, prepare_item_package_launch(tmp_path / "drafts", row.row_id))
    editor.draft.item_tier = None
    editor.invalidate_plan()
    assert editor.start_plan()
    _pump(app, lambda: editor.has_current_plan)
    assert editor.plan.spec.item_tier is None
    errors, completed = _attempt_update(app, editor, path)
    actual = read_item_package_file(path)
    assert completed and actual.identity == written.identity and actual.spec.item_tier is None, (
        f"Update left item tier={actual.spec.item_tier}. errors={errors}")
    assert actual.spec.required_level == required_level
    manifest = package_metadata(read_package(path))
    assert manifest["version"] == 2
    assert manifest["provenance"]["source_identity"] == written.identity
    assert ("item.properties" in manifest["requires"]) == (required_level is not None)


def test_update_rejects_an_item_with_extra_package_links(extended_game, game, tmp_path):
    from tests.test_independent_package_links import linked

    app, studio, spec = game
    editor = studio()
    _author(app, editor, spec)
    original = _export(app, editor, tmp_path / "Original.cdmw")
    mixed = linked(read_package(original.path), exports=("items/test",))
    path = tmp_path / "Linked.cdmw"
    before = package_bytes(mixed)
    path.write_bytes(before)
    editor.draft.item_tier = 5
    editor.invalidate_plan()
    assert editor.start_plan()
    _pump(app, lambda: editor.has_current_plan)
    errors, completed = _attempt_update(app, editor, path)
    assert not completed and any("package.links" in error for error in errors)
    assert path.read_bytes() == before


@pytest.mark.parametrize("tier", (None, 5))
def test_update_preserves_release_and_optional_metadata(extended_game, game, tmp_path, tier):
    from cdmw.services.independent_mod_package import migrate_v1

    app, studio, spec = game
    editor = studio()
    _author(app, editor, spec)
    original = _export(app, editor, tmp_path / "Original.cdmw")
    previous = migrate_v1(read_package(original.path), release="2.1", metadata={"author": "CDMW test"})
    path = tmp_path / "Migrated.cdmw"
    path.write_bytes(package_bytes(previous))
    editor.draft.item_tier = tier
    editor.draft.display_names = {"eng": "Updated"}
    editor.invalidate_plan()
    assert editor.start_plan()
    _pump(app, lambda: editor.has_current_plan)
    _export(app, editor, path, update=True)
    current = read_package(path)
    assert current.identity == previous.identity
    assert current.manifest["release"] == "2.1"
    assert current.manifest["metadata"] == {"author": "CDMW test"}
    assert current.manifest["provenance"]["source_digest"] != previous.manifest["provenance"]["source_digest"]
    assert read_item_package_file(path).spec.item_tier == tier


def test_update_can_upgrade_an_ordinary_v1_item(extended_game, game, tmp_path):
    app, studio, spec = game
    editor = studio()
    _author(app, editor, spec)
    path = tmp_path / "Upgrade.cdmw"
    original = _export(app, editor, path)
    assert package_metadata(read_package(path))["version"] == 1
    editor.draft.item_tier = 5
    editor.invalidate_plan()
    assert editor.start_plan()
    _pump(app, lambda: editor.has_current_plan)
    upgraded = _export(app, editor, path, update=True)
    assert upgraded.identity == original.identity
    assert package_metadata(read_package(path))["version"] == 2
    assert read_item_package_file(path).spec.item_tier == 5
