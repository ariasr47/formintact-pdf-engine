"""A page whose every font names none of its letters is sorted unreadable (Rodrigo, 2026-12-05,
ruling `unreadable-page-sorted-like-a-scan`): never priced, never taken apart by the library,
delivered as the source print with the `page_copied_unchanged` line and no refund flag.

The fixture is the DS-64 shape from test_glyph_recovery: a Type0 Identity-H font with no
cmap, whose glyph order Arial's widths cannot vouch (two swapped glyphs), so no letter is named.
"""
from __future__ import annotations

from pathlib import Path

import pikepdf
import pymupdf
import pytest

from pdft_engine import estimate_units, pdfops, pipeline
from tests.support import direct_sink
from tests.support.translators import PseudoTranslator
from tests.test_glyph_recovery import NAME, _font, _pdf, _type0

FIXTURES = Path(__file__).parent / "fixtures"
READABLE_LINE = "Name (as shown on your income tax return)"


def _unreadable_page(tmp_path: Path, name: str = "bad.pdf", decodable: bool = False) -> Path:
    if decodable:
        return _pdf(tmp_path / name, _font(tmp_path / f"{name}.ttf"))
    # The IHS shape: a nameless font whose glyph ids read back as control codes (U+0001..).
    program = _font(tmp_path / f"{name}.ttf", swap=("i", "m"))
    pdf = pikepdf.new()
    font = pdf.make_indirect(_type0(pdf, NAME, program))
    shown = b"".join(f"{gid:04X}".encode() for gid in range(1, 16))
    page = pikepdf.Page(pikepdf.Dictionary(
        Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
        Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
        Contents=pdf.make_stream(b"BT /F1 12 Tf 72 700 Td <" + shown + b"> Tj ET")))
    pdf.pages.append(page)
    pdf.save(tmp_path / name)
    return tmp_path / name


def _two_pages(tmp_path: Path) -> Path:
    """Page 1 readable (Helvetica), page 2 unreadable (nameless font)."""
    first = tmp_path / "readable.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), READABLE_LINE)
        document.save(first)
    bad = _unreadable_page(tmp_path)
    out = tmp_path / "two.pdf"
    with pikepdf.open(first) as pdf, pikepdf.open(bad) as other:
        pdf.pages.extend(other.pages)
        pdf.save(out)
    return out


def test_only_the_nameless_page_is_unreadable(tmp_path) -> None:
    source = _two_pages(tmp_path)
    assert pdfops.unreadable_pages(source) == frozenset({2})
    kinds = pdfops.probe_pages(source, 10)
    assert [(k.has_text, k.scanned, k.unreadable) for k in kinds] == [
        (True, False, False),
        (True, False, True),
    ]
    assert kinds[1].photo_words is None


def test_a_decoded_font_a_mixed_page_and_a_scan_are_not_unreadable(tmp_path) -> None:
    decoded = _unreadable_page(tmp_path, "decoded.pdf", decodable=True)
    assert pdfops.unreadable_pages(decoded) == frozenset()
    mixed = _unreadable_page(tmp_path, "mixed-src.pdf")
    with pymupdf.open(mixed) as document:
        document[0].insert_text((72, 72), READABLE_LINE)
        document.save(tmp_path / "mixed.pdf")
    assert pdfops.unreadable_pages(tmp_path / "mixed.pdf") == frozenset()
    assert pdfops.unreadable_pages(FIXTURES / "all-scanned.pdf") == frozenset()
    kinds = pdfops.probe_pages(FIXTURES / "all-scanned.pdf", 10)
    assert not any(k.unreadable for k in kinds)


def test_a_nameless_page_with_a_form_field_stays_a_text_page(tmp_path) -> None:
    # Blanking /Contents leaves the field, which would still be translated unpriced.
    source = _unreadable_page(tmp_path, "field-src.pdf")
    assert pdfops.unreadable_pages(source) == frozenset({1})
    with pymupdf.open(source) as document:
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_name = "name"
        widget.rect = pymupdf.Rect(72, 100, 300, 120)
        document[0].add_widget(widget)
        document.save(tmp_path / "field.pdf")
    assert pdfops.unreadable_pages(tmp_path / "field.pdf") == frozenset()


def test_strict_unreadable_pages_raises_where_probe_fails_open(tmp_path, monkeypatch) -> None:
    from pdft_engine import glyph_recovery

    def broken(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(glyph_recovery, "decoded_copy", broken)
    source = _two_pages(tmp_path)
    assert pdfops.unreadable_pages(source) == frozenset()
    with pytest.raises(RuntimeError):
        pdfops.unreadable_pages(source, strict=True)


def test_the_unreadable_page_is_priced_at_zero(tmp_path) -> None:
    source = _two_pages(tmp_path)
    (both, blocks_both), observed, _ = estimate_units.count_pages(source, [1, 2])
    (alone, blocks_alone), _, _ = estimate_units.count_pages(source, [1])
    assert observed[1] == (2, 0, False, 0)
    assert both == alone and blocks_both == blocks_alone
    assert estimate_units.count_billable_units(source, [1, 2]).per_page_block_counts[1] == 0


@pytest.fixture
def job_tmp_base(isolated_job_env: Path) -> Path:
    return isolated_job_env


def _trace(page) -> list:
    return [
        (span["font"], round(span["size"], 2),
         tuple((c[0], c[1], round(c[2][0], 2), round(c[2][1], 2)) for c in span["chars"]))
        for span in page.get_texttrace()
    ]


def test_a_kept_unreadable_page_is_delivered_as_printed_without_a_refund_flag(
    job_tmp_base, tmp_path
) -> None:
    job_dir = job_tmp_base / f"job-{'0b' * 16}"
    job_dir.mkdir(parents=True)
    original = job_dir / "original.pdf"
    original.write_bytes(_two_pages(tmp_path).read_bytes())
    out_dir = tmp_path / "render"
    out_dir.mkdir()

    def finalize_document(doc_tmp_path):
        doc_tmp_path.rename(out_dir / "document.pdf")
        return True

    outcome = direct_sink.run_pipeline_compat(
        pdf_path=original, kept_pages=[1, 2], target_lang="Japanese", dnt_terms=[],
        translator=PseudoTranslator(), provider="anthropic",
        finalize_page=lambda _number, _path: True, finalize_document=finalize_document,
        is_cancelled=lambda: False,
    )
    assert outcome.status == "done"
    first, second = outcome.pages
    assert first.page_flag is None
    assert second.page_flag == "page_copied_unchanged"
    assert second.page_flag_message == pipeline.PAGE_UNREADABLE_KEPT_MESSAGE
    assert second.page_source_text_flag is None
    assert not second.blocks
    with pymupdf.open(original) as source, pymupdf.open(out_dir / "document.pdf") as result:
        assert result.page_count == 2
        assert _trace(result[1]) == _trace(source[1])
        assert result[1].get_pixmap(dpi=72).samples == source[1].get_pixmap(dpi=72).samples
        assert result[0].get_text() != source[0].get_text()  # the readable page was translated
