"""The same owned category witnesses exercise the Python and Full catalogue paths."""
import json
import struct
import subprocess
from pathlib import Path

import pytest

from cdmw.core.item_index import ArchiveItemRecord, _classify_archive_asset_catalog_category_group

CASES = json.loads((Path(__file__).resolve().parents[1] / "tools/dotnet_archive_backend/tests/Cdmw.FullArchive.Tests/ItemCatalogueDefinitions.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,slot,category,group", CASES)
def test_definition_beats_translated_and_related_asset_words(name, slot, category, group):
    item = ArchiveItemRecord(1, name, "Bow Helmet Crate", equip_type=slot,
                             localized_names=("boots necklace sword",),
                             model_stems=["horse_armor"], pac_files=["necklace.pac"])
    assert _classify_archive_asset_catalog_category_group(item) == (category, group)


NAMING_CASES = json.loads((Path(__file__).resolve().parents[1] / "tools/dotnet_archive_backend/tests/Cdmw.FullArchive.Tests/ItemCatalogueNamingCases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", NAMING_CASES, ids=[case["name"] for case in NAMING_CASES])
def test_naming_fallback_ignores_translations_and_model_subpart_words(case):
    item = ArchiveItemRecord(1, case["name"], case["display"], localized_names=tuple(case["localized"]),
                             game_category=case.get("game_category", -1), item_type=case.get("item_type", -1),
                             model_stems=list(case["models"]), pac_files=[stem + ".pac" for stem in case["models"]])
    assert _classify_archive_asset_catalog_category_group(item) == (case["category"], case["group"])


def test_indexed_slot_and_worn_player_selectors_are_read_from_their_fields(tmp_path):
    from cdmw.core.archive_accelerator import find_native_archive_accelerator
    from cdmw.core.stringinfo_table import stringinfo_key
    from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header

    executable = find_native_archive_accelerator()
    if executable is None:
        pytest.skip("Build the archive accelerator to run the indexed catalog test.")

    def table(name, rows):
        body = bytearray()
        header = []
        for key, label, data in rows:
            header.append((key.to_bytes(4, "little"), label, len(body), len(data)))
            body.extend(data)
        (tmp_path / f"{name}.bin").write_bytes(body)
        (tmp_path / f"{name}_header.bin").write_bytes(encode_staticinfo_3840_header(4, header))

    def prefab(*selectors, role=0):
        return (struct.pack("<3f5I", 1, 1, 1, 1, 222, 0, 0, len(selectors))
                + b"".join(struct.pack("<I", stringinfo_key(value)) for value in selectors)
                + struct.pack("<IBBB", 0, 0, 0, role))

    helm, hand = 0x7AC00001, 0x7AC00002
    table("equiptypeinfo", [(key, slot, struct.pack("<IIB", key, i, 0))
                            for i, (key, slot) in enumerate(((helm, "Helm"), (hand, "Hand")))])

    def item(key, slot, *variants, damage=False):
        # A foreign slot and player selector elsewhere in the row must never
        # override the actual fields. The final 24 bytes are inventory routes.
        data = bytearray(162)
        struct.pack_into("<II", data, 0, key, key - 100)
        data[51] = 24
        struct.pack_into("<I", data, 81, slot)
        struct.pack_into("<H", data, 111, 442 if slot else 3001)
        for tag in (0x70, 0x71):
            data += struct.pack("<BIII", 7, tag, key, 8) + b"12345678"
        data += b"\0" + struct.pack("<I", 0)
        data += struct.pack("<II", hand, stringinfo_key("player_2")) + bytes(8)
        data += struct.pack("<I", len(variants)) + b"".join(variants)
        data += bytes(23 if damage else 24)
        return key, f"Sample_{key}", bytes(data)

    table("iteminfo", [
        item(100, helm, prefab("player_1"), prefab("player_2", role=3)),
        item(101, helm, prefab("player_1"), prefab("player_2", "player_5")),
        item(102, helm, prefab("human_female")),
        item(103, helm, prefab()),
        item(104, helm, prefab("player_2"), damage=True),
        item(105, 0, prefab("player_3")),
        item(106, helm, prefab("player_3", "player_4", "player_6")),
    ])
    entries, report = tmp_path / "entries.tsv", tmp_path / "catalog.json"
    entries.write_text("", encoding="utf-8")
    subprocess.run([executable, "item-index-job", entries, tmp_path, report], check=True, timeout=30)
    catalog = json.loads(report.read_bytes())
    assert catalog["catalog_schema"] == 4
    rows = {r["item_id"]: r for r in catalog["items"]}
    assert [rows[i]["wearer_mask"] for i in range(100, 107)] == [1, 19, 0, 64, -1, -1, 44]
    assert rows[100]["equip_type"] == "Helm" and rows[100]["item_type"] == 24
    assert rows[105]["equip_type"] == "" and rows[105]["game_category"] == 3001
