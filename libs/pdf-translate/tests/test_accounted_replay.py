"""A kept line whose box holds a neighbour's glyph is replayed with exactly its own glyphs.

The engine keeps a line it cannot redraw by painting the source glyphs of that line. A
neighbour's first letter that starts inside the line's box used to make the whole line
refuse, and the page with it. Accounted replay hands that letter back to the one run that
owns it, and refuses whenever the owner is not certain.
"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from pdf_translate import PlacementError, run_extract, run_retypeset, run_strip
from tests.test_source_retention import _target_font


def _build(tmp_path: Path, widen: dict) -> tuple:
    """Alpha, Beta, Gamma on one baseline; Alpha is kept as printed (a source_glyphs line).

    `widen` replaces the bbox of a run after extraction, so one run's box can hold a glyph
    that starts in its neighbour.
    """
    original, stripped = tmp_path / "original.pdf", tmp_path / "stripped.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=120)
        for x, text in ((20, "Alpha"), (70, "Beta"), (120, "Gamma")):
            page.insert_text((x, 50), text, fontname="helv", fontsize=12)
        document.save(original)
    run_strip(str(original), str(stripped))
    extracted = run_extract(str(original), str(tmp_path))
    segments = json.loads(Path(extracted.segments_path).read_text(encoding="utf-8"))
    for segment in segments["segments"]:
        if segment["core"] in widen:
            segment["bbox"] = widen[segment["core"]]
    Path(extracted.segments_path).write_text(json.dumps(segments), encoding="utf-8")
    face = _target_font(tmp_path / "target.ttf", chars=" AlphaBetoGm")
    mapping = tmp_path / "translations.json"
    mapping.write_text(json.dumps({
        "fonts": {role: str(face) for role in ("regular", "bold", "italic", "bold_italic")},
        "lang": "es", "source_glyphs": ["Alpha"],
        "translations": {"Alpha": "Alpha", "Beta": "Beto", "Gamma": "Gama"},
    }), encoding="utf-8")
    output = tmp_path / "out.pdf"
    return original, stripped, extracted, mapping, output


def _run(tmp_path, widen):
    original, stripped, extracted, mapping, output = _build(tmp_path, widen)
    result = run_retypeset(str(stripped), extracted.segments_path, str(mapping), str(output),
                           original=str(original))
    return original, output, result


def test_a_neighbours_glyph_in_the_box_is_handed_back_and_only_the_lines_own_are_painted(tmp_path):
    # Alpha's box now reaches x=72, so the "B" of Beta (origin x=70) lies inside it. Beta is the
    # only other run that binds that glyph, and its text needs a "B".
    original, output, result = _run(tmp_path, {"Alpha": [20.0, 37.1, 72.0, 53.59]})
    rows = [row for row in result.warnings if row["kind"] == "source_glyphs_accounted"]
    assert [(row["page"], row["core"], row["removed"], row["reached"]) for row in rows] == [
        (0, "Alpha", 1, 0)]
    with pymupdf.open(original) as source:
        letters = [pymupdf.Rect(char[3]) for span in source[0].get_texttrace()
                   if span["bbox"][0] < 60 for char in span["chars"]]
    assert len(letters) == 5
    with pymupdf.open(output) as document:
        painted = sorted((pymupdf.Rect(d["rect"]) for d in document[0].get_drawings()
                          if d["fill"] is not None), key=lambda rect: rect.x0)
    # One filled path per glyph of "Alpha", each on its own source letter, none on Beta's "B".
    assert len(painted) == 5
    for rect, letter in zip(painted, letters):
        assert letter.contains(pymupdf.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2))
    assert all(rect.x0 < 69 for rect in painted)


def test_a_glyph_two_other_runs_could_own_is_never_handed_back(tmp_path):
    # Gamma's box also reaches back over the "B": two runs bind it, so no one can be named its owner.
    original, stripped, extracted, mapping, output = _build(tmp_path, {
        "Alpha": [20.0, 37.1, 72.0, 53.59], "Gamma": [68.0, 37.1, 162.67, 53.59]})
    with pytest.raises(PlacementError) as caught:
        run_retypeset(str(stripped), extracted.segments_path, str(mapping), str(output),
                      original=str(original))
    assert [(row["core"], row["reason"]) for row in caught.value.refusals["source_glyphs"]] == [
        ("Alpha", "unbound-glyphs")]


def test_a_missing_letter_that_another_run_binds_is_not_taken_from_it(tmp_path):
    # Alpha's box ends at its last letter's origin (x=44), so that "a" is unbound; Beta's box
    # starts at x=43 and binds it. It is Beta's, and Alpha stays refused.
    original, stripped, extracted, mapping, output = _build(tmp_path, {
        "Alpha": [20.0, 37.1, 44.0, 53.59], "Beta": [43.0, 37.1, 94.68, 53.59]})
    with pytest.raises(PlacementError) as caught:
        run_retypeset(str(stripped), extracted.segments_path, str(mapping), str(output),
                      original=str(original))
    assert [(row["core"], row["reason"]) for row in caught.value.refusals["source_glyphs"]] == [
        ("Alpha", "unbound-glyphs")]


def test_a_surplus_letter_that_two_glyphs_could_be_is_never_chosen_between(tmp_path):
    # Alpha's box reaches over all of Beta, and Beta's box reaches back over Alpha's last "a".
    # The surplus "a" is then either Alpha's own copy or Beta's: both have one other run that
    # needs an "a". Removing the earlier one would paint Beta's "a" in Alpha's place, and the
    # multiset would still match. No one can say which it is, so Alpha stays refused.
    original, stripped, extracted, mapping, output = _build(tmp_path, {
        "Alpha": [20.0, 37.1, 110.0, 53.59], "Beta": [43.0, 37.1, 94.68, 53.59]})
    with pytest.raises(PlacementError) as caught:
        run_retypeset(str(stripped), extracted.segments_path, str(mapping), str(output),
                      original=str(original))
    assert [(row["core"], row["reason"]) for row in caught.value.refusals["source_glyphs"]] == [
        ("Alpha", "unbound-glyphs")]


def test_a_line_replayed_twice_is_painted_once_and_keeps_its_search_text(tmp_path):
    # Source retention cannot vouch this line (its character spacing is set outside BT), so its
    # glyphs are replayed as outlines. The same line is also a source_glyphs line, which used to
    # replay it a second time and, on that path, set no text at all: two identical paints, and
    # a line that could not be found or copied. Neither shows in any check.
    text = "Name of the applicant"
    original, stripped = tmp_path / "original.pdf", tmp_path / "stripped.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=120)
        page.insert_text((20, 50), text, fontname="helv", fontsize=12)
        xref = page.get_contents()[0]
        document.update_stream(xref, b"q 1 Tc\n" + document.xref_stream(xref) + b"\nQ\n")
        document.save(original)
    run_strip(str(original), str(stripped))
    extracted = run_extract(str(original), str(tmp_path))
    face = _target_font(tmp_path / "target.ttf", chars=" Namoftheplicn")
    mapping = tmp_path / "translations.json"
    mapping.write_text(json.dumps({
        "fonts": {role: str(face) for role in ("regular", "bold", "italic", "bold_italic")},
        "lang": "es", "source_glyphs": [text], "translations": {text: text},
    }), encoding="utf-8")
    output = tmp_path / "out.pdf"
    run_retypeset(str(stripped), extracted.segments_path, str(mapping), str(output),
                  original=str(original))
    with pymupdf.open(output) as document:
        painted = [d for d in document[0].get_drawings() if d["fill"] is not None]
        assert len(painted) == len(text.replace(" ", ""))
        assert text in document[0].get_text()


def test_a_surplus_letter_whose_other_copy_has_two_claimants_is_never_chosen_between():
    # X "ab" has a@10 and b@20; Y "bc" has b@30 and its box reaches back over X's b@20; a third
    # run Z also binds Y's b@30. That glyph has two claimants, so it was never counted as a
    # candidate, and X's own b@20 (one claimant, Y) was removed as the surplus: X painted Y's b.
    # Two copies of "b" for a surplus of one, so no one can say which is X's own: X refuses.
    from pdf_translate import source_retention as retention

    def glyph(char, x, seq):
        return {"ucs": ord(char), "gid": ord(char), "origin": (x, 50.0), "kind": "fill", "seq": seq,
                "rgb": (0, 0, 0), "ink": (x, 43.0, x + 4, 50.0), "unsafe": None, "dir": (1.0, 0.0),
                "ops": (("m", x, 50.0), ("l", x + 4, 50.0), ("l", x + 4, 43.0), ("h",))}

    def run(text, x0, x1, origin, name):
        return {"id": name, "text": text, "core": text, "origin": (origin, 50.0), "size": 10.0,
                "dir": (1.0, 0.0), "bbox": (x0, 40.0, x1, 52.0)}

    def area(segment):
        return tuple(pymupdf.Rect(segment["bbox"]) + (-0.5, -0.5, 0.5, 0.5))

    x, y, z = run("ab", 10, 40, 10, "X"), run("bc", 15, 60, 30, "Y"), run("b", 25, 35, 25, "Z")
    others = [(s, retention._Binder(s, pymupdf.Identity, area(s))) for s in (x, y, z)]
    glyphs = [glyph("a", 10, 0), glyph("b", 20, 1), glyph("b", 30, 2), glyph("c", 45, 3)]
    drawn, reason, _ = retention._replay_accounted(x, glyphs, [], area(x), pymupdf.Identity, others)
    assert (drawn, reason) == (None, "unbound-glyphs")


def test_a_glyph_one_call_reached_for_is_not_reached_again_by_the_next_call_on_the_page():
    # X "ab" and Y "cb" each lack their "b"; one unclaimed "b" lies between them, within reach of
    # both. Two replay calls for one page read the page twice, so the glyph is a new object each
    # time: the shared set must know it by glyph id and origin, or both runs take the same "b"
    # and one run's own letter is lost unreported.
    from pdf_translate import source_retention as retention

    def glyphs():
        return [{"ucs": ord(char), "gid": ord(char), "origin": (x, 50.0), "kind": "fill", "seq": seq,
                 "rgb": (0, 0, 0), "ink": (x, 43.0, x + 4, 50.0), "unsafe": None, "dir": (1.0, 0.0),
                 "ops": (("m", x, 50.0), ("l", x + 4, 50.0), ("l", x + 4, 43.0), ("h",))}
                for seq, (char, x) in enumerate((("a", 10), ("b", 30), ("c", 42)))]

    def run(text, x0, x1, name):
        return {"id": name, "text": text, "core": text, "origin": (x0, 50.0), "size": 10.0,
                "dir": (1.0, 0.0), "bbox": (x0, 40.0, x1, 52.0)}

    def area(segment):
        return tuple(pymupdf.Rect(segment["bbox"]) + (-0.5, -0.5, 0.5, 0.5))

    x, y = run("ab", 10, 20, "X"), run("cb", 40, 50, "Y")
    others = [(s, retention._Binder(s, pymupdf.Identity, area(s))) for s in (x, y)]
    reached = set()
    drawn, reason, detail = retention._replay_accounted(
        x, glyphs(), [], area(x), pymupdf.Identity, others, reached)
    assert reason is None and detail["reached"] == 1 and len(drawn) == 2
    drawn, reason, _ = retention._replay_accounted(
        y, glyphs(), [], area(y), pymupdf.Identity, others, reached)
    assert (drawn, reason) == (None, "unbound-glyphs")
    # Without the shared set the second call takes it too: the case can fail.
    drawn, reason, _ = retention._replay_accounted(
        y, glyphs(), [], area(y), pymupdf.Identity, others, set())
    assert reason is None


def _drawings_page(tmp_path: Path, widen: dict) -> tuple:
    """Alpha and Beta are drawing runs (kept by their own glyphs, never translated); Gamma is
    ordinary text. `widen` replaces a run's box after extraction."""
    original, stripped = tmp_path / "original.pdf", tmp_path / "stripped.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=120)
        for x, text in ((20, "Alpha"), (70, "Beta"), (120, "Gamma")):
            page.insert_text((x, 50), text, fontname="helv", fontsize=12)
        document.save(original)
    run_strip(str(original), str(stripped))
    extracted = run_extract(str(original), str(tmp_path))
    segments = json.loads(Path(extracted.segments_path).read_text(encoding="utf-8"))
    for segment in segments["segments"]:
        if segment["core"] in ("Alpha", "Beta"):
            segment.update(drawing=True, passthrough=True)
        if segment["core"] in widen:
            segment["bbox"] = widen[segment["core"]]
    Path(extracted.segments_path).write_text(json.dumps(segments), encoding="utf-8")
    face = _target_font(tmp_path / "target.ttf", chars=" Gamo")
    mapping = tmp_path / "translations.json"
    mapping.write_text(json.dumps({
        "fonts": {role: str(face) for role in ("regular", "bold", "italic", "bold_italic")},
        "lang": "es", "translations": {"Gamma": "Gama"},
    }), encoding="utf-8")
    output = tmp_path / "out.pdf"
    result = run_retypeset(str(stripped), extracted.segments_path, str(mapping), str(output),
                           original=str(original))
    return output, result


def test_a_drawing_whose_box_holds_its_neighbours_tick_paints_only_its_own(tmp_path):
    # Alpha's box reaches x=72, over the "B" of Beta (origin x=70). Both are drawing runs kept by
    # the unmapped call, which now takes the accounted pass: Beta is the one other run that binds
    # the "B" and needs it, so it is taken off Alpha, and each run paints only its own glyphs.
    output, result = _drawings_page(tmp_path, {"Alpha": [20.0, 37.1, 72.0, 53.59]})
    rows = [row for row in result.warnings if row["kind"] == "unmapped_text_accounted"]
    assert [(row["page"], row["core"], row["removed"], row["reached"]) for row in rows] == [
        (0, "Alpha", 1, 0)]
    assert not [row for row in result.warnings if row["kind"] == "unmapped_text_not_drawn"]
    with pymupdf.open(output) as document:
        painted = [pymupdf.Rect(d["rect"]) for d in document[0].get_drawings()
                   if d["fill"] is not None]
        assert "Beta" in document[0].get_text()  # Beta keeps its own source text operators
    # "Alpha" is five filled glyphs, none of them on Beta's "B" (origin x=70).
    assert len(painted) == 5
    assert all(rect.x1 < 69 for rect in painted)

    # A third run whose box also binds that "B" makes it unattributable: Alpha refuses.
    (tmp_path / "third").mkdir()
    _, refused = _drawings_page(tmp_path / "third", {
        "Alpha": [20.0, 37.1, 72.0, 53.59], "Gamma": [68.0, 37.1, 162.67, 53.59]})
    assert [(row["core"], row["reason"]) for row in refused.warnings
            if row["kind"] == "unmapped_text_not_drawn"] == [("Alpha", "unbound-glyphs")]
    assert not [row for row in refused.warnings if row["kind"] == "unmapped_text_accounted"]
