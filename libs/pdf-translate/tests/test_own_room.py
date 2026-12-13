"""A line owns the room it already takes (89.0.21).

The right room of a line used to end 32 points before the page edge for every
line, so a word the form itself prints past that point was refused room it
already occupies. Geometry only: no AI, no network.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pymupdf

# The package re-exports a function named retypeset; take the module itself.
retypeset = importlib.import_module('pdf_translate.retypeset')

PAGE = pymupdf.Rect(0, 0, 612, 792)


def _seg(x0, x1):
    return {'origin': [x0, 100.0], 'bbox': [x0, 90.0, x1, 104.0]}


def _limit(seg):
    return retypeset._right_limit(PAGE, seg, [seg], [])


def test_a_word_printed_past_the_margin_keeps_room_to_its_own_right_edge():
    seg = _seg(570.0, 590.0)
    assert PAGE.width - 33.5 < seg['bbox'][2]
    assert _limit(seg) == 590.0


def test_a_mid_page_line_keeps_the_old_limit():
    assert _limit(_seg(100.0, 200.0)) == PAGE.width - 33.5


def test_room_never_reaches_past_the_page():
    assert _limit(_seg(600.0, 640.0)) == PAGE.width


def test_a_neighbour_on_the_row_still_caps_the_room():
    seg = _seg(570.0, 590.0)
    ahead = _seg(591.0, 600.0)
    assert retypeset._right_limit(PAGE, seg, [seg, ahead], []) == 589.5


def test_ink_edge_not_box_edge_decides_the_room():
    box = _seg(570.0, 600.0)
    assert _limit({**box, 'ink_x1': 588.0}) == 588.0
    assert _limit({**box, 'ink_x1': 570.0}) == PAGE.width - 33.5


def test_extract_records_the_ink_edge_of_a_line_whose_blanks_pass_the_margin(tmp_path):
    from pdf_translate import run_extract

    original = tmp_path / 'original.pdf'
    with pymupdf.open() as document:
        page = document.new_page(width=612, height=300)
        page.insert_text((570, 100), 'No' + ' ' * 8, fontname='helv', fontsize=10)
        page.insert_text((100, 150), 'Name' + ' ' * 8, fontname='helv', fontsize=10)
        document.save(original)
    data = json.loads(Path(run_extract(str(original), str(tmp_path)).segments_path).read_text(encoding='utf-8'))
    rows = {s['core']: s for s in (data['segments'] if isinstance(data, dict) else data)}
    edge, middle = rows['No'], rows['Name']
    assert edge['text'] != edge['text'].rstrip()
    ink = 570 + pymupdf.get_text_length('No', fontname='helv', fontsize=10)
    assert abs(edge['ink_x1'] - ink) < 0.5 and edge['ink_x1'] < edge['bbox'][2] - 5
    assert 'ink_x1' not in middle


def test_a_field_that_starts_under_the_trailing_blanks_is_the_right_wall():
    """89.0.22: "Specify Country:" ends its ink 1.3 pt before the field, but its box takes in the
    blanks printed after it and reaches 2.6 pt into it; the field was no wall and a longer
    translation was drawn into it."""
    field = pymupdf.Rect(100.0, 88.0, 160.0, 106.0)
    seg = {'origin': [10.0, 100.0], 'bbox': [10.0, 90.0, 102.6, 104.0]}
    assert retypeset._right_limit(PAGE, seg, [seg], [field]) > field.x0 - 1.5
    apart = {**seg, 'ink_x1': 96.0}
    assert retypeset._right_limit(PAGE, apart, [apart], [field]) == field.x0 - 1.5
    # The wall never cuts into the line's own ink: with 1.3 pt between the last letter and
    # the field the room ends at the ink, so the line still holds its own source words. Cut
    # 1.5 pt before the field, a one-letter line could not, and its form was kept whole.
    close = {**seg, 'ink_x1': 98.7}
    assert retypeset._right_limit(PAGE, close, [close], [field]) == 98.7
