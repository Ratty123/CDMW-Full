"""Drafts & Mods lists Create New Item's .cdmw packages and continues them in the studio."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from dataclasses import fields, replace
import json
import time

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.domain.mesh.emission import GlowAnimation
from cdmw.domain.new_item.authoring import SocketSlot
from cdmw.domain.new_item.spec import IconSource, ItemGroupsChoice, MaterialRoute, PlacementKind, StatEdit
from cdmw.domain.textures.transparency_mask import TransparencyMask
from cdmw.domain.new_item.translucency import TranslucencyChoice
from cdmw.services import independent_item_package as packages
from cdmw.services.item_package_saved_work import (
    ITEM_DRAFT_NAME,
    add_item_package_file,
    read_item_package_file,
    read_item_package_index,
    register_item_package,
)
from cdmw.services.mesh_saved_work_service import (
    KIND_ITEM_PACKAGE,
    STATUS_PACKAGE_FOUND,
    STATUS_PACKAGE_MISSING,
    list_saved_work,
    remove_built_mod_from_list,
    saved_work_status,
    update_saved_work_details,
)
from cdmw.ui.new_item.continue_launch import prepare_item_package_launch
from cdmw.ui.new_item.controller import NewItemStudioController
from cdmw.ui.new_item.draft_file import DraftFileError, decode_draft, encode_draft
from cdmw.ui.new_item.state import NewItemDraft, draft_from_spec, grid_values_from_edits, spec_from_draft
from tests.test_archive_overlay_manager import shop_spec
from tests.test_independent_items import setup_game


def _draft():
    mask = TransparencyMask(2, 1, b'\x00\xff')
    return NewItemDraft(
        template_key=7, internal_name='Blade', display_names={'eng': 'Blade', 'deu': 'Klinge'},
        material_route=MaterialRoute.BUILDER, glow_parts=('blade',), glow_animation=GlowAnimation(),
        icon=IconSource.GENERATED, icon_source_path='C:/icons/blade.png',
        grid_values={(0, 1): 40, (2, 0): None}, extra_stat_keys=[12], price_values={5: 100},
        placement_kind=PlacementKind.SWAP, store_name='Store_Camp_Equipment', stock_index=3,
        item_groups=ItemGroupsChoice.EXPLICIT, explicit_item_groups=(4, 9), socket_items=[1, 2],
        socket_slots=(SocketSlot(material_key=11, amount=2),), effect_offset=(0.0, 1.5, 0.0),
        translucency=TranslucencyChoice(parts=('veil',), masks=(('veil', mask),)),
        authoring_errors={'stats': 'not saved'}, independent_identity='a' * 32,
    )


def test_draft_file_round_trips_every_field_and_drops_session_errors():
    draft = _draft()
    restored = decode_draft(encode_draft(draft))
    for field in fields(NewItemDraft):
        if field.name != 'authoring_errors':
            assert getattr(restored, field.name) == getattr(draft, field.name), field.name
    assert restored.authoring_errors == {}
    assert type(restored.grid_values) is dict and (0, 1) in restored.grid_values
    assert type(restored.extra_stat_keys) is list and type(restored.explicit_item_groups) is tuple


def test_draft_file_reads_only_cdmw_types_and_tolerates_other_versions():
    payload = json.loads(encode_draft(NewItemDraft(template_key=3)))
    payload['draft']['field_from_a_later_version'] = 1
    del payload['draft']['effect_scale']
    restored = decode_draft(json.dumps(payload).encode())
    assert restored.template_key == 3 and restored.effect_scale == 1.0
    payload['draft']['icon'] = {'$enum': 'os:PathLike', 'name': 'x'}
    with pytest.raises(DraftFileError, match='outside CDMW'):
        decode_draft(json.dumps(payload).encode())
    payload['draft']['icon'] = {'$data': 'subprocess:Popen', 'fields': {'args': 'calc'}}
    with pytest.raises(DraftFileError, match='outside CDMW'):
        decode_draft(json.dumps(payload).encode())
    with pytest.raises(DraftFileError):
        decode_draft(b'{"format": "something else"}')


def test_package_rows_keep_their_details_and_never_touch_the_package(tmp_path):
    drafts, package = tmp_path / 'drafts', tmp_path / 'out' / 'Blade.cdmw'
    package.parent.mkdir()
    package.write_bytes(b'package')
    first = register_item_package(drafts, package_path=package, identity='i' * 32, title='Blade',
                                  draft_bytes=b'{}', template_name='Sword_A')
    (row,) = list_saved_work(drafts)
    assert row.kind == KIND_ITEM_PACKAGE and row.has_draft and row.edit_pass == 1
    assert row.package_path == package.resolve() and row.source_package == 'Sword_A'
    assert saved_work_status(row, found=False) == STATUS_PACKAGE_FOUND
    update_saved_work_details(drafts, row, name='My blade', notes='v1')
    second = register_item_package(drafts, package_path=package, identity='i' * 32, title='Blade',
                                   draft_bytes=b'{"x": 1}')
    assert second['id'] == first['id'] and second['draft_dir'] == first['draft_dir']
    (row,) = list_saved_work(drafts)
    assert (row.display_name, row.notes, row.edit_pass, row.source_package) == ('My blade', 'v1', 2, 'Sword_A')
    assert (drafts / first['draft_dir'] / ITEM_DRAFT_NAME).read_bytes() == b'{"x": 1}'
    with pytest.raises(ValueError, match='already in the list'):
        add_item_package_file(drafts, package)
    remove_built_mod_from_list(drafts, row)
    assert list_saved_work(drafts) == () and read_item_package_index(drafts) == []
    assert package.read_bytes() == b'package' and not (drafts / first['draft_dir']).exists()
    package.unlink()
    register_item_package(drafts, package_path=package, identity='i' * 32, title='Blade', draft_bytes=None)
    (row,) = list_saved_work(drafts)
    assert not row.has_draft and saved_work_status(row, found=True) == STATUS_PACKAGE_MISSING


def test_grid_edits_map_onto_the_template_ladder_and_name_missing_stats():
    from cdmw.ui.new_item.state import STAT_KIND, StatColumn, StatGrid

    grid = StatGrid(columns=(StatColumn(STAT_KIND, 10, 'Attack'),), template_values=((5,), (6,)), price_items=())
    values, extra, missing = grid_values_from_edits(
        grid, (StatEdit(level=1, status_key=10, value=9), StatEdit(level=3, status_key=99, value=1),
               StatEdit(level=2, status_key=10, value=8)), ())
    assert values == {(1, 0): 9, (2, 0): 8} and extra == 1 and missing == [99]


def _pump(app, predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.001)
    assert predicate()


@pytest.fixture
def game(tmp_path):
    app = QApplication.instance() or QApplication([])
    service, snapshot, _ = setup_game(tmp_path / 'author')
    controllers = []

    def studio():
        controller = NewItemStudioController(service=service, synchronous=True)
        controller.snapshot = snapshot
        controller.independent_mode = True
        controller.saved_work_root = tmp_path / 'drafts'
        controllers.append(controller)
        return controller

    try:
        yield app, studio, shop_spec('ContinuedBlade')
    finally:
        for controller in controllers:
            controller.request_shutdown()
            _pump(app, lambda c=controller: not c.iter_shutdown_workers())


def _author(app, controller, spec):
    controller.set_template(spec.template_key)
    draft = draft_from_spec(spec)
    for name in ('display_names', 'placement_kind', 'store_name', 'unlimited_stock', 'stock_count'):
        setattr(controller.draft, name, getattr(draft, name))
    controller.draft.descriptions = {'eng': 'Kept across sessions'}
    controller.draft.max_stack_count = 3
    assert controller.start_plan(), controller.plan
    _pump(app, lambda: controller.has_current_plan)


def _export(app, controller, path, *, update=False):
    done = []
    controller.export_finished.connect(done.append)
    assert controller.start_independent_export(str(path), update=update)
    _pump(app, lambda: done and not controller.busy)
    return done[-1]


def _continue(app, controller, launch):
    controller.set_template(launch.draft.template_key)
    controller.restore_continued_item(launch)


def test_a_written_package_continues_with_its_draft_and_updates_in_place(game, tmp_path):
    app, studio, spec = game
    author = studio()
    _author(app, author, spec)
    saved = replace(author.draft)
    written = _export(app, author, tmp_path / 'Blade.cdmw')
    (row,) = list_saved_work(tmp_path / 'drafts')
    assert row.is_item_package and row.has_draft and row.edit_pass == 1

    launch = prepare_item_package_launch(tmp_path / 'drafts', row.row_id)
    assert launch.from_saved_draft and launch.identity == written.identity
    again = studio()
    _continue(app, again, launch)
    for field in fields(NewItemDraft):
        if field.name not in ('authoring_errors', 'independent_identity'):
            assert getattr(again.draft, field.name) == getattr(saved, field.name), field.name
    assert again.draft.independent_identity == written.identity
    assert again.continued_package_path == (tmp_path / 'Blade.cdmw')
    assert spec_from_draft(replace(again.draft, independent_identity=''), again.stat_grid()) == \
        spec_from_draft(replace(saved, independent_identity=''), author.stat_grid())

    again.draft.descriptions = {'eng': 'Second pass'}
    again.invalidate_plan()
    assert again.start_plan()
    _pump(app, lambda: again.has_current_plan)
    updated = _export(app, again, again.continued_package_path, update=True)
    assert updated.identity == written.identity and updated.digest != written.digest
    (row,) = list_saved_work(tmp_path / 'drafts')
    assert row.edit_pass == 2
    reread = prepare_item_package_launch(tmp_path / 'drafts', row.row_id)
    assert reread.draft.descriptions == {'eng': 'Second pass'}
    # Explicitly updating another file must not replace the continued baseline.
    elsewhere = _export(app, again, tmp_path / "Other.cdmw")
    assert _export(app, again, elsewhere.path, update=True).identity == elsewhere.identity
    again.draft.descriptions = {"eng": "Third pass"}
    _rebuild(app, again)
    third = _export(app, again, written.path, update=True)
    assert third.identity == written.identity and third.digest != updated.digest

    again.set_template(spec.template_key)
    assert again.continued_package_path is None, 'another item never writes into the continued package'


def _rebuild(app, editor):
    editor.invalidate_plan()
    assert editor.start_plan()
    _pump(app, lambda: editor.has_current_plan)


@pytest.mark.parametrize("replaced", (False, True))
def test_continue_never_adopts_another_editors_revision_or_identity(game, tmp_path, replaced):
    app, studio, spec = game
    author = studio()
    _author(app, author, spec)
    path = tmp_path / "Blade.cdmw"
    original = _export(app, author, path)
    (row,) = list_saved_work(tmp_path / "drafts")
    launch = prepare_item_package_launch(tmp_path / "drafts", row.row_id)
    editor = studio()
    _continue(app, editor, launch)
    editor.draft.display_names = {"eng": "My edited title"}
    _rebuild(app, editor)

    external = studio()
    external.saved_work_root = None
    _author(app, external, spec)
    external.draft.max_stack_count = 99
    _rebuild(app, external)
    if replaced:
        updated = _export(app, external, tmp_path / "Replacement.cdmw")
        updated.path.replace(path)
        assert updated.identity != original.identity
        with pytest.raises(ValueError, match="replaced"):
            prepare_item_package_launch(tmp_path / "drafts", row.row_id)
    else:
        updated = _export(app, external, path, update=True)
        assert updated.identity == original.identity and updated.digest != original.digest
        reopened = prepare_item_package_launch(tmp_path / "drafts", row.row_id)
        assert not reopened.from_saved_draft and reopened.draft.max_stack_count == 99

    before = path.read_bytes()
    messages = []
    editor.status_message.connect(lambda message, failed: messages.append(message) if failed else None)
    editor.start_independent_export(str(path), update=True)
    _pump(app, lambda: not editor.busy)
    assert any("changed since" in message for message in messages)
    assert path.read_bytes() == before
    assert _export(app, editor, tmp_path / "MyCopy.cdmw").identity != updated.identity


def test_legacy_or_unpaired_draft_uses_the_package_recipe(game, tmp_path):
    from cdmw.services.item_package_saved_work import update_item_package_details

    app, studio, spec = game
    author = studio()
    _author(app, author, spec)
    written = _export(app, author, tmp_path / "Blade.cdmw")
    root = tmp_path / "drafts"
    (record,) = read_item_package_index(root)
    path = root / record["draft_dir"] / ITEM_DRAFT_NAME
    path.write_bytes(encode_draft(replace(author.draft, max_stack_count=77)))
    for changes in ({}, {"package_digest": ""}):
        update_item_package_details(root, record["id"], changes)
        launch = prepare_item_package_launch(root, record["id"])
        assert not launch.from_saved_draft and launch.draft.max_stack_count == 3
        assert launch.digest == written.digest


def test_saved_draft_keeps_currency_identity_after_template_reorder(game, tmp_path):
    """Only the order of the template's two currency entries changes across game snapshots."""
    from cdmw.core.iteminfo_row import parse_iteminfo_row, rebuild_stat_block
    from cdmw.core.structured_binary_editor import parse_pabgh_table
    from unittest.mock import patch
    from tests.test_new_item_provenance import current_files

    app, studio, spec = game
    author = studio()
    _author(app, author, spec)
    path = tmp_path / "Blade.cdmw"
    author.draft.grid_values[(0, 1)] = 8888
    _rebuild(app, author)
    _export(app, author, path)
    (row,) = list_saved_work(tmp_path / "drafts")
    launch = prepare_item_package_launch(tmp_path / "drafts", row.row_id)
    expected = read_item_package_file(path).spec.buy_price_edits
    assert expected[0].item_key == 1

    files = current_files()
    body_path = "gamedata/binarystaticinfo__/bin/iteminfo.staticinfobody"
    header_path = body_path.replace("body", "header")
    body = files[body_path]
    for directory, start, end in parse_pabgh_table(files[header_path], payload=body).row_spans(len(body)):
        if directory.row_id != spec.template_key:
            continue
        item = parse_iteminfo_row(body[start:end])
        levels = tuple(replace(level, buy_prices=tuple(reversed(level.buy_prices))) for level in item.enchant_levels)
        edited = rebuild_stat_block(replace(item, enchant_levels=levels))
        assert len(edited) == end - start
        files[body_path] = body[:start] + edited + body[end:]
    with patch("tests.test_new_item_provenance.current_files", return_value=files):
        service, snapshot, _ = setup_game(tmp_path / "afterPatch")

    editor = studio()
    editor.service, editor.snapshot = service, snapshot
    _continue(app, editor, launch)
    assert editor.stat_grid().columns[1].key == 15
    _rebuild(app, editor)
    _export(app, editor, editor.continued_package_path, update=True)
    assert read_item_package_file(path).spec.buy_price_edits == expected


def test_restore_remaps_stats_preserves_added_columns_and_refuses_missing_keys(game, tmp_path):
    from cdmw.domain.new_item.spec import BuyPriceEdit
    from cdmw.ui.new_item.continue_launch import ItemPackageLaunch

    app, studio, spec = game
    editor = studio()
    editor.set_template(spec.template_key)
    stat = editor.stat_grid().columns[0].key
    other, extra = sorted(set(editor.snapshot.status_names) - {stat})[:2]
    row = editor.snapshot.row(spec.template_key)
    levels = tuple(replace(level, stats=(replace(level.stats[0], status_key=other), *level.stats))
                   for level in row.enchant_levels)
    rows = {**editor.snapshot.rows, spec.template_key: replace(row, enchant_levels=levels)}
    editor.snapshot = replace(editor.snapshot, rows=rows)
    draft = replace(editor.draft, extra_stat_keys=[extra], extra_levels=3, grid_values={(0, 0): 57})
    launch = ItemPackageLaunch(tmp_path / "Item.cdmw", "a" * 32, "Item", draft,
                               stat_edits=(StatEdit(0, stat, 57),), from_saved_draft=True)
    editor.restore_continued_item(launch)
    assert editor.stat_grid().columns[1].key == stat
    assert editor.draft.grid_values == {(0, 1): 57}
    assert editor.draft.extra_stat_keys == [extra] and editor.draft.extra_levels == 3
    previous = editor.draft
    with pytest.raises(ValueError, match="currency 999999"):
        editor.restore_continued_item(replace(launch, buy_price_edits=(BuyPriceEdit(0, 999999, 42),)))
    with pytest.raises(ValueError, match="stat 999999"):
        editor.restore_continued_item(replace(launch, stat_edits=(StatEdit(0, 999999, 42),)))
    assert editor.draft is previous


def test_a_listed_package_without_a_draft_continues_from_its_recipe(game, tmp_path):
    app, studio, spec = game
    author = studio()
    author.saved_work_root = None
    _author(app, author, spec)
    expected = author.current_spec()
    _export(app, author, tmp_path / 'Shared.cdmw')
    assert not (tmp_path / 'drafts').exists()
    add_item_package_file(tmp_path / 'drafts', tmp_path / 'Shared.cdmw')
    (row,) = list_saved_work(tmp_path / 'drafts')
    assert not row.has_draft
    launch = prepare_item_package_launch(tmp_path / 'drafts', row.row_id)
    assert not launch.from_saved_draft
    again = studio()
    _continue(app, again, launch)
    rebuilt = again.current_spec()
    for name in ('template_key', 'display_names', 'descriptions', 'placement', 'max_stack_count',
                 'stat_edits', 'buy_price_edits', 'price_edits', 'icon', 'model_source'):
        assert getattr(rebuilt, name) == getattr(expected, name), name
    assert again.start_plan()
    _pump(app, lambda: again.has_current_plan)


def test_a_continued_custom_icon_falls_back_to_the_package_icon(game, tmp_path):
    from tests.test_new_item_service import _fake_dds

    app, studio, spec = game
    controller = studio()
    controller.set_template(spec.template_key)
    draft = replace(draft_from_spec(spec), icon=IconSource.GENERATED, icon_source_path=str(tmp_path / 'moved.png'))
    from cdmw.ui.new_item.continue_launch import ItemPackageLaunch

    controller.restore_continued_item(ItemPackageLaunch(tmp_path / 'x.cdmw', 'd' * 32, 'X', draft, icon_data=_fake_dds()))
    assert controller.start_plan()
    _pump(app, lambda: controller.has_current_plan)
    assert controller.plan.independent_inputs[2] == _fake_dds()
    controller.forget_continued_package()
    failures = []
    controller.plan_failed.connect(lambda message, _issues: failures.append(message))
    controller.invalidate_plan()
    controller.start_plan()
    assert failures and 'does not exist' in failures[-1]


def test_packages_from_other_tools_are_listed_but_not_continued(tmp_path, monkeypatch):
    drafts, package = tmp_path / 'drafts', tmp_path / 'Prefab.cdmw'
    package.write_bytes(b'x')
    register_item_package(drafts, package_path=package, identity='p' * 32, title='Prefab', draft_bytes=None)
    (row,) = list_saved_work(drafts)

    class Package:
        identity, title = 'p' * 32, 'Prefab'
        manifest = {'modules': [{'type': 'prefab.edit'}]}

    monkeypatch.setattr(packages, 'read_package', lambda *_args, **_kwargs: Package())
    monkeypatch.setattr('cdmw.services.independent_mod_package.has_legacy_item', lambda _package: False)
    with pytest.raises(ValueError, match='not written by Create New Item'):
        prepare_item_package_launch(drafts, row.row_id)


def test_a_baked_package_model_is_never_given_its_settings_twice():
    from cdmw.domain.new_item.surface import SurfaceEdit
    from cdmw.services.new_item_planning import ModelFiles, NewItemPlanError, baked_model_files, require_baked_appearance

    files = baked_model_files(ModelFiles(b'pac'), None, (), (), glow=None, material_route=MaterialRoute.PLAIN_PBR)
    require_baked_appearance(files, None, (), (), 'Blade', glow=None, material_route='plain_pbr')
    with pytest.raises(NewItemPlanError, match='Import the source model again'):
        require_baked_appearance(files, None, (('blade', SurfaceEdit()),), (), 'Blade', glow=None,
                                 material_route=MaterialRoute.PLAIN_PBR)


def test_a_continued_finished_model_refuses_glow_and_route_edits(game, tmp_path):
    """Glow and the material route are written into a package's finished model like the rest.

    Continue used to plan these edits without applying them: Update kept the old glow and route.
    """
    from cdmw.domain.new_item.spec import ModelSource
    from cdmw.services.new_item_planning import ModelFiles
    from cdmw.ui.new_item.continue_launch import ItemPackageLaunch

    app, studio, spec = game
    controller = studio()
    draft = replace(draft_from_spec(spec), model_source=ModelSource.IMPORTED, material_route=MaterialRoute.PLAIN_PBR,
                    glow_parts=('blade',), glow_color=(0.2, 0.4, 1.0), glow_intensity=6.0)
    launch = ItemPackageLaunch(tmp_path / 'Blade.cdmw', 'g' * 32, 'Blade', draft,
                               model=ModelFiles(b'pac', material_route='plain_pbr'))
    failures = []
    controller.plan_failed.connect(lambda message, _issues: failures.append(message))

    def plan_after(edit):
        failures.clear()
        _continue(app, controller, launch)
        edit(controller.draft)
        controller.invalidate_plan()
        controller.start_plan()
        _pump(app, lambda: not controller.busy)
        return failures[-1] if failures else ''

    assert 'Import the source model again' not in plan_after(lambda draft: None)
    for edit in (lambda draft: setattr(draft, 'glow_color', (1.0, 0.0, 0.0)),
                 lambda draft: setattr(draft, 'glow_intensity', 9.0),
                 lambda draft: setattr(draft, 'glow_parts', ()),
                 lambda draft: setattr(draft, 'material_route', MaterialRoute.BUILDER)):
        message = plan_after(edit)
        assert 'Import the source model again' in message and 'glow' in message, message


def test_drafts_and_mods_page_shows_a_package_row_and_routes_continue(tmp_path):
    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage

    app = QApplication.instance() or QApplication([])
    drafts, package = tmp_path / 'drafts', tmp_path / 'Blade.cdmw'
    package.write_bytes(b'package')
    register_item_package(drafts, package_path=package, identity='i' * 32, title='Blade', draft_bytes=b'{}',
                          template_name='Sword_A')
    page = SavedWorkPage(draft_root=drafts)
    continued = []
    page.continue_requested.connect(continued.append)
    try:
        page.show()
        _pump(app, lambda: page.table.rowCount() == 1 and page.status_code(page.rows()[0]) == STATUS_PACKAGE_FOUND)
        page.table.selectRow(0)
        assert page.kind_value.text() == 'Item package'
        assert page.game_file_value.toolTip() or page.game_file_value.text()
        assert page.status_value.text() == 'Package file found'
        assert page.delete_button.text() == 'Remove from List...'
        assert not page.duplicate_button.isEnabled() and page.continue_button.isEnabled()
        assert page.table.item(0, 2).text() == 'New item based on Sword_A'
        assert page.table.item(0, 2).toolTip() == str(package.resolve())
        page.continue_button.click()
        assert [row.package_path for row in continued] == [package.resolve()]
    finally:
        page.close()
        page.deleteLater()


def test_a_painted_shader_mask_does_not_stop_the_package_recipe():
    # Painted cutout, blending and eye-cover masks are already in the model's
    # textures; v1 has no wire type for them, as for translucency masks.
    from cdmw.domain.mesh.shader_controls import EYE_COVER, ShaderControls
    from cdmw.domain.new_item.authoring import VariantAppearance
    from cdmw.services.independent_item_codec import decode, encode

    mask = TransparencyMask(2, 1, b'\x00\xff')
    cutout = ShaderControls('SkinnedMeshWing', cutout_mask=mask)
    cover = ShaderControls(EYE_COVER.shader, transparency_mask=mask, surface_response_mask=mask)
    spec = replace(shop_spec('Masked'), shader_controls=(('blade', cutout), ('gem', cover)))
    spec = replace(spec, variants=(VariantAppearance('a.prefab', 'a.pac', shader_controls=(('blade', cutout),)),))
    with pytest.raises(Exception, match='ShaderControls'):
        encode(spec)
    prepared = packages._prepared_spec(spec)
    decoded = decode(encode(prepared))
    assert dict(decoded.shader_controls) == {
        'blade': ShaderControls('SkinnedMeshWing'), 'gem': ShaderControls(EYE_COVER.shader)}
    assert decoded.variants[0].shader_controls == (('blade', ShaderControls('SkinnedMeshWing')),)
