"""A run's memory of source observations must never answer for a different page.

The memory is keyed on the page and the payload. A key that forgot something the
probe reads (the font program, a width, the rotation) would hand one page the
glyphs of another and nothing downstream would notice, so each case here changes
one thing the payload cannot show and asks for a different answer.
"""
import pikepdf
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from pdf_translate import source_retention


def _font(path, order):
    """A face whose glyph ids follow ``order``: the same letter is another glyph in another face."""
    names = {char: f'g{ord(char):04x}' for char in order}
    glyph_order = ['.notdef', *names.values()]
    glyphs = {}
    for name in glyph_order:
        pen = TTGlyphPen(None)
        if name != '.notdef':
            pen.moveTo((80, 0))
            pen.lineTo((80, 700))
            pen.lineTo((650, 700))
            pen.lineTo((650, 0))
            pen.closePath()
        glyphs[name] = pen.glyph()
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(glyph_order)
    builder.setupCharacterMap({ord(char): name for char, name in names.items()})
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics({name: (760, 0) for name in glyph_order})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({'familyName': 'Probe', 'styleName': 'Regular',
                            'uniqueFontIdentifier': 'Probe Regular', 'fullName': 'Probe Regular',
                            'psName': 'Probe-Regular'})
    builder.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    builder.setupPost()
    builder.setupMaxp()
    builder.save(path)
    # Equal lengths: only the program's bytes tell two faces apart, not the stream dictionary.
    return path.read_bytes().ljust(1024, bytes(1))


def _page(program, *, rotate=0, widths=(760, 760), spacer=0):
    """The same one-line content stream over whatever font program, widths and rotation are given."""
    pdf = pikepdf.new()
    for _ in range(spacer):  # another file, other object numbers, same content
        pdf.make_indirect(pikepdf.Dictionary())
    stream = pdf.make_stream(program)
    stream.Length1 = len(program)
    descriptor = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.FontDescriptor, FontName=pikepdf.Name('/AAAAAA+Probe'), Flags=32,
        FontBBox=[0, -200, 1000, 800], ItalicAngle=0, Ascent=800, Descent=-200, CapHeight=700,
        StemV=80, FontFile2=stream))
    font = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Font, Subtype=pikepdf.Name.TrueType, BaseFont=pikepdf.Name('/AAAAAA+Probe'),
        FirstChar=65, LastChar=66, Widths=list(widths), Encoding=pikepdf.Name.WinAnsiEncoding,
        FontDescriptor=descriptor))
    page = pdf.add_blank_page(page_size=(200, 120))
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    page.Contents = pdf.make_stream(b'BT /F1 14 Tf 20 60 Td (AB) Tj ET')
    if rotate:
        page.Rotate = rotate
    return pdf, page


@source_retention._per_call
def _observe(pages):
    """What one run's memory answers for each page, asking about the same text group."""
    return [source_retention._observe_group(page, source_retention._groups(page)[0]) for page in pages]


def _uncached(page):
    return source_retention._observe_payload(page, source_retention._payload(source_retention._groups(page)[0]))


@pytest.mark.parametrize('other', ['glyph-ids', 'widths', 'rotation'])
def test_a_run_never_answers_for_a_page_that_differs_in_what_the_payload_cannot_show(tmp_path, other):
    regular = _font(tmp_path / 'a.ttf', 'AB')
    pdf_a, page_a = _page(regular)
    swapped = _font(tmp_path / 'b.ttf', 'BA')
    pdf_b, page_b = {
        'glyph-ids': lambda: _page(swapped),
        'widths': lambda: _page(regular, widths=(500, 900)),
        'rotation': lambda: _page(regular, rotate=90),
    }[other]()
    pdf_again, page_again = _page(regular, spacer=3)
    with source_retention.observation_scope() as scope:
        first, second, third = _observe([page_a, page_b, page_again])
    assert _uncached(page_a) != _uncached(page_b), 'the case must change what the probe reads'
    assert first == _uncached(page_a)
    assert second == _uncached(page_b)
    # The same content in another file (other object numbers) is the same answer, remembered.
    assert third == first
    assert (scope.misses, scope.hits) == (2, 1)
    assert pdf_a and pdf_b and pdf_again  # the pages belong to these files


def test_nothing_is_remembered_once_the_run_ends_or_outside_one(tmp_path):
    pdf, page = _page(_font(tmp_path / 'a.ttf', 'AB'))
    with source_retention.observation_scope() as scope:
        _observe([page, page])
    assert (scope.misses, scope.hits) == (1, 1)
    assert scope.entries == {}
    assert source_retention._OBSERVATIONS.get() is None
    assert source_retention._observe_group(page, source_retention._groups(page)[0]) == _uncached(page)
    assert pdf
