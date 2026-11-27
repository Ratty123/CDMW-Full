"""The 102 DLC ship parts of the installed game, read-only.

Opt-in (`-m real_game -o addopts=`): reads the installed archives and writes nothing. For
every shipped part it proves the gimmick graph resolves and decodes, the docking records
round-trip, a clone with a material edit plans with real prefab rewriting (each written
prefab decodes back to the end with its new paths), and every cross-hull unlock is
either backed by a shipped donor or refused. Textures the archives lack (stern lamps and
decorations) are counted, not failed: the preview falls back to the root for those.

Census of 2026-11-25 (game 1.0.0.3732): 102 parts, 63 sails, 172 gimmicks, 258 distinct prefabs.
Floors sit at those counts so a patch that drops parts fails loudly.
"""

from __future__ import annotations

import collections
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_game

BIN = "gamedata/binarystaticinfo__/bin/"


@pytest.fixture(scope="module")
def installed():
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.iteminfo_row import parse_status_names
    from cdmw.domain.archives.filters import archive_entry_dlc_layer
    from cdmw.services.new_item_snapshot import TablePair, _parse_names_by_key
    from cdmw.services.ship_parts_service import ShipPartsSource, load_ship_catalog
    from tools.placement_studio import corpus

    root = Path(os.environ.get("CDMW_GAME_ROOT") or corpus.game_root())
    if not root.is_dir():
        pytest.skip("needs the installed game")
    by_path = {}
    for _package, entry in corpus._iter_archive_entries(root):
        path = corpus.normalize_game_path(entry.path)
        old = by_path.get(path)
        if old is None or archive_entry_dlc_layer(entry) > archive_entry_dlc_layer(old):
            by_path[path] = entry
    cache: dict[str, bytes] = {}

    def read(path):
        if path not in cache:
            cache[path] = bytes(read_archive_entry_data(by_path[path])[0])
        return cache[path]

    tables = {path[len(BIN):-len(".staticinfobody")]: (path, path[:-len("staticinfobody")] + "staticinfoheader")
              for path in by_path if path.startswith(BIN) and path.endswith(".staticinfobody")}
    equip = _parse_names_by_key(TablePair(None, None, read(tables["equiptypeinfo"][0]), read(tables["equiptypeinfo"][1])))
    status = parse_status_names(read(tables["statusinfo"][0]), read(tables["statusinfo"][1]))
    paloc = "gamedata/stringtable/binary__/eng/item.paloc"
    source = ShipPartsSource(entry_of=by_path.get, read_game=read, tables=tables, status_names=status,
                             equip_type_names=equip, item_paloc={"eng": paloc} if paloc in by_path else {})
    # Size and nanosecond mtime of every .pamt/.paz and mount list: the sweep must leave them as they were.
    before = corpus.package_signature(root)
    return source, load_ship_catalog(source), (root, before)


def test_every_shipped_ship_part_resolves(installed, record_property):
    _source, catalog, _before = installed
    parts = catalog.parts
    assert len(parts) >= 102 and not catalog.left_out
    slots = collections.Counter(part.slot for part in parts)
    assert slots["ShipSail"] >= 63 and slots["ShipFigurehead"] >= 13 and slots["ShipStern"] >= 11
    hulls = collections.Counter(name for part in parts for name in part.hulls)
    assert not [name for name in hulls if name.startswith("#")], hulls
    assert hulls["large"] >= 49 and hulls["standard"] >= 39 and hulls["small"] >= 29
    assert all(part.table == "iteminfo.dlc_01" for part in parts)  # the delivery layer's premise
    gimmicks = {key for part in parts for key in part.graph.gimmick_keys}
    prefabs = {node.path for part in parts for node in part.graph.nodes()}
    assert len(gimmicks) >= 172 and len(prefabs) >= 258
    assert all(node.exists and node.walk_complete for part in parts for node in part.graph.nodes())
    assert all(part.graph.meshes() and part.graph.placements() for part in parts)
    pipelines = collections.Counter(part.pipeline for part in parts)
    forms = collections.Counter(part.graph.docking_form for part in parts)
    assert forms["single"] >= 63 and forms["list"] >= 39 and not forms["none"]
    missing = {path for part in parts for path in part.graph.missing}
    assert all(path.endswith(".dds") for path in missing), sorted(missing)[:10]
    record_property("pipelines", dict(pipelines))
    record_property("parts_with_missing_textures", sum(1 for part in parts if part.graph.missing))
    record_property("missing_textures", len(missing))


def test_docking_records_round_trip_on_every_part(installed):
    from cdmw.core.ship_gimmick_graph import (DOCK_LIST_FIELD, append_docking_elements, docking_bindings,
                                              docking_element, item_gimmick_family, rebind_item_gimmicks)

    source, catalog, _before = installed
    for part in catalog.parts:
        raw = source.rows(part.table)[part.item_key]
        family = item_gimmick_family(raw)
        moved = rebind_item_gimmicks(raw, {key: 1990100 + index for index, key in enumerate(family)})
        assert rebind_item_gimmicks(moved, {1990100 + index: key for index, key in enumerate(family)}) == raw
        listed = [b for b in docking_bindings(raw) if b.field == DOCK_LIST_FIELD]
        if listed:
            grown = append_docking_elements(raw, [docking_element(raw, listed[-1])])
            assert docking_element(grown, docking_bindings(grown)[-1]) == docking_element(raw, listed[-1])


def test_every_part_clones_with_real_prefab_rewriting(installed, record_property):
    from cdmw.core.prefab_binary import decode_prefab_binary
    from cdmw.core.pami_material import read_material_sidecar
    from cdmw.domain.ship_parts.recipe import KIND_COLOR, MaterialEdit, ShipPartClone, ShipPartEdit, ShipRecipe
    from cdmw.services.ship_parts_service import plan_ship_mod

    source, catalog, _before = installed
    outcome = collections.Counter()
    for part in catalog.parts:
        # Edit the deepest editable material file, so child prefabs must be owned too.
        candidates = [cand for node in reversed(part.graph.nodes()) for cand in node.sidecars]
        candidates.extend(part.graph.sidecars())
        sidecar = colour = texture = None
        seen_sidecars: set[str] = set()
        for cand in candidates:
            if cand in seen_sidecars:
                continue
            seen_sidecars.add(cand)
            document = read_material_sidecar(source.read(cand), cand)
            col = next((p for p in document.parameters if p.kind == "color"), None)
            tex = next((p for p in document.parameters if p.kind == "texture"), None)
            if col is not None or tex is not None:
                sidecar, colour, texture = cand, col, tex
                break
        assert sidecar is not None, part.label
        edit = (MaterialEdit(colour.name, "0.5 0.25 0.125", kind=KIND_COLOR, file=sidecar, material=colour.material)
                if colour else MaterialEdit(texture.name, texture.value, file=sidecar, material=texture.material))
        recipe = ShipRecipe(clones=(ShipPartClone(donor=part.item_key, names={"eng": f"Copy {part.item_key}"},
                                                  edit=ShipPartEdit(materials=(edit,))),))
        plan = plan_ship_mod(source, catalog, recipe)
        stem = f"_cdmw{plan.clones[next(iter(plan.clones))]['item_key']}"
        prefabs = [path for path in plan.additions if path.endswith(".prefab")]
        assert len([path for path in prefabs if stem in path]) == len(part.graph.gimmick_keys)
        exists = lambda path: path in plan.additions or source.has(path)
        cloned_sidecar = next(path for path in plan.additions if path.endswith((".pami", ".pac_xml")))
        referenced = False
        for path in prefabs:
            decoded = decode_prefab_binary(plan.additions[path][1])
            assert decoded.walk_complete, path
            # Every material, mesh and child prefab the written prefab names exists.
            for item in decoded.resource_strings():
                resource = item.text.lower().strip("/")
                if resource.endswith((".pami", ".pac", ".pam")):
                    assert exists(resource), (path, resource)
                    referenced |= resource == cloned_sidecar or resource.endswith(".pac")
            for child in decoded.types:
                if child.is_nested_prefab:
                    head, _, rest = child.type_name.lower().strip("/").partition("/")
                    assert exists(f"{head}/bin__/{rest}"), (path, child.type_name)
        assert referenced, part.label
        outcome["children_owned"] += sum(1 for path in prefabs if stem not in path)
        outcome["pass"] += 1
    record_property("clone_outcome", dict(outcome))
    assert outcome["pass"] == len(catalog.parts)


def test_cross_hull_unlocks_are_backed_or_refused(installed, record_property):
    from cdmw.domain.ship_parts.catalog import HULLS
    from cdmw.domain.ship_parts.hulls import HullUnlockRefused, plan_hull_unlock

    _source, catalog, _before = installed
    facts = catalog.facts()
    tally = collections.Counter()
    for part in catalog.parts:
        for item in HULLS:
            if item.key in part.hulls:
                continue
            try:
                unlock = plan_hull_unlock(part.facts(), (item.key,), facts)
            except HullUnlockRefused:
                tally["refused"] += 1
                continue
            assert unlock.donors[item.key] != part.item_key
            tally["backed"] += 1
    record_property("cross_hull", dict(tally))
    assert tally["backed"] and tally["refused"]


def test_the_sweep_left_the_game_archives_untouched(installed):
    from tools.placement_studio import corpus

    _source, _catalog, (root, before) = installed
    assert corpus.package_signature(root) == before


def test_the_page_and_tools_entry_point_reads_the_game_folder(installed):
    from cdmw.services.ship_parts_service import open_ship_catalog

    _source, catalog, (root, _before) = installed
    source, opened = open_ship_catalog(root)
    assert [part.item_key for part in opened.parts] == [part.item_key for part in catalog.parts]
    assert "eng" in source.item_paloc and len(opened.shops) >= 6
    again = open_ship_catalog(root)
    assert again[1] is opened  # cached until a .pamt changes


def test_every_donor_has_its_texts(installed):
    from cdmw.core.paloc_format import parse_paloc
    from cdmw.domain.new_item.allocation import localization_keys

    source, catalog, _before = installed
    base = source.item_paloc["eng"]
    index = dict(parse_paloc(source.read(base), name=base).index())
    dlc = base.replace("item.paloc", "item.dlc_01.paloc")
    if source.has(dlc):
        index.update(parse_paloc(source.read(dlc), name=dlc).index())
    missing = [part.item_key for part in catalog.parts if str(localization_keys(part.item_key)[0]) not in index]
    assert not missing, missing


def test_every_shipped_pac_parses(installed, record_property):
    from cdmw.modding.mesh_parser import parse_pac

    source, catalog, _before = installed
    pacs = sorted({mesh for part in catalog.parts for mesh in part.graph.meshes() if mesh.endswith(".pac")})
    failed = []
    for path in pacs:
        try:
            parse_pac(source.read(path), path.rsplit("/", 1)[-1])
        except Exception as exc:  # noqa: BLE001 - counted and reported
            failed.append((path, str(exc)[:120]))
    record_property("pac_parse", {"parsed": len(pacs) - len(failed), "failed": failed})
    assert len(pacs) >= 21 and not failed, failed


def test_every_part_assembles_with_the_real_parsers(installed, record_property):
    from cdmw.services.new_item_ship_parts import ShipTemplateError, assembled_preview_scene, ship_preview_mesh

    source, catalog, _before = installed
    parsed = {}

    def parse(path, data):
        if path not in parsed:
            from cdmw.services.new_item_ship_parts import _parse_mesh

            parsed[path] = _parse_mesh(path, data)
        return parsed[path]

    tally, failures = collections.Counter(), []
    for part in catalog.parts:
        scene = assembled_preview_scene(part, source.has)
        try:
            mesh, notes = ship_preview_mesh(scene, source.read_or_none, parse=parse)
        except ShipTemplateError as exc:
            tally["failed"] += 1
            failures.append((part.item_key, str(exc)[:120]))
            continue
        left_out = sum(1 for note in notes if note.startswith("Left out"))
        tally["root_only" if scene.root_only else "parts_left_out" if left_out else "assembled"] += 1
        tally["meshes"] += len(scene.parts) - left_out
        assert mesh.submeshes
    record_property("preview", {**tally, "failures": failures})
    assert not tally["failed"], failures
