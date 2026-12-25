"""Asset Research and texture jobs reading single files out of the whole loaded game."""

import struct
from pathlib import Path

import pytest

from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.archive_resident_index import ResidentArchiveIndex
from cdmw.core.text_search import DEFAULT_TEXT_SEARCH_EXTENSIONS, _EARLIER_DEFAULT_EXTENSIONS, saved_text_search_extensions
from cdmw.services.research_service import ResearchReferenceService
from cdmw.services.texture_job_service import _loaded_game_texture
from tests.archive_resident_index_fixtures import write_resident_index
from tests.test_new_item_service import build_package

LAYOUT = (
    '<Layout><Image texture="ui/icon/atlas.dds"/>'
    '<Control><Image texture="ui/icon/atlas.dds" getrect="8,4,24,20"/></Control></Layout>'
)


def _dds(width: int, height: int) -> bytes:
    return b"DDS " + struct.pack("<4I", 124, 0x1007, height, width) + bytes(108) + b"pixels"


@pytest.fixture
def game(tmp_path, monkeypatch):
    """A package folder of its own; reading the whole file list fails the test."""

    files = {
        "ui/hud/main.xml": LAYOUT.encode(),
        "gamedata/notes.xml": LAYOUT.encode(),
        "ui/icon/atlas.dds": _dds(256, 128),
        "character/texture/cloak.dds": _dds(64, 64),
        "character/texture/cloak_n.dds": _dds(64, 64),
        "character/texture/cloak_sp.dds": _dds(64, 64),
        "character/texture/cloister.dds": _dds(64, 64),
        "character/material/cloak.pac_xml": b'<Material texture="character/texture/cloak.dds"/>',
        "character/material/other.pac_xml": b'<Material texture="character/texture/cloister.dds"/>',
    }
    files.update({f"zz/unrelated_{index}.xml": b"<x/>" for index in range(200)})
    root = tmp_path / "packages"
    entries = parse_archive_pamt(build_package(root, files))
    source = write_resident_index(root, entries, tmp_path / "generation")
    index = source.open()

    def refuse(_self):
        raise AssertionError("went through every game file")

    monkeypatch.setattr(ResidentArchiveIndex, "__iter__", refuse)
    return source, index


def test_the_index_gives_paths_and_name_starts_as_the_game_loads_them(game):
    _source, index = game
    assert sorted(index.matching_paths((".pac_xml",))) == [
        "character/material/cloak.pac_xml", "character/material/other.pac_xml",
    ]
    names = [entry.path for entry in index.starting_with("character/texture/cloak")]
    assert names == ["character/texture/cloak.dds", "character/texture/cloak_n.dds", "character/texture/cloak_sp.dds"]
    assert len(list(index.starting_with("character/texture/", limit=2))) == 2
    assert list(index.starting_with("character/texture/zzz")) == []


def test_interface_limits_come_from_layouts_and_the_stored_texture_size(game):
    source, _index = game
    rows = ResearchReferenceService().build_ui_constraint_rows((), archive_source=source)
    assert [(row.source_path, row.related_path) for row in rows] == [("ui/hud/main.xml", "ui/icon/atlas.dds")]
    assert rows[0].match_count == 2
    assert (rows[0].texture_width, rows[0].texture_height) == (256, 128)
    assert (rows[0].rect_x, rows[0].rect_y) == (8, 4)


def test_references_read_the_files_a_search_confirmed(game):
    source, _index = game
    rows, _summary = ResearchReferenceService().resolve_material_references(
        (), "character/texture/cloak.dds", archive_source=source,
        source_paths=("character/material/cloak.pac_xml", "gone/from/the/game.pac_xml"),
    )
    assert [row.source_path for row in rows] == ["character/material/cloak.pac_xml"]


def test_material_files_are_found_by_the_name_of_their_texture(game):
    source, _index = game
    found = ResearchReferenceService().material_files(source, ("character/texture/cloak_n.dds", "ui/icon/atlas.dds"))
    assert [entry.path for entry in found] == ["character/material/cloak.pac_xml"]


@pytest.mark.parametrize("path", ("character/texture/cloak.dds", "0009/character/texture/cloak.dds"))
def test_a_texture_job_finds_its_original_with_or_without_the_package_folder(game, path):
    source, index = game
    package = next(iter(index.by_path["character/texture/cloak.dds"])).pamt_path.parent.name
    entry = _loaded_game_texture(source, path.replace("0009", package), None)
    assert entry is not None and entry.path == "character/texture/cloak.dds"
    assert _loaded_game_texture(source, f"{package}/character/texture/missing.dds", None) is None


def test_a_saved_list_of_the_earlier_default_types_moves_to_the_new_default():
    assert saved_text_search_extensions(_EARLIER_DEFAULT_EXTENSIONS) == DEFAULT_TEXT_SEARCH_EXTENSIONS
    assert saved_text_search_extensions("") == DEFAULT_TEXT_SEARCH_EXTENSIONS
    assert saved_text_search_extensions(".xml;.txt") == ".xml;.txt"
