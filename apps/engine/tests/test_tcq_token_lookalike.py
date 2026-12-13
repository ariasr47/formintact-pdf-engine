"""AC 67 (engine): text that only looks like a mask token. A source line holding `«et»`
must round-trip unchanged; a reply's never-issued `«ou»` is text, never a foreign token.
`place_prepared_document` runs with the library stubbed (no PDF is opened or drawn)."""

from __future__ import annotations

from pdft_engine.masking import MaskEntry, SlotCounter, mask_block
from tests.test_tcq_added_meaning import _outcome, _place


def test_a_source_line_holding_an_issued_token_places_and_prints_it_unchanged(
    monkeypatch, tmp_path
):
    counter = SlotCounter()
    first = "Form 1040"
    other = mask_block(first, [], counter)          # issues «aa»
    line = "Firma «aa» aquí"
    masked = mask_block(line, [], counter)
    (token,) = masked.table
    assert token != "«aa»" and masked.table[token].original_text == "«aa»"
    result, library = _place(
        monkeypatch, tmp_path, lines=(first, line),
        tables={first: (other.masked_text, other.table), line: (masked.masked_text, masked.table)},
        answers={
            other.masked_text: "Formulario «aa»",
            masked.masked_text: masked.masked_text.replace("Firma", "Sign").replace(
                "aquí", "here"),
        },
        refuse=lambda _t, _m: [],
    )
    assert _outcome(result, line).outcome != "masking_incomplete"
    assert _outcome(result, line).translation == "Sign «aa» here"
    assert _outcome(result, first).translation == "Formulario 1040"


def test_i1_a_moved_pair_never_reads_a_literal_as_the_other_lines_token(monkeypatch, tmp_path):
    """BUILD-REVIEW-29 I-1: line 1's literal `«ab»` is hidden as `«aa»`; line 2 holds the
    figure `12` as `«ab»`. The model moves the tokens across the two lines. The merged table
    would unmask `«aa»` to `«ab»` and then to `12`: refused, so each line keeps its own table
    (and its source), and the literal and the figure print once each."""
    one, two = "Write «ab» and", "12 in the box"
    table_one = {"«aa»": MaskEntry("«ab»", "glossary")}
    table_two = {"«ab»": MaskEntry("12", "number")}
    result, _library = _place(
        monkeypatch, tmp_path, lines=(one, two),
        tables={one: ("Write «aa» and", table_one), two: ("«ab» in the box", table_two)},
        answers={"Write «aa» and": "Escriba «ab» y", "«ab» in the box": "«aa» en la casilla"},
        refuse=lambda _t, _m: [],
    )
    printed = " ".join(_outcome(result, core).translation for core in (one, two))
    assert printed.count("«ab»") == 1 and printed.count("12") == 1


def test_a_reply_lookalike_that_was_never_issued_prints_as_text(monkeypatch, tmp_path):
    line = "Name"
    result, library = _place(
        monkeypatch, tmp_path, lines=(line,), answers={line: "Nom «ou» ici"},
        refuse=lambda _t, _m: [],
    )
    assert _outcome(result, line).outcome != "left_in_original"
    assert _outcome(result, line).outcome != "masking_incomplete"
    assert _outcome(result, line).translation == "Nom «ou» ici"
