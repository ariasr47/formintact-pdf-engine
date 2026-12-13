"""The text removal also cleans soft-mask groups (89.0.21).

A soft mask (/ExtGState /SMask /G) can hold a second visible copy of the
lettering. Left in, the leftover check refuses the file after payment.
"""
from __future__ import annotations

import pikepdf

from pdf_translate.strip_text import strip_text

FONT = b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'


UNREADABLE = b'\x00\xff\x80 <<< >>> ]]'  # content the parser raises on


def _build(path, mask_body, unreadable_form_inside=False):
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(300, 200))
        font = pdf.make_indirect(pikepdf.Object.parse(FONT))
        group = pdf.make_stream(mask_body)
        group.Type, group.Subtype = pikepdf.Name.XObject, pikepdf.Name.Form
        group.BBox = [0, 0, 300, 200]
        group.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        if unreadable_form_inside:  # a form drawn inside the mask
            inner = pdf.make_stream(UNREADABLE)
            inner.Type, inner.Subtype = pikepdf.Name.XObject, pikepdf.Name.Form
            inner.BBox = [0, 0, 300, 200]
            group.Resources.XObject = pikepdf.Dictionary(Fm0=inner)
        state = pikepdf.Dictionary(
            Type=pikepdf.Name.ExtGState,
            SMask=pikepdf.Dictionary(S=pikepdf.Name.Luminosity, G=group))
        # No /XObject on the page: the /ExtGState alone must be walked.
        page.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=font),
            ExtGState=pikepdf.Dictionary(GS0=state))
        page.Contents = pdf.make_stream(
            b'/GS0 gs BT /F1 12 Tf 20 100 Td (Ordinary text) Tj ET\n')
        pdf.save(path)


def _group_bytes(path):
    with pikepdf.open(path) as pdf:
        res = pdf.pages[0].Resources
        return bytes(res.ExtGState.GS0.SMask.G.read_bytes())


def test_letters_inside_a_soft_mask_are_removed_and_reported(tmp_path):
    src, dst = tmp_path / 'src.pdf', tmp_path / 'out.pdf'
    _build(src, b'BT /F1 12 Tf 20 150 Td (Hidden copy) Tj ET\n')
    report = strip_text(str(src), str(dst))
    assert report['leftover_text'] == []
    assert b'Tj' not in _group_bytes(dst)
    rows = [r for r in report['form_xobjects_stripped']
            if r['xobject'].endswith('/SMask/G')]
    assert len(rows) == 1 and rows[0]['blocks'] == 1


def test_a_soft_mask_that_cannot_be_read_does_not_fail_the_strip(tmp_path):
    src, dst = tmp_path / 'src.pdf', tmp_path / 'out.pdf'
    _build(src, UNREADABLE)
    report = strip_text(str(src), str(dst))
    assert dst.exists()
    assert not [r for r in report['form_xobjects_stripped']
                if r['xobject'].endswith('/SMask/G')]


def test_an_unreadable_form_inside_a_soft_mask_does_not_fail_the_strip(tmp_path):
    src, dst = tmp_path / 'src.pdf', tmp_path / 'out.pdf'
    _build(src, b'0.5 g 10 10 100 50 re f\n', unreadable_form_inside=True)
    report = strip_text(str(src), str(dst))
    assert dst.exists()
    assert not [r for r in report['form_xobjects_stripped']
                if r['xobject'].endswith('/SMask/G')]


def test_a_soft_mask_without_letters_is_left_untouched(tmp_path):
    src, dst = tmp_path / 'src.pdf', tmp_path / 'out.pdf'
    body = b'0.5 g 10 10 100 50 re f\n'
    _build(src, body)
    report = strip_text(str(src), str(dst))
    assert not [r for r in report['form_xobjects_stripped']
                if r['xobject'].endswith('/SMask/G')]
    assert _group_bytes(dst) == _group_bytes(src)
