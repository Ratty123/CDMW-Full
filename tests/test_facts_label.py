"""The coloured lines under a file's name in Browse Archives."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cdmw.ui.archive_browser.file_facts import file_facts, status_facts, status_help
from cdmw.ui.facts_label import BAD, GOOD, PARTLY, PLAIN, QUIET, FactsLabel


def test_a_status_is_coloured_by_what_it_says_and_problems_are_not_missed() -> None:
    facts = status_facts("Used by Other Files  |  Preview OK | Textures Partial | Decoder error")
    assert facts == [("Preview OK", GOOD), ("Textures Partial", PARTLY), ("Decoder error", BAD),
                     ("Used by Other Files", PLAIN)]
    assert status_help(facts).splitlines()[0] == "Preview OK: CDMW can show this file."


def test_type_and_size_stand_out_and_nothing_is_said_twice() -> None:
    facts = file_facts(".pac | 126.7 KB | Stored 126.7 KB | cached preview package | Family: Character")
    assert facts[:2] == [(".pac", PLAIN), ("126.7 KB", PLAIN)]
    assert [text for text, _tone in facts[2:]] == ["Family: Character"] and facts[2][1] == QUIET
    assert file_facts("Loading preview...") == []


def test_facts_go_to_a_new_row_whole_and_the_text_stays_plain() -> None:
    QApplication.instance() or QApplication([])
    label = FactsLabel()
    label.set_facts([("Preview OK", GOOD), ("Textures Partial", PARTLY), ("Used by Other Files", PLAIN)])
    assert label.text() == "Preview OK  |  Textures Partial  |  Used by Other Files"
    one_row = label.heightForWidth(2000)
    metrics = label.fontMetrics()
    narrow = metrics.horizontalAdvance("Used by Other Files") + 30
    assert label.heightForWidth(narrow) > one_row
    assert all(place.right() < narrow for place, _text, _tone in label._places(narrow))
    label.set_message("Loading model preview...")
    assert label.facts() == []
    label.deleteLater()
