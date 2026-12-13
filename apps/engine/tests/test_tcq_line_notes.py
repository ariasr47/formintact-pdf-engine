"""E3 (AC 62 engine part, AC 63): line notes are counted, flagged and reported, and drawn only
when a note word exists. The words are empty until design canvas D1, so these tests set a
test-only word and never ship one.

The decision is tested on the pure function (`plan_notes`), not by rendering pages. The plan
also names a rasterised-crop test (ink at the marker); it needs a rendering run and is left to
the closer. What is run here is a tiny synthetic one-page PDF read back through its text layer.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pymupdf
from pdft_engine_contract.items import TranslationItem

from pdft_engine import callback_client, line_notes
from pdft_engine import pipeline as pl

WORDS = {"kept_as_original": "TESTNOTE", "figures_mismatch": "TESTFIG"}


def _font() -> str:
    from pdft_engine import skill_placement

    return str(skill_placement.resolve_font_roles("es")["regular"])


def occ(core, page, ordinal, bbox=(50.0, 100.0, 150.0, 112.0)):
    return SimpleNamespace(
        core=core,
        original_page=page,
        subset_page=page - 1,
        page_segment_ordinal=ordinal,
        bbox=bbox,
        origin=(bbox[0], bbox[3]),
        source_size=10.0,
    )


def plan(notes, occurrences, help_texts=(), item_cores=None):
    cores = item_cores or {text: (text,) for text in notes}
    return line_notes.plan_notes(notes, cores, set(help_texts), occurrences)


def test_a_line_printed_twice_gets_one_numbered_note_on_each_pages_count():
    out = plan({"Total": "kept_as_original"}, [occ("Total", 1, 0), occ("Total", 2, 0)])
    assert [(p.original_page, p.number) for p in out.places] == [(1, 1), (2, 1)]
    assert out.counts["noted_lines"] == 1 and out.counts["places"] == 2
    assert out.flagged_pages == frozenset()


def test_a_fourth_note_flags_the_page_and_draws_only_three():
    names = ["a", "b", "c", "d"]
    notes = {n: "kept_as_original" if i % 2 else "figures_mismatch" for i, n in enumerate(names)}
    out = plan(notes, [occ(n, 1, i) for i, n in enumerate(names)] + [occ("a", 2, 0)])
    assert [p.number for p in out.places if p.original_page == 1] == [1, 2, 3]
    assert out.flagged_pages == frozenset({1})
    assert out.counts["over_budget"] == 1 and out.counts["places"] == 4  # 3 on page 1, 1 on page 2


def test_a_help_text_note_is_reported_and_uses_no_page_place():
    names = ["a", "b", "c"]
    notes = {n: "figures_mismatch" for n in names} | {"help": "kept_as_original"}
    out = plan(notes, [occ(n, 1, i) for i, n in enumerate(names)], help_texts={"help"})
    assert len(out.places) == 3 and out.flagged_pages == frozenset()
    assert out.counts["help_text"] == 1 and out.counts["over_budget"] == 0


def test_a_paragraph_item_takes_one_place_per_page_it_is_printed_on_not_one_per_line():
    notes = {"para": "kept_as_original"}
    out = plan(notes, [occ("l1", 1, 0), occ("l2", 1, 1)], item_cores={"para": ("l1", "l2")})
    assert [(p.original_page, p.number) for p in out.places] == [(1, 1)]


def test_no_note_anywhere_is_a_strict_no_op(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    out = plan({}, [occ("a", 1, 0)])
    assert out.places == () and out.flagged_pages == frozenset() and out.is_empty
    missing = tmp_path / "does-not-exist.pdf"  # touching it would raise
    assert line_notes.draw_notes(missing, out, _font()) == frozenset()
    assert line_notes.log_line(out) is None


def test_with_empty_words_nothing_is_drawn_but_counts_and_flags_are_identical(
    tmp_path, monkeypatch
):
    names = ["a", "b", "c", "d"]
    notes = {n: "kept_as_original" for n in names}
    occurrences = [occ(n, 1, i) for i, n in enumerate(names)]
    monkeypatch.setattr(line_notes, "NOTE_WORDS", {})
    empty = plan(notes, occurrences)
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    worded = plan(notes, occurrences)
    assert empty == worded and empty.flagged_pages == frozenset({1})
    monkeypatch.setattr(line_notes, "NOTE_WORDS", {})
    assert line_notes.draw_notes(tmp_path / "nope.pdf", empty, _font()) == frozenset()


def test_log_line_carries_counts_only():
    out = plan({"secret line text": "kept_as_original"}, [occ("secret line text", 1, 0)])
    text = line_notes.log_line(out)
    assert "secret" not in text and "noted_lines=1" in text and "places=1" in text


def _page_pdf(path, field_at=None):
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    page.insert_text((50, 110), "Total due", fontsize=10)
    if field_at is not None:
        widget = pymupdf.Widget()
        widget.field_name = "a.b[0].c[0]"
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.rect = pymupdf.Rect(*field_at)
        page.add_widget(widget)
    doc.save(str(path))
    doc.close()


def test_drawing_adds_marker_and_word_to_text_layer_and_keeps_the_field(tmp_path, monkeypatch):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    pdf = tmp_path / "p.pdf"
    _page_pdf(pdf, field_at=(152, 98, 200, 114))  # field sits right of the line
    out = plan({"Total": "kept_as_original"}, [occ("Total", 1, 0)])
    failed = line_notes.draw_notes(pdf, out, _font())
    assert failed == frozenset()
    with pymupdf.open(str(pdf)) as doc:
        assert [w.field_name for w in doc[0].widgets()] == ["a.b[0].c[0]"]
        text = doc[0].get_text()
        assert "TESTNOTE" in text and "1" in text
        marker = [b for b in doc[0].get_text("words") if b[4] == "1"][0]
        field = pymupdf.Rect(152, 98, 200, 114)
        assert not pymupdf.Rect(marker[:4]).intersects(field)  # went to the left side instead


def test_a_marker_with_no_clear_spot_is_not_drawn_and_flags_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    pdf = tmp_path / "p.pdf"
    _page_pdf(pdf, field_at=(0, 90, 300, 125))  # fields cover both sides
    out = plan({"Total": "kept_as_original"}, [occ("Total", 1, 0)])
    assert line_notes.draw_notes(pdf, out, _font()) == frozenset({1})
    with pymupdf.open(str(pdf)) as doc:
        assert "TESTNOTE" not in doc[0].get_text()


class _Transport:
    def __init__(self, results):
        self._results = results

    def post(self, body):
        req = json.loads(body)
        return 200, json.dumps(
            {
                "render_id": req["render_id"],
                "seq": req["seq"],
                "next_seq": req["seq"] + 1,
                "status": "translated",
                "cause": None,
                "results": self._results,
            }
        ).encode()


def _client(results):
    return callback_client.CallbackClient(
        _Transport(results), render_id="a" * 32, job_id="b" * 32, token="t"
    )


def test_client_keeps_a_note_map_beside_translations_and_none_when_absent():
    items = (TranslationItem(id="0", text="a"), TranslationItem(id="1", text="b"))
    noted = _client(
        [
            {"id": "0", "translation": "A", "note": "kept_as_original"},
            {"id": "1", "translation": "B"},
        ]
    ).translate(items, "es")
    assert noted.notes == {"0": "kept_as_original"}
    plain = _client([{"id": "0", "translation": "A"}, {"id": "1", "translation": "B"}]).translate(
        items, "es"
    )
    assert plain.notes == {}


def test_native_translate_fn_records_notes_by_masked_text_and_leaves_none_when_absent():
    class Sink:
        def is_cancelled(self):
            return False

        def progress(self, event):
            pass

        def translate(self, items, target_lang):
            return pl.TranslateReply(
                "translated",
                None,
                [SimpleNamespace(id=i.id, translation=i.text.upper()) for i in items],
                notes={"1": "figures_mismatch"},
            )

    notes: dict[str, str] = {}
    fn = pl._native_translate_fn("es", Sink(), translate_outcome={"cause": None}, notes_out=notes)
    assert fn(["x", "y"]) == {"x": "X", "y": "Y"}
    assert notes == {"y": "figures_mismatch"}


# ---- E3-R (AC 63): viewed space, drawn extent, printed text, a failed draw flags ----


def _gap(a, b):
    a, b = pymupdf.Rect(a), pymupdf.Rect(b)
    dx = max(0.0, a.x0 - b.x1, b.x0 - a.x1)
    dy = max(0.0, a.y0 - b.y1, b.y0 - a.y1)
    return (dx * dx + dy * dy) ** 0.5


def _upright_pdf(path, lines, rotation=0, size=(300, 400)):
    """Lines read left to right as VIEWED, whatever the rotation. lines = (x, y, text) viewed."""
    doc = pymupdf.open()
    page = doc.new_page(width=size[0], height=size[1])
    page.set_rotation(rotation)
    for x, y, text in lines:
        point = pymupdf.Point(x, y) * page.derotation_matrix
        page.insert_text(point, text, fontsize=10, rotate=rotation)
    doc.save(str(path))
    doc.close()


def _words(path):
    with pymupdf.open(str(path)) as doc:
        return [(pymupdf.Rect(w[:4]), w[4]) for w in doc[0].get_text("words")]


def _plan_for(path, text_words, text_bbox_override=None):
    rects = [r for r, t in _words(path) if t in text_words]
    bbox = text_bbox_override or tuple(pymupdf.Rect(rects[0]).include_rect(rects[-1]))
    return plan({"Total": "kept_as_original"}, [occ("Total", 1, 0, bbox=tuple(bbox))])


def test_marker_sits_beside_its_line_on_a_rotated_page(tmp_path, monkeypatch):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    pdf = tmp_path / "r.pdf"
    _upright_pdf(pdf, [(50, 110, "Total due")], rotation=90)
    before = _words(pdf)
    out = _plan_for(pdf, {"Total", "due"})
    assert line_notes.draw_notes(pdf, out, _font()) == frozenset()
    after = _words(pdf)
    line_rects = [r for r, t in before]
    ones = [r for r, t in after if t == "1"]
    assert ones, "no marker in the text layer"
    near = min(ones, key=lambda r: min(_gap(r, lr) for lr in line_rects))
    assert min(_gap(near, lr) for lr in line_rects) <= 4
    assert not any(near.intersects(lr) for lr in line_rects)
    with pymupdf.open(str(pdf)) as doc:
        lines = [
            ("".join(sp["text"] for sp in ln["spans"]), tuple(round(v, 2) for v in ln["dir"]))
            for block in doc[0].get_text("dict")["blocks"]
            for ln in block.get("lines", ())
        ]
    line_dir = next(d for t, d in lines if "Total" in t)
    marker_dirs = {d for t, d in lines if "1" in t.split()}
    assert marker_dirs == {line_dir}


def test_marker_goes_right_of_the_drawn_text_not_over_a_wider_translation(tmp_path, monkeypatch):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    pdf = tmp_path / "w.pdf"
    text = "Total due amount payable"
    _upright_pdf(pdf, [(50, 110, text)])
    length = pymupdf.get_text_length(text, fontsize=10)
    source = (50.0, 100.0, 50.0 + length - 40.0, 112.0)  # source box 40 pt narrower than drawn
    out = plan({"Total": "kept_as_original"}, [occ("Total", 1, 0, bbox=source)])
    assert line_notes.draw_notes(pdf, out, _font()) == frozenset()
    words = _words(pdf)
    drawn = [r for r, t in words if t in text.split()]
    right_edge = max(r.x1 for r in drawn)
    marker = [r for r, t in words if t == "1" and 100 <= (r.y0 + r.y1) / 2 <= 112]
    assert len(marker) == 1
    assert marker[0].x0 >= right_edge - 0.5 and not any(marker[0].intersects(r) for r in drawn)


def test_the_foot_never_overprints_a_printed_footer(tmp_path, monkeypatch):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    pdf = tmp_path / "f.pdf"
    _upright_pdf(pdf, [(50, 110, "Total due"), (14, 396, "Form page two"), (14, 6, "Top line")])
    footer = [r for r, t in _words(pdf) if t in {"Form", "page", "two"}]
    out = _plan_for(pdf, {"Total", "due"})
    failed = line_notes.draw_notes(pdf, out, _font())
    words = _words(pdf)
    for rect, word in words:
        if word == "TESTNOTE":
            assert not any(rect.intersects(f) for f in footer)
            assert not any(
                rect.intersects(r) for r, t in words if t in {"Form", "page", "two", "Top", "line"}
            )
    assert failed in (frozenset(), frozenset({1}))


def test_a_failed_save_leaves_the_pdf_untouched_flags_pages_and_raises_nothing(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", dict(WORDS))
    pdf = tmp_path / "s.pdf"
    _page_pdf(pdf)
    out = plan({"Total": "kept_as_original"}, [occ("Total", 1, 0)])
    original = pdf.read_bytes()

    def boom(self, *args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(pymupdf.Document, "save", boom)
    monkeypatch.setattr(pymupdf.Document, "saveIncr", boom)
    assert line_notes.draw_notes(pdf, out, _font()) == frozenset({1})
    assert pdf.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))
