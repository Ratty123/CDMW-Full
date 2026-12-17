"""`tools/diff_static_schemas.py`: the executable-label differ, on synthetic label bytes."""

import json

import pytest

from tools import diff_static_schemas as differ


def label(owner: str, name: str, particle: str = "를") -> bytes:
    return f"{owner}의 {name}{particle} 읽어들이는데 실패했다.".encode("utf-8") + b"\0\0\0"


def blob(owner: str, names, *, noise=b"\x00garbage\x00") -> bytes:
    """Labels as the executable stores them: reverse field order, padded with other bytes."""
    return noise + b"".join(label(owner, name, "을" if i % 2 else "를") for i, name in enumerate(reversed(names))) + noise


def detectinfo_fields():
    return differ.schema_fields("detectinfo")["DetectInfo"]


def test_labels_are_read_in_field_order_with_either_particle():
    labels = differ.scan_labels(blob("DetectInfo", ["_stringKey", "_key", "_isBlocked"]) + label("Other", "_x"))

    assert differ.exe_order(labels, "DetectInfo") == ["_stringKey", "_key", "_isBlocked"]
    assert differ.exe_order(labels, "Other") == ["_x"] and differ.exe_order(labels, "Missing") == []


def test_the_current_layouts_match_labels_that_name_the_same_fields():
    labels = differ.scan_labels(blob("DetectInfo", detectinfo_fields())
                                + blob("DetectDetailData", ["_detectDetailDataListNew"]))

    (table,) = differ.diff_tables(labels, ["detectinfo"])

    assert table.generation == "3999" and not table.differs
    detect = next(owner for owner in table.owners if owner.owner == "DetectInfo")
    assert detect.labelled and not detect.added and not detect.removed


@pytest.mark.parametrize("kind, owner, field", [
    ("inventory", "InventoryMoveData", "_keyGuideText"),
    ("factionnode", "FactionScheduleInfo", "_operationName"),
])
def test_key_references_keep_their_nested_field_labels(kind, owner, field):
    names = differ.schema_fields(kind)[owner]
    assert field in names
    (table,) = differ.diff_tables(differ.scan_labels(blob(owner, names)), [kind])
    assert table.generation == "4084" and not table.differs


def test_an_added_field_is_reported_with_its_neighbours():
    names = list(detectinfo_fields())
    names.insert(names.index("_isBlocked") + 1, "_newSwitch")

    diff = differ.diff_owner("DetectInfo", detectinfo_fields(), names)

    assert diff.differs and diff.added == ("_newSwitch",) and diff.removed == ()
    assert diff.hints == (("_newSwitch", "_isBlocked", names[names.index("_newSwitch") + 1]),)


def test_a_renamed_field_is_paired_by_its_neighbour():
    schema = ["_stringKey", "_key", "_isBlocked", "_groupName", "_skillKeyList"]
    labels = ["_stringKey", "_key", "_isBlocked", "_groupType", "_groupName", "_skillInfoList"]

    diff = differ.diff_owner("SkillGroupInfo", schema, labels)

    assert diff.added == ("_groupType", "_skillInfoList") and diff.removed == ("_skillKeyList",)
    assert diff.renamed == (("_skillKeyList", "_skillInfoList"),)


def test_a_class_without_labels_is_not_counted_as_a_difference():
    diff = differ.diff_owner("Unlabelled", ["_a"], [])

    assert not diff.labelled and not diff.differs


def test_known_label_gaps_are_reported_apart_and_do_not_fail():
    diff = differ.diff_owner("PatrolGroupSetData", ["_heightDiffLogoutDistance", "_spawnDistanceType"],
                             ["_heightDiffLogoutDistance", "_navigationMoveType", "_spawnDistanceType"])

    assert diff.added == ("_navigationMoveType",) and diff.known and not diff.differs


def test_the_command_reads_an_executable_and_exits_by_what_it_found(tmp_path, capsys):
    clean = tmp_path / "clean.exe"
    clean.write_bytes(blob("DetectInfo", detectinfo_fields()))
    changed = tmp_path / "changed.exe"
    changed.write_bytes(blob("DetectInfo", [*detectinfo_fields(), "_patchField"]))

    assert differ.main(["--exe", str(clean), "--table", "detectinfo"]) == 0
    report = tmp_path / "report.json"
    assert differ.main(["--exe", str(changed), "--table", "detectinfo", "--json", str(report)]) == 1
    out = capsys.readouterr().out
    assert "DetectInfo: added _patchField" in out and "between _detectDetailData and (end)" in out
    saved = json.loads(report.read_text(encoding="utf-8"))
    assert saved[0]["table"] == "detectinfo" and any(o["added"] == ["_patchField"] for o in saved[0]["owners"])
    assert differ.main(["--exe", str(tmp_path / "missing.exe")]) == 2
    with pytest.raises(SystemExit):
        differ.main(["--exe", str(clean), "--table", "no_such_table"])


def test_every_schema_table_has_a_current_layout_the_differ_can_walk():
    diffs = differ.diff_tables({}, ())

    assert {d.table for d in diffs} == set(differ.DECODED_TABLES)
    assert all(d.owners for d in diffs if d.table != "stockdata")
