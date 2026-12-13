"""Labels beside form controls keep off them (fitting ladder release 2).

Both defects shipped silently as complete documents in the Spanish corpus of 2026-10-20: a
printed checkbox in a dingbat font was translated with its label and drawn as an apostrophe
over which the label started (AO 240), and a "label ____" line grew its longer translation
onto the field over its blank (HUD-92900-A). Neither raises anything; only where the ink
lands shows it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from pdf_translate import PlacementError, run_extract, run_retypeset, run_strip
from pdf_translate.extract_segments import FIELD_MARK

FONTS = Path(__file__).resolve().parents[3] / 'apps' / 'engine' / 'pdft_engine' / 'assets' / 'fonts'
FULL = {role: FONTS / f'FormIntactSans-{name}.ttf' for role, name in (
    ('regular', 'Regular'), ('bold', 'Bold'), ('italic', 'Italic'), ('bold_italic', 'BoldItalic'))}


def _source(path: Path) -> pymupdf.Rect:
    """A dingbat box before "Yes", and "Name: ______" with a text field over its blank.
    Returns the field's rectangle."""
    with pymupdf.open() as document:
        page = document.new_page(width=400, height=200)
        page.insert_text((40, 60), 'o', fontname='zadb', fontsize=11)
        page.insert_text((52, 60), 'Yes', fontname='helv', fontsize=11)
        page.insert_text((40, 120), 'Name: ' + '_' * 30, fontname='helv', fontsize=11)
        start = 40 + pymupdf.get_text_length('Name: ', fontname='helv', fontsize=11)
        field = pymupdf.Widget()
        field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        field.field_name = 'name'
        field.rect = pymupdf.Rect(start, 108, 300, 122)
        page.add_widget(field)
        document.save(path)
    return pymupdf.Rect(start, 108, 300, 122)


def _two_label_source(path: Path) -> None:
    """One printed run with two labels, a field over each blank; and a sentence with a
    field inside it."""
    with pymupdf.open() as document:
        page = document.new_page(width=500, height=200)
        page.insert_text((40, 60), 'Name: ' + '.' * 30 + ' Mobile #: ' + '.' * 20, fontname='helv',
                         fontsize=9)
        page.insert_text((40, 120), 'The parties are ' + '_' * 12 + ', referred to as the Tenant',
                         fontname='helv', fontsize=9)
        for line, label, end in ((60, 'Name: ', '.' * 30), (120, 'The parties are ', '_' * 12)):
            start = 40 + pymupdf.get_text_length(label, fontname='helv', fontsize=9)
            field = pymupdf.Widget()
            field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            field.field_name = f'f{line}'
            field.rect = pymupdf.Rect(start + 2, line - 9,
                                      start + pymupdf.get_text_length(end, fontname='helv', fontsize=9),
                                      line + 2)
            page.add_widget(field)
        start = 40 + pymupdf.get_text_length('Name: ' + '.' * 30 + ' Mobile #: ', fontname='helv', fontsize=9)
        field = pymupdf.Widget()
        field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        field.field_name = 'mobile'
        field.rect = pymupdf.Rect(start + 2, 51, start + 80, 62)
        page.add_widget(field)
        document.save(path)


def test_a_run_holding_two_labels_is_cut_at_the_field_but_a_sentence_is_not(tmp_path):
    original = tmp_path / 'original.pdf'
    _two_label_source(original)
    cores = [s['core'] for s in _segments(tmp_path, original)]
    assert 'Name:' in cores and 'Mobile #:' in cores
    assert any(core.startswith('The parties are') and 'Tenant' in core for core in cores)


def test_a_field_inside_a_sentence_is_drawn_around(tmp_path):
    """IES certificate (2026-10-24): "by completing [field] online sessions" was one run; drawn
    whole, the Spanish ran under the number field, and the safety net kept it English."""
    original = tmp_path / 'original.pdf'
    sentence = 'Learned it by completing          online sessions.'
    with pymupdf.open() as document:
        page = document.new_page(width=500, height=200)
        page.insert_text((40, 60), sentence, fontname='helv', fontsize=10)
        start = 40 + pymupdf.get_text_length('Learned it by completing  ', fontname='helv', fontsize=10)
        field = pymupdf.Widget()
        field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        field.field_name = 'count'
        field.rect = pymupdf.Rect(start + 2, 49, start + 18, 63)
        page.add_widget(field)
        document.save(original)
    row = next(s for s in _segments(tmp_path, original) if s['core'].startswith('Learned'))
    assert row['field_core'] == 'Learned it by completing ￼ online sessions.'
    stripped, output = tmp_path / 'stripped.pdf', tmp_path / 'output.pdf'
    run_strip(str(original), str(stripped))
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps({
        'lang': 'es', 'fonts': {role: str(path) for role, path in FULL.items()},
        'translations': {row['core']: 'Lo aprendió completando ￼ sesiones en línea.'},
    }), encoding='utf-8')
    run_retypeset(str(stripped), str(tmp_path / 'segments.json'), str(mapping), str(output),
                  original=str(original))
    gap = pymupdf.Rect(row['field_gap'][0], 49, row['field_gap'][1], 63)
    with pymupdf.open(output) as document:
        before = document[0].search_for('completando')
        after = document[0].search_for('sesiones')
        drawn = document[0].get_text('text')
    assert '￼' not in drawn
    assert before and before[0].x1 <= gap.x0
    assert after and after[0].x0 >= gap.x1


def test_a_blank_inside_a_sentence_keeps_its_printed_line(tmp_path):
    """89.0.21: the words around a field are drawn and the underscores under it were dropped,
    so the line the reader writes on vanished. A blank printed as spaces has no line to keep."""
    original = tmp_path / 'original.pdf'
    lines = ((60, 'Pay the sum of ', '_' * 14, ' dollars today.'),
             (120, 'Learned it by completing ', ' ' * 10, ' online sessions.'))
    with pymupdf.open() as document:
        page = document.new_page(width=500, height=200)
        for y, head, blank, rest in lines:
            page.insert_text((40, y), head + blank + rest, fontname='helv', fontsize=10)
            x0 = 40 + pymupdf.get_text_length(head, fontname='helv', fontsize=10)
            field = pymupdf.Widget()
            field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            field.field_name = f'f{y}'
            field.rect = pymupdf.Rect(x0 + 2, y - 11, x0 + pymupdf.get_text_length(
                blank, fontname='helv', fontsize=10) - 2, y + 3)
            page.add_widget(field)
        # An ordinary line after them: the refill must leave the lines that follow alone.
        page.insert_text((40, 170), 'Thank you.', fontname='helv', fontsize=10)
        document.save(original)
    rows = {s['core'][:5]: s for s in _segments(tmp_path, original)}
    paid, learned = rows['Pay t'], rows['Learn']
    assert 'field_gap' in paid and 'field_gap' in learned
    assert 'field_leader' not in learned
    lx0, lx1 = paid['field_leader']
    assert paid['field_gap'][0] - 3 <= lx0 and lx1 <= paid['field_gap'][1] + 3
    stripped, output = tmp_path / 'stripped.pdf', tmp_path / 'output.pdf'
    run_strip(str(original), str(stripped))
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps({
        'lang': 'es', 'fonts': {role: str(path) for role, path in FULL.items()},
        'translations': {paid['core']: 'Pague la suma de ￼ dólares hoy.',
                         learned['core']: 'Lo aprendió completando ￼ sesiones en línea.',
                         'Thank you.': 'Gracias.'},
    }), encoding='utf-8')
    run_retypeset(str(stripped), str(tmp_path / 'segments.json'), str(mapping), str(output),
                  original=str(original))
    with pymupdf.open(output) as document:
        page = document[0]
        head, rest = page.search_for('suma de')[0], page.search_for('dólares')[0]
        bars = [w for w in page.get_text('words') if set(w[4]) == {'_'}]
        assert page.search_for('Gracias.')
    assert len(bars) == 1 and bars[0][1] < 70
    assert bars[0][0] >= max(head.x1, lx0) - 0.5
    assert bars[0][2] <= min(rest.x0, lx1) + 0.5


def test_a_line_with_two_blanks_is_drawn_around_both(tmp_path):
    """89.0.22: only the first blank of a line was a fixed point, so the words after it ran on
    through the second field and the safety net kept the line in English."""
    original = tmp_path / 'original.pdf'
    fields = []
    with pymupdf.open() as document:
        page = document.new_page(width=500, height=200)
        pieces = ('Records from ', '_' * 8, ' (date) to ', '_' * 8, ' (date).')
        page.insert_text((40, 60), ''.join(pieces), fontname='helv', fontsize=10)
        x = 40.0
        for piece in pieces:
            width = pymupdf.get_text_length(piece, fontname='helv', fontsize=10)
            if piece.startswith('_'):
                field = pymupdf.Widget()
                field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
                field.field_name = f'f{len(fields)}'
                field.rect = pymupdf.Rect(x + 1, 49, x + width - 1, 63)
                page.add_widget(field)
                fields.append(pymupdf.Rect(field.rect))
            x += width
        document.save(original)
    row = next(s for s in _segments(tmp_path, original) if s['core'].startswith('Records'))
    assert row['field_core'].count('￼') == 2 and len(row['field_gaps']) == 2
    stripped, output = tmp_path / 'stripped.pdf', tmp_path / 'output.pdf'
    run_strip(str(original), str(stripped))
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps({
        'lang': 'es', 'fonts': {role: str(path) for role, path in FULL.items()},
        'translations': {row['core']: 'Registros desde ￼ (fecha) a ￼ (fecha).'},
    }), encoding='utf-8')
    run_retypeset(str(stripped), str(tmp_path / 'segments.json'), str(mapping), str(output),
                  original=str(original))
    with pymupdf.open(output) as document:
        page = document[0]
        chars = [c for block in page.get_text('rawdict')['blocks'] for line in block.get('lines', [])
                 for span in line['spans'] for c in span['chars']]
        assert page.search_for('Registros') and page.search_for('(fecha)')
        bars = [w for w in page.get_text('words') if set(w[4]) == {'_'}]
    for c in chars:
        if c['c'].isalnum():
            cx, cy = (c['bbox'][0] + c['bbox'][2]) / 2, (c['bbox'][1] + c['bbox'][3]) / 2
            assert not any(f.x0 <= cx <= f.x1 and f.y0 <= cy <= f.y1 for f in fields), c['c']
    assert len(bars) == 2
    assert fields[0].x0 - 3 <= bars[0][0] and bars[0][2] <= fields[0].x1 + 3
    assert fields[1].x0 - 3 <= bars[1][0] and bars[1][2] <= fields[1].x1 + 3


def test_a_printed_box_under_a_field_stays_put_and_words_go_around_it(tmp_path):
    """89.0.22 (mdhs-gf-900): "Cell phone ❑Yes ❑No" with a button on each box was one phrase; a longer
    first word pushed "Yes" under the first button. The boxes are printed marks: they stay where
    they were printed and the words go around them."""
    original = tmp_path / 'original.pdf'
    font = pymupdf.Font(fontfile=str(FULL['regular']))
    box, fields = '❑', []
    with pymupdf.open() as document:
        page = document.new_page(width=500, height=200)
        page.insert_text((40, 60), f'Cell phone {box}Yes {box}No', fontfile=str(FULL['regular']),
                         fontname='fisans', fontsize=10)
        for head in ('Cell phone ', f'Cell phone {box}Yes '):
            x = 40 + font.text_length(head, fontsize=10)
            field = pymupdf.Widget()
            field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            field.field_name = f'box{len(fields)}'
            # The first button is a small tick box, 4.5 pt tall on the 10 pt line (as on the form):
            # it is on the line all the same. Measured against the line's height alone it was
            # skipped, and its printed box stayed in the words.
            top, bottom = (49, 63) if fields else (55.5, 60)
            field.rect = pymupdf.Rect(x - 0.5, top, x + font.text_length(box, fontsize=10) + 0.5, bottom)
            page.add_widget(field)
            fields.append(pymupdf.Rect(field.rect))
        document.save(original)
    row = next(s for s in _segments(tmp_path, original) if s['core'].startswith('Cell'))
    assert row['field_core'] == 'Cell phone ￼ Yes ￼ No' and len(row['field_gaps']) == 2
    assert len(row['field_glyphs']) == 2 and all(g and g[0] == box for g in row['field_glyphs'])
    assert 'field_gap' not in row
    stripped, output = tmp_path / 'stripped.pdf', tmp_path / 'output.pdf'
    run_strip(str(original), str(stripped))
    mapping = tmp_path / 'mapping.json'
    # The second answer is the line's own source words, the way a line is handed back: it is
    # drawn around its boxes too, at full size, each word where it was printed. Drawn whole it
    # moved under the fields, and one such row kept a page as printed (FL HSMV 82040).
    for answer, words in (('Teléfono ￼ Si ￼ No', ('Teléfono', 'Si')),
                          (row['core'], ('Cell phone', 'Yes'))):
        mapping.write_text(json.dumps({
            'lang': 'es', 'fonts': {role: str(path) for role, path in FULL.items()},
            'translations': {row['core']: answer},
        }), encoding='utf-8')
        # With the original at hand a line answered with its own words keeps its source
        # print; without it (or when that print cannot be kept) the line is drawn.
        run_retypeset(str(stripped), str(tmp_path / 'segments.json'), str(mapping), str(output),
                      **({} if answer == row['core'] else {'original': str(original)}))
        with pymupdf.open(output) as document:
            page = document[0]
            lines = [line for block in page.get_text('rawdict')['blocks']
                     for line in block.get('lines', [])]
            assert all(page.search_for(word) for word in words)
        spans = [span for line in lines for span in line['spans']]
        # drawn piece by piece: a box is its own run, never set inside a run of words
        for line in lines:
            run = ''.join(c['c'] for span in line['spans'] for c in span['chars']).strip()
            assert box not in run or run == box, run
        chars = [c for span in spans for c in span['chars']]
        boxes = [c for c in chars if c['c'] == box]
        assert len(boxes) == 2
        for drawn, (_, x) in zip(boxes, row['field_glyphs']):
            assert abs(drawn['origin'][0] - x) <= 0.5
        for c in chars:
            if c['c'].isalnum():
                cx, cy = (c['bbox'][0] + c['bbox'][2]) / 2, (c['bbox'][1] + c['bbox'][3]) / 2
                assert not any(f.x0 <= cx <= f.x1 and f.y0 <= cy <= f.y1 for f in fields), c['c']
        if answer == row['core']:
            assert all(abs(span['size'] - 10) < 0.01 for span in spans)
    # An answer that cannot keep every box is refused, never drawn without it: a mark lost,
    # a mark doubled (a field mark is never printed), or a box dropped from a whole-line
    # answer. Refused even when the same words were accepted smaller for another printing
    # (`allow_scale` is keyed by the words), or the line would vanish with nothing said.
    for answer in ('Teléfono ￼ Si No', 'Teléfono ￼ Si ￼ ￼ No', f'Teléfono {box}Si No'):
        mapping.write_text(json.dumps({
            'lang': 'es', 'fonts': {role: str(path) for role, path in FULL.items()},
            'translations': {row['core']: answer}, 'allow_scale': [row['core']],
        }), encoding='utf-8')
        with pytest.raises(PlacementError):
            run_retypeset(str(stripped), str(tmp_path / 'segments.json'), str(mapping), str(output),
                          original=str(original))


def _segments(work: Path, original: Path) -> list[dict]:
    data = json.loads(Path(run_extract(str(original), str(work)).segments_path).read_text(encoding='utf-8'))
    return data['segments'] if isinstance(data, dict) else data


def test_a_dingbat_box_is_its_own_drawing_and_its_label_starts_after_it(tmp_path):
    original = tmp_path / 'original.pdf'
    _source(original)
    segments = _segments(tmp_path, original)
    box = [s for s in segments if s.get('drawing')]
    assert len(box) == 1 and box[0]['passthrough']
    label = next(s for s in segments if s['core'] == 'Yes')
    assert label['origin'][0] >= box[0]['bbox'][2] - 0.5


def test_a_label_before_a_field_stops_where_the_field_starts(tmp_path):
    original = tmp_path / 'original.pdf'
    field = _source(original)
    segments = _segments(tmp_path, original)
    name = next(s for s in segments if s['core'] == 'Name:')
    assert name['dots'].startswith('_') and name['core_x1'] < field.x0
    stripped, output = tmp_path / 'stripped.pdf', tmp_path / 'output.pdf'
    run_strip(str(original), str(stripped))
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps({
        'lang': 'es', 'fonts': {role: str(path) for role, path in FULL.items()},
        'translations': {'Yes': 'Sí', 'Name:': 'Nombre:'},
    }), encoding='utf-8')
    run_retypeset(str(stripped), str(tmp_path / 'segments.json'), str(mapping), str(output),
                  original=str(original))
    with pymupdf.open(output) as document:
        label = document[0].search_for('Nombre:')
        yes = document[0].search_for('Sí')
    assert label and label[0].x1 <= field.x0
    assert yes and yes[0].x0 >= 50


def _button(page, name: str, rect: pymupdf.Rect) -> pymupdf.Rect:
    field = pymupdf.Widget()
    field.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    field.field_name = name
    field.rect = rect
    page.add_widget(field)
    return pymupdf.Rect(rect)


def _drawn_chars(output: Path) -> list[dict]:
    with pymupdf.open(output) as document:
        return [c for block in document[0].get_text('rawdict')['blocks'] for line in block.get('lines', [])
                for span in line['spans'] for c in span['chars']]


def _retypeset(tmp_path: Path, original: Path, translations: dict) -> Path:
    stripped, output = tmp_path / 'stripped.pdf', tmp_path / 'output.pdf'
    run_strip(str(original), str(stripped))
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps({
        'lang': 'es', 'fonts': {role: str(path) for role, path in FULL.items()},
        'translations': translations,
    }), encoding='utf-8')
    run_retypeset(str(stripped), str(tmp_path / 'segments.json'), str(mapping), str(output),
                  original=str(original))
    return output


def test_a_label_under_its_own_button_starts_at_its_first_letter(tmp_path):
    """89.0.23 (NY DMV MV-82): " No ID #" printed two spaces at one spot, in two sizes, and the
    first one found belonged to the other run, so the line kept starting under its own button and
    the safety net handed the translation back."""
    original = tmp_path / 'original.pdf'
    x0, size = 60.0, 10
    first_letter = x0 + pymupdf.get_text_length(' ', fontname='helv', fontsize=size)
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=120)
        # A second space at the same spot, in another size, printed before the label's own run
        # (the form's reading order puts it on a line of its own ahead of the label's line).
        page.insert_text((x0, 60), ' ', fontname='helv', fontsize=7)
        page.insert_text((200, 60), 'Other', fontname='helv', fontsize=size)
        page.insert_text((x0, 60), ' Male', fontname='helv', fontsize=size)
        button = _button(page, 'male', pymupdf.Rect(x0 - 3, 52, first_letter - 1, 61))
        document.save(original)
    row = next(s for s in _segments(tmp_path, original) if s['core'].endswith('Male'))
    assert abs(row['origin'][0] - first_letter) <= 0.6
    assert not row['text'].startswith(' ')
    output = _retypeset(tmp_path, original, {row['core']: 'Masculino', 'Other': 'Otro'})
    letters = [c for c in _drawn_chars(output) if c['c'].strip() and c['bbox'][0] < 150]
    assert letters and min(c['bbox'][0] for c in letters) >= first_letter - 0.6
    assert not any(c['c'].isalpha() and c['bbox'][0] < button.x1 - 1 for c in letters)


def test_a_blank_that_opens_the_line_is_a_fixed_point(tmp_path):
    """89.0.23 (Florida court form): "____ distributing the assets" and "2. ____ There are assets"
    have a tick box over the underscores. A blank needed words on both sides to be a fixed point,
    so the underscores went to the translator as text and the words were drawn under the box."""
    original = tmp_path / 'original.pdf'
    size, lines, boxes, extents, firsts = 10, [], [], [], []
    with pymupdf.open() as document:
        page = document.new_page(width=500, height=200)
        for y, head, rest in ((60, '', 'distributing the assets as requested;'),
                              (120, '2. ', ' There are assets to share.')):
            text = head + '_' * 6 + rest
            page.insert_text((40, y), text, fontname='helv', fontsize=size)
            run0 = 40 + pymupdf.get_text_length(head, fontname='helv', fontsize=size)
            run1 = run0 + pymupdf.get_text_length('_' * 6, fontname='helv', fontsize=size)
            extents.append((run0, run1))
            firsts.append(run1 + (pymupdf.get_text_length(' ', fontname='helv', fontsize=size)
                                  if rest.startswith(' ') else 0))
            boxes.append(_button(page, f'box{y}', pymupdf.Rect(run0 + 6, y - 9, run1 - 8, y)))
            lines.append(text[len(head):])  # a list marker is not part of the line's core
        document.save(original)
    segments = _segments(tmp_path, original)
    rows = [next(s for s in segments if s['core'] == line) for line in lines]
    answers = (FIELD_MARK + ' distribuyendo los bienes según lo solicitado;',
               FIELD_MARK + ' Hay bienes que repartir entre las partes.')
    for row in rows:
        assert row['field_core'].count(FIELD_MARK) == 1 and '_' not in row['field_core']
        assert row['field_core'].startswith(FIELD_MARK)
    output = _retypeset(tmp_path, original, {row['core']: answer for row, answer in zip(rows, answers)})
    chars = _drawn_chars(output)
    for y, box, (run0, run1), printed in zip((60, 120), boxes, extents, firsts):
        base = [c for c in chars if abs(c['origin'][1] - y) < 2]
        letters = [c for c in base if c['c'].isalpha()]
        assert letters
        # the first translated word starts where the source's first word was printed
        words = [c for c in letters if c['bbox'][0] > box.x0 - 1]
        assert abs(min(c['bbox'][0] for c in words) - printed) <= 0.6
        assert not any(box.x0 <= (c['bbox'][0] + c['bbox'][2]) / 2 <= box.x1 for c in letters)
        bars = [c for c in base if c['c'] == '_']
        assert bars
        assert min(c['bbox'][0] for c in bars) >= run0 - 2 and max(c['bbox'][2] for c in bars) <= run1 + 2
        assert max(c['bbox'][2] for c in bars) <= min(c['bbox'][0] for c in words) + 0.5
