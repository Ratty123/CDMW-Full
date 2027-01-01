from __future__ import annotations

import struct
import unittest
from unittest.mock import patch

import pytest

from cdmw.core.archive_format import hashlittle
from cdmw.core.stringinfo_table import (
    STRINGINFO_HASH_INIT,
    StringInfoFormatError,
    StringInfoRow,
    append_stringinfo_strings,
    build_stringinfo_row,
    parse_stringinfo,
    stringinfo_index,
    stringinfo_key,
)
from cdmw.core.structured_binary_editor import (
    append_table_rows,
    next_static_info_index,
    parse_pabgh_table,
    replace_table_row,
    set_row_static_info_index,
)


def _table(texts: list[str]) -> tuple[bytes, bytes]:
    # Module-qualified lookups so a patched key function applies to the fixture too.
    from cdmw.core import stringinfo_table as owner

    payload = bytearray()
    directory = bytearray()
    for text in texts:
        directory += struct.pack("<II", owner.stringinfo_key(text), len(payload))
        payload += owner.build_stringinfo_row(text)
    header = struct.pack("<H", len(texts)) + bytes(directory)
    return bytes(payload), header


class StringInfoTests(unittest.TestCase):
    def test_key_is_hashlittle_with_the_game_seed(self) -> None:
        self.assertEqual(stringinfo_key("cd_phm_01_sword_0109_r"), hashlittle(b"cd_phm_01_sword_0109_r", STRINGINFO_HASH_INIT))
        self.assertEqual(stringinfo_key("cd_phm_01_sword_0109_r"), 0xA12E1FCD)

    def test_rows_parse_and_index(self) -> None:
        payload, header = _table(["rootlevel", "cd_phm_01_sword_0109_r", "狼の牙"])
        rows = parse_stringinfo(payload, header, name="synthetic")
        self.assertEqual(rows, (
            StringInfoRow(stringinfo_key("rootlevel"), "rootlevel"),
            StringInfoRow(0xA12E1FCD, "cd_phm_01_sword_0109_r"),
            StringInfoRow(stringinfo_key("狼の牙"), "狼の牙"),
        ))
        self.assertEqual(stringinfo_index(rows)[0xA12E1FCD], "cd_phm_01_sword_0109_r")

    def test_off_layout_rows_are_refused(self) -> None:
        payload, header = _table(["rootlevel", "cd_phm_01_sword_0109_r"])
        wrong_key = bytearray(payload)
        struct.pack_into("<I", wrong_key, 0, 12345)
        with self.assertRaisesRegex(StringInfoFormatError, "does not parse|directory key"):
            parse_stringinfo(bytes(wrong_key), header)
        padding = bytearray(payload)
        padding[4] = 1
        with self.assertRaisesRegex(StringInfoFormatError, "non-zero padding"):
            parse_stringinfo(bytes(padding), header)
        length = bytearray(payload)
        struct.pack_into("<I", length, 9, 3)
        with self.assertRaisesRegex(StringInfoFormatError, "declares 3"):
            parse_stringinfo(bytes(length), header)
        # a text that does not hash to its key is not a StringInfo row
        forged = struct.pack("<I5sI", stringinfo_key("a"), b"\0" * 5, 1) + b"b"
        header_forged = struct.pack("<HII", 1, stringinfo_key("a"), 0)
        with self.assertRaisesRegex(StringInfoFormatError, "not keyed by its own hash"):
            parse_stringinfo(forged, header_forged)

    def test_append_adds_only_what_is_missing_and_returns_every_key(self) -> None:
        payload, header = _table(["rootlevel", "cd_phm_01_sword_0109_r"])
        new_payload, new_header, keys = append_stringinfo_strings(
            payload, header, ["cd_phm_01_sword_9109_l", "cd_phm_01_sword_0109_r", "cd_phm_01_sword_9109_r", "cd_phm_01_sword_9109_l"]
        )
        self.assertEqual(keys, (
            stringinfo_key("cd_phm_01_sword_9109_l"), 0xA12E1FCD, stringinfo_key("cd_phm_01_sword_9109_r"), stringinfo_key("cd_phm_01_sword_9109_l"),
        ))
        rows = parse_stringinfo(new_payload, new_header)
        self.assertEqual([row.text for row in rows], ["rootlevel", "cd_phm_01_sword_0109_r", "cd_phm_01_sword_9109_l", "cd_phm_01_sword_9109_r"])
        self.assertEqual(new_payload[: len(payload)], payload, "existing rows keep their bytes and offsets")
        self.assertEqual(struct.unpack_from("<H", new_header, 0)[0], 4)
        # nothing to add leaves both buffers untouched
        same_payload, same_header, _keys = append_stringinfo_strings(new_payload, new_header, ["rootlevel"])
        self.assertEqual((same_payload, same_header), (new_payload, new_header))

    def test_a_hash_collision_is_refused_rather_than_written(self) -> None:
        # hashlittle collisions are not constructible on demand, so stand the key
        # function in with one that collides on purpose (length of the text).
        with patch("cdmw.core.stringinfo_table.stringinfo_key", side_effect=lambda text: len(str(text))):
            payload, header = _table(["alpha"])
            with self.assertRaisesRegex(StringInfoFormatError, "already names 'alpha'"):
                append_stringinfo_strings(payload, header, ["gamma"])
            with self.assertRaisesRegex(StringInfoFormatError, "both hash to"):
                append_stringinfo_strings(payload, header, ["beta", "zeta"])
            # the same text twice in one call is fine and yields one row
            new_payload, new_header, keys = append_stringinfo_strings(payload, header, ["beta", "beta"])
            self.assertEqual(keys, (4, 4))
            self.assertEqual(len(parse_stringinfo(new_payload, new_header)), 2)


class TableAppendTests(unittest.TestCase):
    """The generic .pabgb/.pabgh row append that StringInfo (and ItemInfo) rides on."""

    def test_appends_rows_to_an_8_byte_directory(self) -> None:
        payload, header = _table(["a", "bb"])
        row = build_stringinfo_row("ccc")
        new_payload, new_header = append_table_rows(payload, header, [row])
        table = parse_pabgh_table(new_header, payload=new_payload)
        self.assertEqual([r.row_id for r in table.rows], [stringinfo_key("a"), stringinfo_key("bb"), stringinfo_key("ccc")])
        self.assertEqual(table.rows[-1].offset, len(payload))
        self.assertEqual(new_payload[len(payload):], row)

    def test_appends_rows_to_a_2_byte_key_directory(self) -> None:
        # rows: u16 key, u32 len, name -- the itemgroupinfo/storeinfo shape
        def row(key: int, name: bytes) -> bytes:
            return struct.pack("<HI", key, len(name)) + name

        rows = [row(10, b"alpha"), row(11, b"beta")]
        payload = b"".join(rows)
        header = struct.pack("<H", 2) + struct.pack("<HI", 10, 0) + struct.pack("<HI", 11, len(rows[0]))
        table = parse_pabgh_table(header, payload=payload)
        self.assertEqual((table.key_width, table.header_size), (2, 2))
        new_payload, new_header = append_table_rows(payload, header, [row(12, b"gamma"), row(13, b"delta")])
        table = parse_pabgh_table(new_header, payload=new_payload)
        self.assertEqual([r.row_id for r in table.rows], [10, 11, 12, 13])
        self.assertEqual(table.key_width, 2)
        self.assertEqual(new_payload[table.rows[3].offset:], row(13, b"delta"))

    def test_refusals(self) -> None:
        payload, header = _table(["a", "bb"])
        with self.assertRaisesRegex(ValueError, "already holds"):
            append_table_rows(payload, header, [build_stringinfo_row("a")])
        with self.assertRaisesRegex(ValueError, "already holds"):
            append_table_rows(payload, header, [build_stringinfo_row("c"), build_stringinfo_row("c")])
        with self.assertRaisesRegex(ValueError, "shorter than"):
            append_table_rows(payload, header, [b"\x01"])
        # a 1-byte count cannot go past 255 rows
        one_byte_rows = [struct.pack("<BI", i, 4) + b"row!" for i in range(255)]
        one_payload = b"".join(one_byte_rows)
        offsets = [i * 9 for i in range(255)]
        one_header = struct.pack("<B", 255) + b"".join(struct.pack("<BI", i, o) for i, o in zip(range(255), offsets))
        with self.assertRaisesRegex(ValueError, "does not parse|do not fit|count"):
            append_table_rows(one_payload, one_header, [struct.pack("<BI", 255, 4) + b"row!"])


class TableReplaceTests(unittest.TestCase):
    """replace_table_row: one row's bytes change, later offsets shift, keys and count stay."""

    def test_replacing_a_row_with_a_longer_and_a_shorter_one(self) -> None:
        payload, header = _table(["a", "bb", "ccc"])
        table = parse_pabgh_table(header, payload=payload)
        key_b = stringinfo_key("bb")
        # a longer row for "bb": rewrite the text to a longer one that keeps the key bytes
        longer = struct.pack("<I5sI", key_b, b"\0" * 5, 6) + b"bbbbbb"
        new_payload, new_header = replace_table_row(payload, header, key_b, longer)
        rebuilt = parse_pabgh_table(new_header, payload=new_payload)
        self.assertEqual([r.row_id for r in rebuilt.rows], [r.row_id for r in table.rows])
        self.assertEqual(len(new_payload), len(payload) + 4)
        spans = {r.row_id: (s, e) for r, s, e in rebuilt.row_spans(len(new_payload))}
        self.assertEqual(new_payload[spans[key_b][0]:spans[key_b][1]], longer)
        # the row before is untouched, the row after moved by +4 and kept its bytes
        old_spans = {r.row_id: (s, e) for r, s, e in table.row_spans(len(payload))}
        key_a, key_c = stringinfo_key("a"), stringinfo_key("ccc")
        self.assertEqual(spans[key_a], old_spans[key_a])
        self.assertEqual(spans[key_c][0], old_spans[key_c][0] + 4)
        self.assertEqual(new_payload[spans[key_c][0]:spans[key_c][1]], payload[old_spans[key_c][0]:old_spans[key_c][1]])
        # and back to a shorter row
        shorter = build_stringinfo_row("bb")
        back_payload, back_header = replace_table_row(new_payload, new_header, key_b, shorter)
        self.assertEqual((back_payload, back_header), (payload, header))

    def test_int_and_bytes_keys_and_two_byte_key_tables(self) -> None:
        def row(key: int, name: bytes) -> bytes:
            return struct.pack("<HI", key, len(name)) + name

        rows = [row(10, b"alpha"), row(11, b"beta"), row(12, b"gamma")]
        payload = b"".join(rows)
        offsets = [0, len(rows[0]), len(rows[0]) + len(rows[1])]
        header = struct.pack("<H", 3) + b"".join(struct.pack("<HI", k, o) for k, o in zip((10, 11, 12), offsets))
        new_payload, new_header = replace_table_row(payload, header, 11, row(11, b"beta-and-more"))
        table = parse_pabgh_table(new_header, payload=new_payload)
        self.assertEqual([r.row_id for r in table.rows], [10, 11, 12])
        self.assertEqual(table.rows[2].offset, offsets[2] + len(b"-and-more"))
        same_payload, same_header = replace_table_row(new_payload, new_header, (11).to_bytes(2, "little"), row(11, b"beta"))
        self.assertEqual((same_payload, same_header), (payload, header))

    def test_refusals(self) -> None:
        payload, header = _table(["a", "bb"])
        key_a = stringinfo_key("a")
        with self.assertRaisesRegex(ValueError, "begin with the row's own key"):
            replace_table_row(payload, header, key_a, build_stringinfo_row("zz"))
        with self.assertRaisesRegex(ValueError, "matches 0"):
            replace_table_row(payload, header, 424242, struct.pack("<I", 424242) + b"x")
        with self.assertRaisesRegex(ValueError, "keys are 4"):
            replace_table_row(payload, header, b"", b"")


class Indexed3840TableTests(unittest.TestCase):
    """Variable-length .staticinfoheader (key + stringKey + offset + size) introduced in 1.0.0.3840."""

    @staticmethod
    def _build_3840(rows: list[tuple[int, str, bytes]]) -> tuple[bytes, bytes]:
        from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header

        payload = bytearray()
        directory: list[tuple[bytes, str, int, int]] = []
        for row_id, string_key, body in rows:
            offset = len(payload)
            row_bytes = struct.pack("<I", row_id) + body
            payload += row_bytes
            directory.append((struct.pack("<I", row_id), string_key, offset, len(row_bytes)))
        return bytes(payload), encode_staticinfo_3840_header(4, directory)

    def test_indexed_3840_round_trip_append_and_replace(self) -> None:
        from cdmw.core.iteminfo_row import parse_iteminfo_row

        rows = [
            (100, "item_a", struct.pack("<IB", 42, 0)),
            (200, "item_b", struct.pack("<IB", 179, 0)),
        ]
        payload, header = self._build_3840(rows)
        table = parse_pabgh_table(header, payload=payload)
        self.assertEqual(table.header_format, "indexed_3840")
        self.assertEqual(table.key_layout, "indexed")
        self.assertEqual([r.string_key for r in table.rows], ["item_a", "item_b"])
        self.assertEqual([r.size for r in table.rows], [9, 9])
        self.assertEqual(next_static_info_index((payload, header)), 180)

        new_row_body = struct.pack("<IB", 180, 0) + b"\x00\x00"
        new_row = struct.pack("<I", 300) + new_row_body
        appended_payload, appended_header = append_table_rows(
            payload, header, [new_row], string_keys=["item_c"],
        )
        rebuilt = parse_pabgh_table(appended_header, payload=appended_payload)
        self.assertEqual([r.row_id for r in rebuilt.rows], [100, 200, 300])
        self.assertEqual(rebuilt.rows[2].string_key, "item_c")

        updated_row = set_row_static_info_index(new_row, table.key_width, 500)
        self.assertEqual(struct.unpack_from("<I", updated_row, 4)[0], 500)
        rep_payload, rep_header = replace_table_row(
            appended_payload, appended_header, 200, struct.pack("<IIB", 200, 179, 0) + b"\x01",
            string_key="item_b_renamed",
        )
        rep_table = parse_pabgh_table(rep_header, payload=rep_payload)
        self.assertEqual(rep_table.rows[1].string_key, "item_b_renamed")
        self.assertEqual(rep_table.rows[2].offset, 19)

        # Decode a full indexed ItemInfo row cleanly using string_key + key_layout="indexed"
        from cdmw.core.compact_static import table_generations
        from tests.test_static_table_records import _minimal

        root_3840 = next(prog for label, prog, _ in table_generations("iteminfo") if label == "3840")
        root_seq = root_3840 if isinstance(root_3840[0], str) else ("seq", *root_3840)
        item_buf = bytearray()
        _minimal(
            root_seq,
            item_buf,
            {"_key": struct.pack("<I", 100), "_staticInfoIndex": struct.pack("<I", 42)},
        )
        parsed = parse_iteminfo_row(bytes(item_buf), string_key="item_a", key_layout="indexed")
        self.assertEqual(parsed.key, 100)
        self.assertEqual(parsed.string_key, "item_a")

    def test_stringinfo_3840_parse_and_append(self) -> None:
        # Rows with _staticInfoIndex in 3..180 overlapping old offset ranges
        def body(static_idx: int, text: str) -> bytes:
            raw = text.encode("utf-8")
            return struct.pack("<IBI", static_idx, 0, len(raw)) + raw

        rows = [
            (stringinfo_key("alpha"), "", body(42, "alpha")),
            (stringinfo_key("beta"), "", body(179, "beta")),
        ]
        payload, header = self._build_3840(rows)
        parsed = parse_stringinfo(payload, header, name="stringinfo")
        self.assertEqual([r.text for r in parsed], ["alpha", "beta"])

        out_payload, out_header, keys = append_stringinfo_strings(
            payload, header, ["gamma"],
        )
        self.assertEqual(keys, (stringinfo_key("gamma"),))
        again = parse_stringinfo(out_payload, out_header, name="stringinfo")
        self.assertEqual([r.text for r in again], ["alpha", "beta", "gamma"])

    def test_string_plan_reuses_checked_directory_and_verifies_new_rows(self) -> None:
        from cdmw.core import structured_binary_editor as binary

        def table(text, index):
            return self._build_3840([(stringinfo_key(text), "", struct.pack("<IBI", index, 0, len(text)) + text.encode())])

        payload, header = table("base", 17)
        sibling = table("dlc", 520)
        with patch.object(binary, "_parse_staticinfo_3840_directory",
                          wraps=binary._parse_staticinfo_3840_directory) as read:
            data, out, keys = append_stringinfo_strings(
                payload, header, ["base", "upper", "lower", "upper"], extra_pairs=(sibling,))
        self.assertEqual([call.args[0] for call in read.call_args_list], [header, sibling[1], out])
        self.assertEqual(keys, tuple(map(stringinfo_key, ["base", "upper", "lower", "upper"])))
        self.assertEqual([row.text for row in parse_stringinfo(data, out)], ["base", "upper", "lower"])
        rows = parse_pabgh_table(out, payload=data).rows
        self.assertEqual([struct.unpack_from("<I", data, row.offset + 4)[0] for row in rows], [17, 521, 522])
        self.assertEqual(append_stringinfo_strings(data, out, ["upper", "lower"])[:2], (data, out))

    def test_indexed_directory_accepts_variable_keys_and_rejects_broken_spans(self) -> None:
        from cdmw.core.structured_binary_editor import _parse_staticinfo_3840_directory, encode_staticinfo_3840_header

        for width in (1, 2, 4, 8, 12):
            key = b"K" * width
            data = key + bytes(8)
            for count_width in (1, 2, 4):
                with self.subTest(key_width=width, count_width=count_width):
                    header = encode_staticinfo_3840_header(count_width, [(key, "甲", 0, len(data))])
                    table = _parse_staticinfo_3840_directory(header, data)
                    self.assertEqual((table.header_size, table.key_width), (count_width, width))
                    self.assertEqual(table.rows[0].string_key, "甲")
                    for invalid in (header[:-1], header + b"x", header.replace("甲".encode(), b"\xff" * 3)):
                        self.assertIsNone(_parse_staticinfo_3840_directory(invalid, data))
                    self.assertIsNone(_parse_staticinfo_3840_directory(header, data[:-1]))


@pytest.mark.real_game
class VanillaStringInfoTests(unittest.TestCase):
    def test_every_shipped_row_is_keyed_by_its_own_hash(self) -> None:
        from tools import new_item_corpus
        from tools.placement_studio import corpus

        root = corpus.game_root()
        if not root.is_dir():
            self.skipTest("needs the installed game")
        pair = new_item_corpus.read_table("stringinfo", root)
        payload, header = pair.payload, pair.header
        rows = parse_stringinfo(payload, header, name="stringinfo")
        self.assertGreater(len(rows), 30_000)
        self.assertEqual(stringinfo_index(rows)[0xA12E1FCD], "cd_phm_01_sword_0109_r")
        # replacing a shipped row with its own bytes is a no-op on both files
        table = parse_pabgh_table(header, payload=payload)
        row, start, end = table.row_spans(len(payload))[len(table.rows) // 2]
        self.assertEqual(replace_table_row(payload, header, row.key, payload[start:end]), (payload, header))


if __name__ == "__main__":
    unittest.main()
