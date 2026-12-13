"""BX-R (AC 58 engine part, AC 63): the note gate on the engine's own fixture PDF.

`test_tcq_note_gate.py` stubs the library (every room 1000 pt). Here the fixture `fl150_print.pdf`
is prepared (target `es`, paragraph reflow on) and placed ONCE through the real library, with
stand-in replies that add `(= meaning)` spans; the pipeline's gate and `plan_notes` then read the
outcomes. Placement only: nothing is rasterised and no page image or crop is made (the text layer
is read with `get_text`). The note word is test-only.
"""

from __future__ import annotations

import pymupdf
import pytest

from pdft_engine import line_notes, skill_placement
from pdft_engine import pipeline as pl
from tests.support.court_form import court_form
from tests.test_tcq_note_gate import KEPT

PRINTS = "Date job started:"  # room at its place: the meaning prints
NO_ROOM = "If unemployed, date job ended:"  # a meaning too long for any room: dropped
DIGITS = "Age and education"  # an added span holding only a digit run
LATER = "Attach copies of your pay stubs"  # a paragraph; the meaning ends the reply
DROPPED = "professional/occupational license(s)"  # a paragraph; the meaning cannot fit
LONG = " ".join(["significado"] * 150)


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    work = tmp_path_factory.mktemp("tcq-real")
    prepared = skill_placement.prepare_document_translation(
        source_pdf=court_form("fl150_print.pdf"), workdir=work / "prep", target_lang="es"
    )
    item_cores, _help = pl._note_item_maps(prepared)
    paragraph = {
        key: cores
        for key, cores in item_cores.items()
        if key.startswith((LATER, DROPPED)) and len(cores) > 1
    }
    assert len(paragraph) == 2, "the two fixture paragraphs moved: update the names above"
    later = next(k for k in paragraph if k.startswith(LATER))
    dropped = next(k for k in paragraph if k.startswith(DROPPED))
    answers: dict[str, str] = {}
    for text in prepared.masked_texts:
        answers[text] = text
    answers[PRINTS] = "Fecha de inicio (= desde cuándo trabaja):"
    answers[NO_ROOM] = f"Si no trabaja (= {LONG})"
    answers[DIGITS] = "Edad y educación (= Form 1040)"
    answers[later] = "Adjunte copias de sus talones de pago de los dos últimos meses (= un sentido)"  # noqa: E501
    answers[dropped] = f"licencia profesional u ocupacional (= {LONG})"
    for key in (PRINTS, NO_ROOM, DIGITS):
        assert key in item_cores, f"{key!r} is not a line of the fixture"
    result = skill_placement.place_prepared_document(
        prepared=prepared,
        translate=lambda _texts: dict(answers),
        lang="es",
        font=skill_placement.resolve_font_roles("es"),
    )
    return prepared, item_cores, result, later, dropped, paragraph


def _drawn(result, core):
    return next(o.translation for o in result.outcomes if o.core == core)


def _plan(real, *keys):
    prepared, item_cores, result, *_ = real
    notes = {key: KEPT for key in keys}
    # BX-R2: the places are the prepared document's own `native_occurrences`, as pipeline.py
    # reads them, not hand-built ones.
    return line_notes.plan_notes(
        notes,
        {key: item_cores[key] for key in keys},
        pl._note_item_maps(prepared)[1],
        prepared.native_occurrences,
        meaning_gate=pl._meaning_gate(result, item_cores),
    )


def test_b_a_meaning_with_room_prints_and_takes_no_note(real):
    _p, _ic, result, *_ = real
    assert _drawn(result, PRINTS) == "Fecha de inicio (desde cuándo trabaja):"
    plan = _plan(real, PRINTS)
    assert plan.counts["meaning_printed"] == 1 and plan.counts["meaning_noted"] == 0
    assert plan.places == ()


def test_a_a_meaning_with_no_room_is_dropped_the_name_kept_and_the_line_noted(real):
    _p, _ic, result, *_ = real
    drawn = _drawn(result, NO_ROOM)
    assert drawn == "Si no trabaja" and "significado" not in drawn  # not reverted to source
    plan = _plan(real, NO_ROOM)
    assert plan.counts["meaning_noted"] == 1 and plan.counts["meaning_printed"] == 0
    assert len(plan.places) == 1


def test_h_a_digit_only_span_has_no_meaning_to_print_and_is_noted(real):
    _p, _ic, result, *_ = real
    assert result.meaning_forms[DIGITS] is None
    assert _drawn(result, DIGITS) == "Edad y educación"
    plan = _plan(real, DIGITS)
    assert plan.counts["meaning_noted"] == 1 and len(plan.places) == 1


def test_g_a_paragraph_meaning_printed_on_a_later_line_needs_no_note(real):
    _p, item_cores, result, later, *_ = real
    first, *rest = (_drawn(result, core) for core in item_cores[later])
    assert "sentido" not in first and any("sentido" in line for line in rest)
    plan = _plan(real, later)
    assert plan.counts["meaning_printed"] == 1 and plan.counts["meaning_noted"] == 0
    assert plan.places == ()


def test_f_a_paragraph_whose_meaning_cannot_fit_drops_it_and_is_noted_once_per_page(real):
    prepared, item_cores, result, _later, dropped, _paragraph = real
    assert not any("significado" in _drawn(result, core) for core in item_cores[dropped])
    plan = _plan(real, dropped)
    assert plan.counts["meaning_noted"] == 1 and len(plan.places) == 1
    # the one note sits on the paragraph's FIRST line, at that line's own real place
    first = item_cores[dropped][0]
    first_places = [o for o in prepared.native_occurrences if o.core == first]
    assert len(first_places) == 1
    assert plan.places[0].bbox == tuple(float(v) for v in first_places[0].bbox)
    assert plan.places[0].original_page == first_places[0].original_page


def test_ac58_no_matched_mark_reaches_the_placed_text_layer(real):
    _p, _ic, result, *_ = real
    with pymupdf.open(result.pdf) as doc:
        text = "\n".join(page.get_text() for page in doc)
    assert "(=" not in text and "significado significado" not in text
    assert "Fecha de inicio (desde cuándo trabaja):" in text.replace("\n", " ")
    assert result.pdf.is_file()
