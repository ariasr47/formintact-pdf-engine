"""A tick box whose declared text is not what its glyph is called is redrawn by the glyph's name.

A run can declare one text (marked-content ActualText: U+FFFD, or a square) over glyphs that
its own font calls something else (an underscore, a Wingdings box). The redraw compares the
run's text with the glyphs under its box and refuses when they differ, so the piece used to be
dropped. The extractor now records the run as its font names its glyphs (`glyph_text`), only
where that differs from the declared text; the redraw checks it, by the same exact rule, only
where the declared text refused. Each test guards a way this fails without a sign.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pymupdf

from pdf_translate import run_extract, run_retypeset, run_strip
from pdf_translate.extract_segments import (
    glyph_text_of,
    pair_glyph,
    slice_members,
)
from tests.test_source_retention import _target_font

retypeset_module = importlib.import_module("pdf_translate.retypeset")

KEY = (20.0, 50.0, "Helvetica", 12.0)
OTHER = (40.0, 50.0, "Helvetica", 12.0)


def test_a_span_pairs_only_one_to_one_and_every_doubt_leaves_the_field_off():
    # L-T5a. A wrong partner would make the fallback vouch the wrong glyph.
    counts = {KEY: 1, OTHER: 1}
    assert pair_glyph(KEY, 8.0, counts, {KEY: ["_"]}) == "_"
    # the key occurs twice in the declared reading, or twice in the glyph reading
    assert pair_glyph(KEY, 8.0, {KEY: 2}, {KEY: ["_"]}) is None
    assert pair_glyph(KEY, 8.0, counts, {KEY: ["_", "_"]}) is None
    # no partner and a width: a span the glyph reading lost is doubt
    assert pair_glyph(KEY, 8.0, counts, {}) is None
    # no partner and zero width: a declared-text-only span, no glyph under it
    assert pair_glyph(KEY, 0.0, counts, {}) == ""
    # a partner that holds an unmapped character
    assert pair_glyph(KEY, 8.0, counts, {KEY: ["a�"]}) is None
    # the run joins its members in order, and any doubt gives None
    members = [(0, 2, "ab", True), (2, 3, "", False), (3, 5, "cd", True)]
    assert glyph_text_of(members, "xyzvw") == "abcd"
    assert glyph_text_of([(0, 2, "ab", True), (2, 5, None, False)], "xyzvw") is None
    # the member records must cover the text end to end
    assert glyph_text_of(members, "xyzvwq") is None
    assert glyph_text_of([(1, 5, "abcd", True)], "xyzvw") is None
    # a member the cut goes through: aligned gives the matching slice, not aligned is doubt
    aligned = [(0, 6, "abcdef", True)]
    assert glyph_text_of(slice_members(aligned, 2, 4), "cd") == "cd"
    assert glyph_text_of(slice_members(aligned, 0, 3), "abc") == "abc"
    assert glyph_text_of(slice_members(aligned, 3, 6), "def") == "def"
    unaligned = [(0, 6, "xy", False)]
    assert glyph_text_of(slice_members(unaligned, 2, 4), "cd") is None
    # a member wholly inside the cut is kept, one wholly outside is dropped
    both = [(0, 3, "AAA", False), (3, 6, "BBB", False)]
    assert glyph_text_of(slice_members(both, 3, 6), "bbb") == "BBB"


def _original(tmp_path: Path) -> Path:
    """A `_` under marked-content ActualText U+FFFD, and a plain word beside it.

    The ActualText is in the page content stream, wrapped with the library's own helper; MuPDF
    reads it into the run's text exactly as it reads struct-tree ActualText (checked: the run
    extracts as U+FFFD), so no struct tree is built.
    """
    path = tmp_path / "original.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=120)
        page.insert_text((20, 50), "_", fontname="helv", fontsize=14)
        retypeset_module.wrap_last_bt_actualtext(page, "�")
        page.insert_text((120, 50), "Name", fontname="helv", fontsize=12)
        document.save(path)
    return path


def _segments(extracted) -> list[dict]:
    return json.loads(Path(extracted.segments_path).read_text(encoding="utf-8"))["segments"]


def test_the_field_is_on_the_run_that_disagrees_and_on_no_other(tmp_path):
    # L-T5b. A field on runs that agree changes every form; a missing field and the cure
    # silently does nothing.
    extracted = run_extract(str(_original(tmp_path)), str(tmp_path))
    box, word = _segments(extracted)
    assert box["text"] == "�"
    assert box["glyph_text"] == "_"
    assert word["text"] == "Name"
    assert "glyph_text" not in word


def _redraw(tmp_path: Path, edit=None):
    original = _original(tmp_path)
    stripped, output = tmp_path / "stripped.pdf", tmp_path / "out.pdf"
    run_strip(str(original), str(stripped))
    extracted = run_extract(str(original), str(tmp_path))
    if edit is not None:
        segments = json.loads(Path(extracted.segments_path).read_text(encoding="utf-8"))
        edit(segments)
        Path(extracted.segments_path).write_text(json.dumps(segments), encoding="utf-8")
    face = _target_font(tmp_path / "target.ttf", chars=" NameNombr")
    mapping = tmp_path / "translations.json"
    mapping.write_text(json.dumps({
        "fonts": {role: str(face) for role in ("regular", "bold", "italic", "bold_italic")},
        "lang": "es", "translations": {"Name": "Nombre"},
    }), encoding="utf-8")
    result = run_retypeset(str(stripped), extracted.segments_path, str(mapping), str(output),
                           original=str(original))
    return output, result


def _kinds(result, kind):
    return [row for row in result.warnings if row["kind"] == kind]


def test_a_run_redrawn_by_its_glyph_name_paints_that_glyph_and_nothing_else_vouches(tmp_path):
    # L-T5c. The fallback must keep the exact rule: with a glyph_text that is not the glyph, the
    # run is refused and reported, never painted.
    output, result = _redraw(tmp_path)
    assert not _kinds(result, "unmapped_text_not_drawn")
    rows = _kinds(result, "replayed_by_glyph_codes")
    assert [(row["page"], row["accounted"], row["painted"], row["declared_only"],
             row["glyph_only"]) for row in rows] == [(0, False, 1, ["U+FFFD"], ["U+005F"])]
    with pymupdf.open(output) as document:
        painted = [pymupdf.Rect(d["rect"]) for d in document[0].get_drawings()
                   if d["fill"] is not None and pymupdf.Rect(d["rect"]).x0 < 60]
    assert len(painted) == 1
    assert pymupdf.Rect(18, 35, 30, 55).contains(painted[0])  # the run's box, grown a little
    # the same page with the field edited to a character the glyph is not: refused
    (tmp_path / "wrong").mkdir()
    _, wrong = _redraw(tmp_path / "wrong", lambda s: s["segments"][0].update(glyph_text="x"))
    assert [row["reason"] for row in _kinds(wrong, "unmapped_text_not_drawn")] == ["unbound-glyphs"]
    assert not _kinds(wrong, "replayed_by_glyph_codes")


def test_a_declared_text_only_run_is_kept_with_nothing_painted(tmp_path):
    # L-T5d. A run with text and no glyph under its box (glyph_text is empty) is not a loss: it
    # is kept, nothing is painted for it, and it is not reported as not drawn.
    def inject(segments):
        phantom = dict(segments["segments"][0])
        phantom.update(id=99, text="    ", core="", glyph_text="", drawing=True,
                       passthrough=True, bbox=[200.0, 70.0, 220.0, 90.0],
                       origin=[200.0, 85.0])
        segments["segments"].append(phantom)

    output, result = _redraw(tmp_path, inject)
    assert not _kinds(result, "unmapped_text_not_drawn")
    rows = [row for row in _kinds(result, "replayed_by_glyph_codes") if row["segment_id"] == 99]
    assert [(row["painted"], row["glyph_only"]) for row in rows] == [(0, [])]
    with pymupdf.open(output) as document:
        assert not [d for d in document[0].get_drawings() if d["fill"] is not None
                    and pymupdf.Rect(d["rect"]).y0 > 65]
