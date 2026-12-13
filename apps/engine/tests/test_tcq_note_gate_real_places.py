"""BX-R2 (AC 63): the note gate and note drawing on the engine's own fixture PDFs, with note
places read from `prepared.native_occurrences` exactly as `pipeline.py` reads them, never `occ()`.

`fl150_print.pdf` and `fl150_fillable.pdf` are prepared (target `es`) and placed through the real
library with stand-in replies. Placement and text-layer reading only: nothing is rasterised and no
page image or crop is made (`get_text`, `get_text("words")`, `widgets()`). Note word: test only.

Cases: (a) at every real place, (c) printed at four real places, (d) the E-1 retry drops a kept
meaning (a paragraph item, and a plain line of the fillable form), (e) a heading pair re-split
without its kept meaning (the hand-made `heading_pair_resplit.pdf`, built here by the fixture
generator: no fixture of the engine holds one), (i) the source already shows words in plain
parentheses, the over-3 page flag, the help-text note (the fillable form's own widget-only
lines) and the drawn word.
"""

from __future__ import annotations

import shutil
from collections import Counter

import pymupdf
import pytest

from pdft_engine import line_notes, skill_placement
from pdft_engine import pipeline as pl
from tests.fixtures.generate_fixtures import make_heading_pair_resplit
from tests.support.court_form import court_form

FIXTURES = skill_placement.Path(__file__).parent / "fixtures"
KEPT = "kept_as_original"
LONG = " ".join(["significado"] * 150)
PETITIONER = "PETITIONER:"  # printed on pages 1, 2, 3 and 4
CASE = "CASE NUMBER:"  # printed on pages 1, 2, 3 and 4
SOURCE_PARENS = "gross (before taxes)"
RETRY = "professional/occupational license(s) (specify): vocational training (specify):"
PLAIN_RETRY = "personal"  # fl150_fillable.pdf: a plain line the E-1 retry drops
WORD = "TESTNOTE"


def _place(tmp_path_factory, source, answers_for):
    work = tmp_path_factory.mktemp("tcq-places")
    prepared = skill_placement.prepare_document_translation(
        source_pdf=source, workdir=work / "prep", target_lang="es"
    )
    item_cores, help_texts = pl._note_item_maps(prepared)
    answers = {text: text for text in prepared.masked_texts}
    answers.update(answers_for(item_cores, help_texts))
    # The E-1 retry pops a kept meaning's bare text from the strip step's fallback: watch which
    # paragraph groups it pops, so a retry is attributed to ITS item, not to the document.
    seen: dict = {}
    real_strip = skill_placement._strip_added_meanings

    def spy(**kwargs):
        fallback = real_strip(**kwargs)
        seen["fallback"], seen["kept"] = fallback, set(fallback.groups)
        seen["lines"] = set(fallback.lines)
        return fallback

    skill_placement._strip_added_meanings = spy
    try:
        result = skill_placement.place_prepared_document(
            prepared=prepared,
            translate=lambda _texts: dict(answers),
            lang="es",
            font=skill_placement.resolve_font_roles("es"),
        )
    finally:
        skill_placement._strip_added_meanings = real_strip
    fallback = seen.get("fallback")
    retried = {
        core
        for index in (seen["kept"] - set(fallback.groups) if fallback is not None else ())
        for core in prepared.paragraphs[index].cores
    } | (seen["lines"] - set(fallback.lines) if fallback is not None else set())
    return prepared, item_cores, help_texts, result, retried


def _answers(item_cores, _help_texts):
    for key in (PETITIONER, CASE, SOURCE_PARENS, RETRY):
        assert key in item_cores, f"{key!r} is not an item of the fixture"
    assert len(item_cores[RETRY]) > 1, "the retry paragraph moved: update RETRY"
    return {
        PETITIONER: "DEMANDANTE: (= quien presenta la demanda)",
        CASE: f"NÚMERO DE CASO: (= {LONG})",
        # the source already shows these words in plain parentheses; the reply repeats them
        SOURCE_PARENS: "bruto (before taxes) (= before taxes)",
        # 2.0 times the source length: the strip step finds room, the library then refuses it
        RETRY: RETRY.replace("e", "é") + " " + RETRY + " (= si)",
    }


@pytest.fixture(scope="module")
def printed(tmp_path_factory):
    return _place(tmp_path_factory, court_form("fl150_print.pdf"), _answers)


def _fillable_answers(item_cores, help_texts):
    # Every line is answered at 2.0 times its length with a short meaning: the library's refusals
    # depend on the whole page, and at this length it refuses PLAIN_RETRY's kept meaning.
    answers = {
        key: key.replace("e", "é") + " " + key + " (= si)"
        for key in item_cores
        if key not in help_texts
    }
    answers[CASE] = f"NÚMERO DE CASO: (= {LONG})"
    assert PLAIN_RETRY in answers
    return answers


@pytest.fixture(scope="module")
def fillable(tmp_path_factory):
    return _place(tmp_path_factory, court_form("fl150_fillable.pdf"), _fillable_answers)


PAIR_FIRST = "Notice of Hearing"
PAIR_SECOND = "Date and Place"
# line 1 is about 1.4 times its room (the library refuses it below the floor); line 2 is short
# and carries a meaning that fits at full size at the strip step
PAIR_FIRST_ANSWER = (
    "Aviso de Audiencia Preliminar sobre el Caso Presente Hoy Mismo ya mas aun si"
    " todo sigue igual que ayer"
)
PAIR_SECOND_ANSWER = "Fecha (= el dia)"


def _pair_answers(item_cores, _help_texts):
    assert PAIR_FIRST in item_cores and PAIR_SECOND in item_cores
    return {PAIR_FIRST: PAIR_FIRST_ANSWER, PAIR_SECOND: PAIR_SECOND_ANSWER}


@pytest.fixture(scope="module")
def heading_pair(tmp_path_factory):
    made = tmp_path_factory.mktemp("tcq-pair")
    make_heading_pair_resplit(made)
    return _place(tmp_path_factory, made / "heading_pair_resplit.pdf", _pair_answers)


def _drawn(result, core):
    return next(o.translation for o in result.outcomes if o.core == core)


def _plan(case, notes):
    """The pipeline's own call: places from the prepared document's native occurrences."""
    prepared, item_cores, help_texts, result, _retried = case
    return line_notes.plan_notes(
        notes,
        item_cores,
        help_texts,
        prepared.native_occurrences,
        meaning_gate=pl._meaning_gate(result, item_cores),
    )


def _pages_of(case, key):
    prepared = case[0]
    cores = set(case[1][key])
    return sorted(o.original_page for o in prepared.native_occurrences if o.core in cores)


def test_the_two_lines_are_printed_on_every_page_of_the_fixture(printed):
    assert _pages_of(printed, PETITIONER) == [1, 2, 3, 4]
    assert _pages_of(printed, CASE) == [1, 2, 3, 4]


def test_c_a_meaning_printed_at_four_real_places_takes_no_note_at_any(printed):
    _p, _ic, _h, result, _r = printed
    assert _drawn(result, PETITIONER) == "DEMANDANTE: (quien presenta la demanda)"
    plan = _plan(printed, {PETITIONER: KEPT})
    assert plan.counts["meaning_printed"] == 1 and plan.counts["meaning_noted"] == 0
    assert plan.places == () and plan.counts["places"] == 0 and plan.counts["unplaced"] == 0
    with pymupdf.open(result.pdf) as doc:
        pages = [" ".join(page.get_text().split()) for page in doc]
    assert all("DEMANDANTE: (quien presenta la demanda)" in text for text in pages)


def test_a_a_meaning_with_no_room_takes_a_note_at_every_real_place_one_per_page(printed):
    _p, _ic, _h, result, _r = printed
    assert _drawn(result, CASE) == "NÚMERO DE CASO:"
    plan = _plan(printed, {CASE: KEPT})
    assert plan.counts["meaning_noted"] == 1 and plan.counts["unplaced"] == 0
    assert [(p.original_page, p.number) for p in plan.places] == [(1, 1), (2, 1), (3, 1), (4, 1)]
    assert plan.flagged_pages == frozenset()


def test_d_a_kept_meaning_the_library_refuses_is_retried_dropped_and_noted(printed):
    _prepared, _ic, _h, result, retried = printed
    # the paragraph's own meaning was kept at the strip step and popped by the retry
    assert set(printed[1][RETRY]) <= retried, "the library no longer refuses it: the case moved"
    drawn = " ".join(_drawn(result, core) for core in printed[1][RETRY])
    assert "(si)" not in drawn and "si)" not in drawn
    plan = _plan(printed, {RETRY: KEPT})
    assert plan.counts["meaning_noted"] == 1 and plan.counts["meaning_printed"] == 0
    assert len(plan.places) == len(set(_pages_of(printed, RETRY))) == 1


def test_i_a_source_showing_the_words_still_notes_a_dropped_span(printed):
    _p, _ic, _h, result, _r = printed
    # the added span was dropped for lack of room; the source's own bracketed words stay
    assert _drawn(result, SOURCE_PARENS) == "bruto (before taxes)"
    assert result.meaning_forms[SOURCE_PARENS] == "bruto (before taxes) (before taxes)"
    plan = _plan(printed, {SOURCE_PARENS: KEPT})
    assert plan.counts["meaning_noted"] == 1 and plan.counts["meaning_printed"] == 0
    assert len(plan.places) == len(_pages_of(printed, SOURCE_PARENS)) >= 1


def _page_one_lines(case, count):
    prepared, item_cores, help_texts, *_ = case
    seen = Counter(o.core for o in prepared.native_occurrences)
    keys = []
    for o in sorted(prepared.native_occurrences, key=lambda o: o.page_segment_ordinal):
        if o.original_page != 1 or seen[o.core] != 1:
            continue
        key = next((k for k, cores in item_cores.items() if cores == (o.core,)), None)
        if key and key not in help_texts and key not in keys and "«" not in key:
            keys.append(key)
    assert len(keys) >= count, "page 1 of the fixture holds too few single lines"
    return keys[:count]


def test_a_fourth_note_on_a_real_page_flags_that_page_and_draws_three(printed):
    keys = _page_one_lines(printed, 4)
    kinds = [KEPT, "figures_mismatch", KEPT, "figures_mismatch"]
    plan = _plan(printed, dict(zip(keys, kinds, strict=True)))
    assert [p.number for p in plan.places if p.original_page == 1] == [1, 2, 3]
    assert plan.flagged_pages == frozenset({1})
    assert plan.counts["over_budget"] == 1 and plan.counts["places"] == 3
    # three notes on the page are not over: the page after them is not flagged
    three = _plan(printed, dict(zip(keys[:3], kinds, strict=False)))
    assert three.flagged_pages == frozenset() and three.counts["over_budget"] == 0


def test_a_help_text_note_on_the_fillable_form_is_reported_and_takes_no_place(fillable):
    prepared, item_cores, help_texts, _result, _r = fillable
    assert len(help_texts) >= 1, "the fillable fixture holds no widget-only line"
    help_key = sorted(help_texts)[0]
    keys = _page_one_lines(fillable, 3)
    notes = {help_key: KEPT} | {key: "figures_mismatch" for key in keys}
    plan = _plan(fillable, notes)
    assert plan.counts["help_text"] == 1
    assert plan.counts["places"] == 3 and plan.counts["over_budget"] == 0
    assert plan.flagged_pages == frozenset()
    assert {p.original_page for p in plan.places} == {1}


def _drawn_pdf(case, tmp_path):
    copy = tmp_path / "placed.pdf"
    shutil.copyfile(case[3].pdf, copy)
    return copy


def test_the_drawn_word_reaches_the_text_layer_at_every_real_place(printed, tmp_path, monkeypatch):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", {KEPT: WORD})
    plan = _plan(printed, {CASE: KEPT})
    pdf = _drawn_pdf(printed, tmp_path)
    font = skill_placement.resolve_font_roles("es")["regular"]
    assert line_notes.draw_notes(pdf, plan, font) == frozenset()
    with pymupdf.open(pdf) as doc:
        assert [WORD in page.get_text() for page in doc] == [True, True, True, True]
        assert all(sum(1 for w in page.get_text("words") if w[4] == WORD) == 1 for page in doc)
    with pymupdf.open(printed[3].pdf) as doc:  # the placed file itself is untouched
        assert all(WORD not in page.get_text() for page in doc)


def test_drawing_notes_keeps_every_field_of_the_fillable_form(fillable, tmp_path, monkeypatch):
    monkeypatch.setattr(line_notes, "NOTE_WORDS", {KEPT: WORD})
    plan = _plan(fillable, {CASE: KEPT})
    assert len(plan.places) == 4
    pdf = _drawn_pdf(fillable, tmp_path)
    with pymupdf.open(pdf) as doc:
        before = [sorted(w.field_name for w in page.widgets()) for page in doc]
    assert any(before), "the fillable fixture holds no field"
    failed = line_notes.draw_notes(pdf, plan, skill_placement.resolve_font_roles("es")["regular"])
    with pymupdf.open(pdf) as doc:
        assert [sorted(w.field_name for w in page.widgets()) for page in doc] == before
        for page in doc:
            drawn = WORD in page.get_text()
            assert drawn or (page.number + 1) in failed  # a page with no clear spot is flagged
        assert sum(WORD in page.get_text() for page in doc) >= 1


def test_a_page_the_note_plan_flags_is_reported_through_the_source_text_flag(printed):
    prepared, _ic, _h, result, _r = printed
    keys = _page_one_lines(printed, 4)
    plan = _plan(printed, dict(zip(keys, [KEPT, "figures_mismatch"] * 2, strict=True)))
    assert plan.flagged_pages == frozenset({1})

    def flags(note_flag_pages):
        pages = pl._occurrence_coverage(
            prepared, result, None, note_flag_pages=frozenset(note_flag_pages)
        )
        return {page.page_number: page.page_source_text_flag for page in pages}

    flagged, plain = flags(plan.flagged_pages), flags(())
    assert plain == dict.fromkeys(prepared.selected_original_pages)  # nothing else flags a page
    assert flagged[1] == "page_text_left_in_source_language"
    assert [n for n, flag in flagged.items() if flag] == [1]  # pages 2 to 4 stay unflagged


def test_e_a_heading_pair_resplit_without_its_meaning_takes_the_note_where_it_is_drawn(
    heading_pair, tmp_path, monkeypatch
):
    prepared, item_cores, _h, result, retried = heading_pair
    first, second = item_cores[PAIR_FIRST][0], item_cores[PAIR_SECOND][0]
    # the line that carries the meaning kept it at the strip step, and the pair was then
    # re-split: the retry's own list shows it popped, and the words moved between the lines
    assert second in retried, (
        "case moved: no pair found, the strip step no longer keeps line 2's meaning, "
        "or rebalance no longer pops it"
    )
    assert result.meaning_forms[PAIR_SECOND] == "Fecha (el dia)"
    drawn = [_drawn(result, first), _drawn(result, second)]
    assert drawn != [PAIR_FIRST_ANSWER, "Fecha"], "the pair was not re-split: the case moved"
    assert " ".join(drawn).split() == (PAIR_FIRST_ANSWER + " Fecha").split()
    # the meaning is absent from the final drawn text, on the page layer too
    assert "(el dia)" not in " ".join(drawn) and "el dia" not in " ".join(drawn)
    with pymupdf.open(result.pdf) as doc:
        text = " ".join(doc[0].get_text().split())
        assert "(el dia)" not in text and "el dia" not in text
    plan = _plan(heading_pair, {PAIR_SECOND: KEPT})
    assert plan.counts["meaning_noted"] == 1 and plan.counts["meaning_printed"] == 0
    assert plan.counts["unplaced"] == 0 and plan.flagged_pages == frozenset()
    # the note's place is the line's own source box, and the drawing writes the word there
    (place,) = plan.places
    (source,) = [o for o in prepared.native_occurrences if o.core == second]
    assert (place.original_page, place.number) == (1, 1)
    assert place.bbox == pytest.approx(tuple(source.bbox))
    monkeypatch.setattr(line_notes, "NOTE_WORDS", {KEPT: WORD})
    pdf = _drawn_pdf(heading_pair, tmp_path)
    font = skill_placement.resolve_font_roles("es")["regular"]
    assert line_notes.draw_notes(pdf, plan, font) == frozenset()
    with pymupdf.open(pdf) as doc:
        words = doc[0].get_text("words")
    (marker,) = [w for w in words if w[4] == "1" and w[1] < 700]  # the footer repeats "1"
    (foot_word,) = [w for w in words if w[4] == WORD]
    on_row = [w for w in words if place.bbox[1] <= (w[1] + w[3]) / 2 <= place.bbox[3]]
    row = [w for w in on_row if w is not marker]
    assert row and " ".join(w[4] for w in sorted(row, key=lambda w: w[0])) == drawn[1]
    # Beside the line as drawn. The right side is taken by line 1's longer drawn text (its box
    # overlaps this row), so the drawing falls to the left of the line.
    assert marker[2] < min(w[0] for w in row)
    assert place.bbox[1] <= (marker[1] + marker[3]) / 2 <= place.bbox[3]  # on its row, not line 1's
    assert foot_word[1] > 700 and foot_word[0] < 72  # the word sits in the bottom margin


def test_d_a_plain_line_the_library_refuses_with_its_meaning_is_retried_and_noted(fillable):
    _prepared, item_cores, _h, result, retried = fillable
    assert item_cores[PLAIN_RETRY] == (PLAIN_RETRY,)
    assert PLAIN_RETRY in retried, "the library no longer refuses it: the case moved"
    assert result.meaning_forms[PLAIN_RETRY] == "pérsonal personal (si)"
    assert _drawn(result, PLAIN_RETRY) == "pérsonal personal"
    plan = _plan(fillable, {PLAIN_RETRY: KEPT})
    assert plan.counts["meaning_noted"] == 1 and plan.counts["meaning_printed"] == 0
    assert len(plan.places) == len(_pages_of(fillable, PLAIN_RETRY)) >= 1
