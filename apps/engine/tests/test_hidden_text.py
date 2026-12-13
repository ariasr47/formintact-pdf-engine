"""Hidden text taken out before reading: ledger `hidden-text-is-removed-before-reading`.

Plan docs/plans/2026-12-04-hidden-text-removal.md section 10. Text reads only, no pictures.
"""
import io
from pathlib import Path

import pikepdf
import pymupdf

from pdft_engine import hidden_text, page_net


def _hand_page_pdf(path: Path, streams: list[bytes]) -> None:
    """One page per stream (Helvetica as /F1); the first page also holds a text field."""
    with pymupdf.open() as doc:
        for number in range(len(streams)):
            page = doc.new_page(width=612, height=792)
            if number == 0:
                widget = pymupdf.Widget()
                widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
                widget.field_name = "field_0"
                widget.field_value = "kept value"
                widget.rect = pymupdf.Rect(72, 40, 300, 60)
                page.add_widget(widget)
        doc.save(path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica
            )
        )
        for page, stream in zip(pdf.pages, streams, strict=True):
            page.obj["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
            page.obj["/Contents"] = pdf.make_stream(stream)
        pdf.save(path)


def _shown(path: Path, index: int):
    with pymupdf.open(path) as doc:
        fields = hidden_text._fields(doc)
        seen, _hidden = hidden_text._trace(doc, index)
        letters = [
            chr(char[0]) for span in doc[index].get_texttrace() if span["type"] != 3
            for char in span["chars"]
        ]
        hidden = [
            chr(char[0]) for span in doc[index].get_texttrace() if span["type"] == 3
            for char in span["chars"]
        ]
        # read independently of `_trace`: rawdict origins of every seen, non-space character
        origins = sorted(
            (char["c"], round(char["origin"][0], 2), round(char["origin"][1], 2))
            for block in doc[index].get_text("rawdict")["blocks"]
            for line in block.get("lines", ())
            for span in line["spans"] if span["char_flags"] & 48
            for char in span["chars"] if not char["c"].isspace()
        )
    return seen, fields, letters, hidden, origins


def test_hidden_letters_go_and_no_visible_letter_moves(tmp_path):
    """Guards a visible word moving or vanishing, and a hidden letter surviving to be blamed."""
    stream = (
        b"BT /F1 10 Tf 72 700 Td (Name) Tj 3 Tr (I) Tj 0 Tr 20 0 Td (A) Tj ET\n"
        b"BT /F1 10 Tf 72 650 Td 3 Tr ( ) Tj 0 Tr (B) Tj ET\n"
        b"BT /F1 10 Tf 14 TL 72 600 Td 3 Tr (X) ' 0 Tr 0 -14 Td (C) Tj ET\n"
        b'BT /F1 10 Tf 14 TL 72 500 Td 3 Tr 6 2 (Y) " 0 Tr 0 -14 Td (D e) Tj ET\n'
    )
    source = tmp_path / "subset.pdf"
    _hand_page_pdf(source, [stream])
    before = _shown(source, 0)
    assert before[3].count("I") == 1 and "X" in before[3] and "Y" in before[3]

    report = hidden_text.remove_hidden_text(source)

    seen, fields, letters, hidden, origins = _shown(source, 0)
    assert report["edited"] == 1 and report["put_back"] == 0
    assert seen == before[0], "every visible glyph keeps its origin"
    assert origins == before[4] and {"A", "B", "C", "D"} <= {c for c, _x, _y in origins}
    assert {"A", "B", "C", "D"} <= set(letters)
    assert not {"I", "X", "Y"} & set(hidden)
    assert hidden == [" "], "a hidden space that a visible letter follows is not removed"
    assert fields == before[1] and fields[0][0][3] == "kept value"
    once = source.read_bytes()
    hidden_text.remove_hidden_text(source)
    assert source.read_bytes() == once, "a second run changes nothing"
    # the stripped copy is byte-deterministic
    again = tmp_path / "again.pdf"
    _hand_page_pdf(again, [stream])
    twice = tmp_path / "twice.pdf"
    twice.write_bytes(again.read_bytes())
    hidden_text.remove_hidden_text(again)
    hidden_text.remove_hidden_text(twice)
    assert again.read_bytes() == twice.read_bytes()


def test_pages_the_strip_must_leave_alone_keep_their_content(tmp_path, monkeypatch):
    """Guards a broken edit shipping: spaces-only, outlined and read-back-failed pages stay."""
    source = tmp_path / "source.pdf"
    with pymupdf.open() as doc:
        spaces = doc.new_page()
        spaces.insert_text((72, 100), "Visible line", fontsize=11)
        spaces.insert_text((72, 200), "   ", fontsize=11, render_mode=3)
        outlined = doc.new_page()
        outlined.insert_text((72, 100), "Visible line", fontsize=11)
        outlined.draw_oval(pymupdf.Rect(72, 690, 200, 700), fill=(0, 0, 0))
        outlined.insert_text((100, 698), "abcdef", fontsize=8, render_mode=3)
        broken = doc.new_page()
        broken.insert_text((72, 100), "Visible line", fontsize=11)
        broken.insert_text((72, 300), "Z", fontsize=11, render_mode=3)
        doc.save(source)
    assert hidden_text.outlined_pages(source) == {1}

    # A page that is not outlined before the strip but would be after it (the letters the
    # strip cannot take are left, and they sit on round shapes) goes back: placement asks the
    # same question of the stripped file and must get the same answer.
    shapes = b"".join(
        b"0 g %d 595 m %d 605 %d 605 %d 595 c f\n"
        % (100 + 6 * i, 100 + 6 * i, 105 + 6 * i, 105 + 6 * i)
        for i in range(6)
    )
    flip = tmp_path / "flip.pdf"
    _hand_page_pdf(flip, [
        b"BT /F1 10 Tf 72 700 Td (Visible) Tj ET\n" + shapes
        + b"BT /F1 8 Tf 100 597 Td 3 Tr (abcdef) Tj 0 Tr (V) Tj ET\n"
        + b"BT /F1 10 Tf 72 400 Td 3 Tr (ABCDEFGHIJKLMNOPQRST) Tj ET\n"
    ])
    flip_bytes = flip.read_bytes()
    kept, flip_report = hidden_text.strip_bytes(flip_bytes)
    assert flip_report["flipped"] == 1 and flip_report["put_back"] == 1 and kept == flip_bytes
    after = tmp_path / "after.pdf"
    after.write_bytes(kept)
    assert hidden_text.outlined_pages(after) == hidden_text.outlined_pages(flip) == set()

    real = hidden_text._trace
    monkeypatch.setattr(
        hidden_text, "_trace", lambda doc, index: (object(), 0) if index == 2 else real(doc, index)
    )
    stripped, report = hidden_text.strip_bytes(source.read_bytes())

    assert report["candidates"] == 1 and report["outlined"] == 1 and report["put_back"] == 1
    assert stripped == source.read_bytes()
    with pikepdf.open(source) as original, pikepdf.open(io.BytesIO(stripped)) as out:
        for index in range(3):
            assert page_net._content_bytes(out.pages[index].obj) == page_net._content_bytes(
                original.pages[index].obj
            )
