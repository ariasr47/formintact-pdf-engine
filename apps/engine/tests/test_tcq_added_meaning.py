"""E2 / E2-R (AC 58, engine part): the added-meaning strip step.

The pure functions are tested directly. The loop tests (PLAN-R3 E2-R tests 1, 2, 3, 5, 6) run
`place_prepared_document` with the library stubbed: `run_strip` and `_run_retypeset_native` are
fakes that read the mapping the engine wrote and refuse or accept it. No PDF is opened, placed
or rasterised (this PC blue-screens under load). The text layer of a really placed fixture is
the closer's check (PLAN-R3 section 6, BX items 1 to 4); here the mapping file, which is what the
library draws, stands in for it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pdf_translate import RetypesetResult, StripResult

from pdft_engine import added_meaning as am
from pdft_engine import field_overlap, fit_budget, skill_placement
from pdft_engine.masking import MaskEntry, MaskResult, unmask

ALWAYS = lambda _t: True  # noqa: E731
NEVER = lambda _t: False  # noqa: E731
FACE = Path(__file__).parents[1] / "pdft_engine" / "assets" / "fonts" / "NotoSansJP-Regular.ttf"


def test_fitting_mark_becomes_plain_parentheses_with_or_without_space():
    assert am.strip("IRS (= Servicio de Impuestos) y SSN (=número)", ALWAYS).text == (
        "IRS (Servicio de Impuestos) y SSN (número)"
    )


def test_non_fitting_mark_drops_the_span_and_keeps_the_name():
    out = am.strip("Servicio (= Internal Revenue Service), formulario", NEVER)
    assert out.text == "Servicio, formulario" and not out.kept and out.spans == 1


def test_fit_is_measured_on_the_plain_parentheses_candidate():
    seen = []

    def fits(candidate):
        seen.append(candidate)
        return False

    am.strip("A (= b)", fits)
    assert seen == ["A (b)"]


def test_digit_meaning_is_always_dropped_even_where_it_fits():
    out = am.strip("Formulario (= Form 1040) y IRS (= agencia)", ALWAYS)
    assert out.text == "Formulario y IRS (agencia)"
    assert "1040" not in out.text


def test_unmeasurable_room_drops():
    assert am.strip("A (= b)", None).text == "A"


def test_no_matched_mark_survives_and_unmatched_is_counted_and_printed():
    out = am.strip("A (= b (c) d) e (= abierto", ALWAYS)
    assert out.text == "A (= b (c) d) e (= abierto" and out.spans == 0 and out.mark_form == 2
    mixed = am.strip("X (= y) Z (= w (v)", ALWAYS)
    assert mixed.text == "X (y) Z (= w (v)" and mixed.mark_form == 1
    assert not am.ADDED_MEANING_RE.search(mixed.text)


def test_text_without_a_mark_is_the_same_object_and_the_fit_test_is_never_called():
    def boom(_t):
        raise AssertionError("fit measured for a line with no mark")

    for text in ("Total (suma) 5 (a)", "Sin marcas", "", "a = b (c)"):
        out = am.strip(text, boom)
        assert out.text is text and out.spans == 0 and out.mark_form == 0
        settled, foreign, protected = am.settle_tokens(text, {"«aa»": MaskEntry("1040", "number")})
        assert settled is text and foreign == protected == 0


def test_a_document_without_a_mark_is_untouched_and_adds_no_round(monkeypatch):
    """The strict no-op: the step returns an empty fallback and touches nothing."""
    translations = {"A": "Uno «aa»", "B": "Dos"}
    merges = {0: {"html": "Tres cuatro"}}
    before = (dict(translations), json.dumps(merges))

    def boom(**_kwargs):
        raise AssertionError("a room was measured for a document with no mark")

    monkeypatch.setattr(fit_budget, "line_rooms", boom)

    group = skill_placement.ParagraphGroup(
        subset_page=0, cores=("C", "D"), lines=("C", "D"), bold=False, italic=False,
        masked=MaskResult("C D", {}, False),
    )
    fallback = skill_placement._strip_added_meanings(
        translations=translations, kept_source=set(), markup_cores=set(), bold_cores=set(),
        paragraphs=[group], para_text={0: ("Tres cuatro", None)}, active_merges=merges,
        field_rows=[], page_pdf=Path("unused.pdf"), right_cores=[], font=FACE,
        settled=(0, 0),
    )
    assert (dict(translations), json.dumps(merges)) == before
    assert not fallback.lines and not fallback.groups


# --- E-2, pure (PLAN-R3 E2-R test 4) ---------------------------------------------------------


def test_e2_a_source_token_inside_a_meaning_prints_in_plain_parentheses():
    table = {"«aa»": MaskEntry("1040", "number")}
    text, foreign, protected = am.settle_tokens("Formulario (= del IRS «aa»)", table)
    assert (foreign, protected) == (0, 1)
    final = am.strip(unmask(text, table), NEVER).text
    assert final == "Formulario 1040"


def test_f2_a_protected_span_prints_only_its_own_tokens_never_an_unchecked_digit():
    """Review F-2: the API's digits and char_budget checks never see inside a span, so a
    span that holds the line's own token prints that token alone (SPEC 2.5)."""
    table = {"«aa»": MaskEntry("1040", "number")}
    text, foreign, protected = am.settle_tokens(
        "Formulario (= del IRS «aa» de 2024, «zz»), y (= otro)", table
    )
    assert (foreign, protected) == (1, 1)
    assert text == "Formulario «aa», y (= otro)"
    assert am.strip(unmask(text, table), ALWAYS).text == "Formulario 1040, y (otro)"
    glued, _f, _p = am.settle_tokens("X(= de «aa» y «aa») fin", table)
    assert glued == "X «aa» «aa» fin"


def test_e3_a_foreign_token_inside_a_meaning_is_removed_and_outside_is_left():
    table = {"«aa»": MaskEntry("1040", "number")}
    text, foreign, protected = am.settle_tokens("F «aa» (= agencia «zz») y «zy»", table)
    assert (foreign, protected) == (1, 0)
    assert "«zz»" not in text and "«zy»" in text and "(= agencia" in text


# --- the loop, with the library stubbed ---------------------------------------------------------


class _Library:
    """A fake `_run_retypeset_native`: `refuse(translations, merges)` returns the overflow
    refusals for one round (empty: the round is drawn). Every round's input is recorded."""

    def __init__(self, refuse):
        self.refuse = refuse
        self.rounds: list[dict] = []

    def __call__(self, *, mapping, out, unique_scale_path, **_kwargs):
        payload = json.loads(Path(mapping).read_text(encoding="utf-8"))
        self.rounds.append(payload)
        refused = self.refuse(payload["translations"], payload.get("merges", []))
        if refused:
            raise skill_placement.PlacementFailure(
                reason="PlacementError",
                refusals={"overflow": tuple({"core": c, "scale": s} for c, s in refused)},
                details={},
            )
        Path(unique_scale_path).write_text(
            json.dumps({"schema": 1, "version": "89", "runs": []}), encoding="utf-8"
        )
        Path(out).write_bytes(b"%PDF-stub")
        return RetypesetResult(output=str(out), scale_report_path=str(unique_scale_path))


def _row(core: str, y: float) -> dict:
    return {"page": 0, "core": core, "text": core, "bbox": [10, y - 10, 60, y + 2],
            "origin": [10, y], "size": 10}


def _place(
    monkeypatch, tmp_path, *, refuse, lines=(), answers=None, group=None, pair=None, tables=None,
    fit=ALWAYS,
):
    """Place a synthetic document of `lines` (and one paragraph `group`) with the library
    stubbed. Every room measures 1000 pt and `line_fit` says every line fits, so a meaning
    is kept and only the library's refusal can take it away (the E-1 case). `pair` names two
    of `lines` as a two-line bold heading (review F-1); its re-split moves one word down.
    `tables` gives a line its mask: {core: (masked_text, table)}; answers are keyed by the
    masked text, as `translate` is asked."""
    font = FACE
    if pair:
        font = {"regular": FACE, "bold": FACE}
        monkeypatch.setattr(
            skill_placement, "_heading_pairs",
            lambda rows, *_a: [tuple(next(r for r in rows if r["core"] == c) for c in pair)],
        )

        def split(first, second, **_kw):
            words, cut = f"{first} {second}".split(), len(first.split()) - 1
            return (" ".join(words[:cut]), " ".join(words[cut:])) if cut >= 1 else None

        monkeypatch.setattr(skill_placement, "_heading_split", split)
    monkeypatch.setattr(
        skill_placement, "run_strip", lambda _src, out, **_kw: StripResult(output=str(out))
    )
    library = _Library(refuse)
    monkeypatch.setattr(skill_placement, "_run_retypeset_native", library)
    monkeypatch.setattr(field_overlap, "covering_cores", lambda *_a, **_k: (set(), 0))
    monkeypatch.setattr(
        field_overlap, "covering", lambda *_a, **_k: field_overlap.Cover(set(), 0, frozenset())
    )
    monkeypatch.setattr(fit_budget, "line_rooms", lambda **kw: [1000.0] * len(kw["rows"]))
    monkeypatch.setattr(am, "line_fit", lambda **_kw: fit)
    cores = list(lines) + (list(group) if group else [])
    rows = [_row(core, 100 + 20 * i) for i, core in enumerate(cores)]
    segments = tmp_path / "segments.json"
    segments.write_text(json.dumps({"segments": rows}), encoding="utf-8")
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-unused")
    masked = {core: MaskResult(core, {}, False) for core in lines}
    for core, (masked_text, table) in (tables or {}).items():
        masked[core] = MaskResult(masked_text, table, False)
    paragraphs = ()
    if group:
        paragraphs = (skill_placement.ParagraphGroup(
            subset_page=0, cores=tuple(group), lines=tuple(group), bold=False, italic=False,
            masked=MaskResult(" ".join(group), {}, False),
        ),)
    prepared = skill_placement.DocumentTranslationPreparation(
        source_pdf=source, workdir=tmp_path, cores=tuple(cores),
        core_pages=tuple((core, frozenset({0})) for core in cores), identifiers=frozenset(),
        widget_cores=(), widget_texts=(), masked=tuple(masked.items()),
        masked_texts=tuple(m.masked_text for m in masked.values())
        + ((" ".join(group),) if group else ()),
        segments_path=segments, paragraphs=paragraphs,
    )
    result = skill_placement.place_prepared_document(
        prepared=prepared, translate=lambda _texts: dict(answers or {}), lang="es", font=font,
    )
    return result, library


def _outcome(result, core):
    return next(o for o in result.outcomes if o.core == core)


def test_e1_a_refused_line_that_kept_its_meaning_is_placed_again_without_it(
    monkeypatch, tmp_path
):
    result, library = _place(
        monkeypatch, tmp_path, lines=("Name",),
        answers={"Name": "Nombre (= un sentido largo)"},
        refuse=lambda t, _m: [("Name", 0.5)] if "(" in t["Name"] else [],
    )
    assert [r["translations"]["Name"] for r in library.rounds] == [
        "Nombre (un sentido largo)", "Nombre",
    ]
    assert _outcome(result, "Name").translation == "Nombre"
    assert _outcome(result, "Name").outcome in {"placed", "shrunk"}
    assert "Name" not in result.retention_kinds


def test_e1_a_refused_paragraph_keeps_its_merge_without_the_meaning(monkeypatch, tmp_path):
    item = "Line one Line two"
    result, library = _place(
        monkeypatch, tmp_path, group=("Line one", "Line two"),
        answers={item: "Primera línea (= un sentido largo) y segunda"},
        refuse=lambda _t, m: [("Line one", 0.5)] if any("(" in x["html"] for x in m) else [],
    )
    assert len(library.rounds) == 2
    assert [len(r.get("merges", [])) for r in library.rounds] == [1, 1]
    assert "sentido" in library.rounds[0]["merges"][0]["html"]
    assert "sentido" not in library.rounds[1]["merges"][0]["html"]
    for core in ("Line one", "Line two"):
        assert _outcome(result, core).outcome in {"placed", "shrunk"}
        assert core not in result.retention_kinds


def test_e1_bound_a_line_refused_without_its_meaning_drops_once_then_takes_the_ladder(
    monkeypatch, tmp_path
):
    result, library = _place(
        monkeypatch, tmp_path, lines=("Name", "Other"),
        answers={"Name": "Nombre (= un sentido largo)", "Other": "Otro"},
        refuse=lambda t, _m: [("Name", 0.5)] if t["Name"] != "Name" else [],
    )
    assert [r["translations"]["Name"] for r in library.rounds] == [
        "Nombre (un sentido largo)", "Nombre", "Name",
    ]
    assert result.retention_kinds.get("Name") == "overflow_below_floor"
    assert _outcome(result, "Other").translation == "Otro"
    assert _outcome(result, "Other").outcome == "placed"
    assert result.passes == 3 <= skill_placement.max_passes(2) + 1


def test_e3_a_foreign_token_inside_a_meaning_does_not_send_the_line_back(monkeypatch, tmp_path):
    result, library = _place(
        monkeypatch, tmp_path, lines=("Name",),
        answers={"Name": "Nombre (= agencia «zz»)"},
        refuse=lambda _t, _m: [],
    )
    assert _outcome(result, "Name").outcome != "masking_incomplete"
    assert all("«zz»" not in r["translations"]["Name"] for r in library.rounds)


def test_f4_a_neighbours_token_inside_a_meaning_is_foreign_never_moved(monkeypatch, tmp_path):
    """Review F-4: line B's reply holds line A's token inside `(= … )`. Each answer is
    settled with its own line's table before the moved-token pass, so the token is foreign
    to B and removed; it is never counted as moved and protected in B. A's figure prints
    only in A, and B's text holds no A figure."""
    a, b = "Form 1040", "of the IRS"
    result, library = _place(
        monkeypatch, tmp_path, lines=(a, b),
        tables={a: ("Form «aa»", {"«aa»": MaskEntry("1040", "number")})},
        answers={"Form «aa»": "Formulario", b: "del IRS (= formulario «aa»)"},
        refuse=lambda _t, _m: [],
    )
    assert library.rounds
    for drawn in library.rounds:
        assert "1040" not in drawn["translations"].get(b, "")
        assert "«" not in drawn["translations"].get(b, "")
        assert drawn["translations"].get(a, a) == a
    assert "1040" not in _outcome(result, b).translation
    assert _outcome(result, b).translation == "del IRS (formulario)"
    assert _outcome(result, a).translation == a


def test_e5r_the_strip_is_wired_no_matched_mark_reaches_the_library(monkeypatch, tmp_path):
    item = "Line one Line two"
    result, library = _place(
        monkeypatch, tmp_path, lines=("Name",), group=("Line one", "Line two"),
        answers={"Name": "Nombre (= sentido)", item: "Primera (=otro) segunda"},
        refuse=lambda _t, _m: [],
    )
    drawn = library.rounds[-1]
    texts = list(drawn["translations"].values()) + [m["html"] for m in drawn.get("merges", [])]
    assert texts and not any(am.ADDED_MEANING_RE.search(text) for text in texts)
    assert not any("(=" in o.translation for o in result.outcomes)


def test_f1_a_heading_pair_resplit_with_a_kept_meaning_ends_with_each_word_once(
    monkeypatch, tmp_path
):
    """Review F-1: line A of a bold heading pair is refused; line B kept a meaning. The
    re-split takes B's text without its meaning, so a later drop cannot duplicate or lose
    a word, and the heading is not sent back to its source."""
    result, library = _place(
        monkeypatch, tmp_path, lines=("Head one", "Head two"), pair=("Head one", "Head two"),
        answers={"Head one": "Sección uno", "Head two": "Título (= un sentido)"},
        refuse=lambda t, _m: (
            [("Head one", 0.5)] if t["Head one"] == "Sección uno"
            else [("Head two", 0.5)] if "(" in t["Head two"] else []
        ),
    )
    drawn = library.rounds[-1]["translations"]
    assert f"{drawn['Head one']} {drawn['Head two']}".split() == ["Sección", "uno", "Título"]
    for core in ("Head one", "Head two"):
        assert core not in result.retention_kinds
    assert result.passes <= 3


def test_f3_a_paragraph_whose_merge_went_by_accept_can_still_drop_its_meaning(
    monkeypatch, tmp_path
):
    """Review F-3: a shrink within the floor (`accept`) deletes the merge while the pieces
    keep the meaning. A piece refused later drops the meaning and is placed again; the
    paragraph is not sent back to its source."""
    item = "Line one Line two"
    group = ("Line one", "Line two")

    def refuse(t, merges):
        if merges:
            return [("Line one", 0.8)] if any("(" in m["html"] for m in merges) else []
        return [(core, 0.5) for core in group if "(" in t[core]]

    result, library = _place(
        monkeypatch, tmp_path, group=group,
        answers={item: "Primera línea (= un sentido largo) y segunda"}, refuse=refuse,
    )
    drawn = library.rounds[-1]["translations"]
    assert " ".join(drawn[c] for c in group) == "Primera línea y segunda"
    for core in group:
        assert core not in result.retention_kinds
        assert _outcome(result, core).outcome in {"placed", "shrunk"}
    assert result.passes == 3


@pytest.mark.parametrize("answer", ["Nombre", "Nombre (sin marca)"])
def test_no_mark_document_takes_the_same_rounds_and_inputs(monkeypatch, tmp_path, answer):
    result, library = _place(
        monkeypatch, tmp_path, lines=("Name",), answers={"Name": answer},
        refuse=lambda t, _m: [("Name", 0.5)] if t["Name"] != "Name" else [],
    )
    assert [r["translations"]["Name"] for r in library.rounds] == [answer, "Name"]
    assert result.retention_kinds.get("Name") == "overflow_below_floor"
