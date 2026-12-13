"""E3-Z13 (AC 63 cases (a) to (i), AC 54, AC 58's gate pin): a `kept_as_original` line whose
reply added a meaning gets the note only when its final drawn text holds none of the meanings.

Each case runs `place_prepared_document` with the library stubbed (as `test_tcq_added_meaning`
does; no PDF is opened or rasterised), then the pipeline's gate and `plan_notes`. Target `es`;
the note word is test-only (the plan carries the kind, never a word).
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from pdft_engine import added_meaning as am
from pdft_engine import line_notes, skill_placement
from pdft_engine import pipeline as pl
from pdft_engine.masking import MaskEntry
from tests.test_tcq_added_meaning import ALWAYS, NEVER, _outcome, _place

KEPT = "kept_as_original"
NO_REFUSAL = lambda _t, _m: []  # noqa: E731


def occ(core, page, ordinal):
    bbox = (50.0, 100.0, 150.0, 112.0)
    return SimpleNamespace(
        core=core, original_page=page, subset_page=page - 1, page_segment_ordinal=ordinal,
        bbox=bbox, origin=(bbox[0], bbox[3]), source_size=10.0,
    )


def _plan(result, item_cores, occurrences, notes=None, help_texts=()):
    notes = notes if notes is not None else {text: KEPT for text in item_cores}
    return line_notes.plan_notes(
        notes, item_cores, set(help_texts), occurrences,
        meaning_gate=pl._meaning_gate(result, item_cores),
    )


def _capture_prepared(monkeypatch, tagged=None):
    """Record the preparation `place_prepared_document` is given (and add `tagged` lines to it),
    so a case joins its notes through `pipeline._note_item_maps` as the pipeline does (M-1)."""
    seen = []
    real = skill_placement.place_prepared_document

    def wrapper(*, prepared, **kwargs):
        if tagged:
            prepared = dataclasses.replace(prepared, tagged_lines=tuple(tagged.items()))
        seen.append(prepared)
        return real(prepared=prepared, **kwargs)

    monkeypatch.setattr(skill_placement, "place_prepared_document", wrapper)
    return seen


def _line_case(monkeypatch, tmp_path, answer, *, core="Name", fit=ALWAYS, refuse=NO_REFUSAL,
               pages=(1,), tables=None, tagged=None):
    seen = _capture_prepared(monkeypatch, tagged)
    sent = (tagged or {}).get(core) or (tables or {}).get(core, (core,))[0]
    result, _library = _place(
        monkeypatch, tmp_path, lines=(core,), answers={sent: answer}, refuse=refuse, fit=fit,
        tables=tables,
    )
    item_cores, _help = pl._note_item_maps(seen[0])
    assert item_cores == {sent: (core,)}
    plan = _plan(result, item_cores, [occ(core, page, 0) for page in pages])
    return result, plan


def _noted(plan, places):
    assert plan.counts["meaning_noted"] == 1 and plan.counts["meaning_printed"] == 0
    assert len(plan.places) == places
    assert plan.counts["noted_lines"] == 1


def _printed(plan):
    assert plan.counts["meaning_printed"] == 1 and plan.counts["meaning_noted"] == 0
    assert plan.places == () and plan.counts["places"] == 0
    assert plan.counts["noted_lines"] == 1


def test_a_no_room_the_meaning_is_dropped_and_every_place_takes_the_note(monkeypatch, tmp_path):
    result, plan = _line_case(
        monkeypatch, tmp_path, "Nombre (= un sentido)", fit=NEVER, pages=(1, 2)
    )
    assert _outcome(result, "Name").translation == "Nombre"
    _noted(plan, places=2)


def test_b_room_the_meaning_prints_and_no_place_takes_a_note(monkeypatch, tmp_path):
    result, plan = _line_case(monkeypatch, tmp_path, "Nombre (= un sentido)")
    assert _outcome(result, "Name").translation == "Nombre (un sentido)"
    _printed(plan)


def test_c_printed_at_two_places_neither_takes_a_note(monkeypatch, tmp_path):
    _result, plan = _line_case(monkeypatch, tmp_path, "Nombre (= un sentido)", pages=(1, 2))
    _printed(plan)


def test_d_a_meaning_the_retry_drops_takes_the_note(monkeypatch, tmp_path):
    result, plan = _line_case(
        monkeypatch, tmp_path, "Nombre (= un sentido largo)",
        refuse=lambda t, _m: [("Name", 0.5)] if "(" in t["Name"] else [],
    )
    assert _outcome(result, "Name").translation == "Nombre"
    _noted(plan, places=1)


def test_e_a_heading_pair_resplit_without_its_meanings_takes_the_note(monkeypatch, tmp_path):
    result, _library = _place(
        monkeypatch, tmp_path, lines=("Head one", "Head two"), pair=("Head one", "Head two"),
        answers={"Head one": "Sección uno", "Head two": "Título (= un sentido)"},
        refuse=lambda t, _m: (
            [("Head one", 0.5)] if t["Head one"] == "Sección uno"
            else [("Head two", 0.5)] if "(" in t["Head two"] else []
        ),
    )
    assert "sentido" not in _outcome(result, "Head two").translation
    plan = _plan(
        result, {"Head two": ("Head two",)}, [occ("Head two", 1, 0), occ("Head two", 2, 0)]
    )
    _noted(plan, places=2)


def test_f_a_paragraph_group_decision_that_drops_its_meaning_takes_one_note_per_page(
    monkeypatch, tmp_path
):
    group = ("Line one", "Line two")
    item = "Line one Line two"
    long_meaning = " ".join(["significado"] * 120)
    result, _library = _place(
        monkeypatch, tmp_path, group=group,
        answers={item: f"Primera línea y segunda (= {long_meaning})"}, refuse=NO_REFUSAL,
    )
    assert "significado" not in " ".join(_outcome(result, c).translation for c in group)
    plan = _plan(
        result, {item: group},
        [occ("Line one", 1, 0), occ("Line two", 1, 1), occ("Line one", 2, 0)],
    )
    _noted(plan, places=2)


def test_g_a_paragraph_meaning_that_prints_on_a_later_line_needs_no_note(monkeypatch, tmp_path):
    group = ("Line one", "Line two")
    item = "Line one Line two"
    result, _library = _place(
        monkeypatch, tmp_path, group=group,
        answers={item: "Primera línea y segunda (= un sentido)"}, refuse=NO_REFUSAL,
    )
    first, second = (_outcome(result, c).translation for c in group)
    assert "sentido" not in first and "sentido" in second
    plan = _plan(
        result, {item: group},
        [occ("Line one", 1, 0), occ("Line two", 1, 1), occ("Line one", 2, 0)],
    )
    _printed(plan)


def test_h_an_added_span_holding_only_a_digit_run_has_no_meaning_to_print(monkeypatch, tmp_path):
    result, plan = _line_case(monkeypatch, tmp_path, "Formulario (= Form 1040)")
    assert result.meaning_forms == {"Name": None}
    assert _outcome(result, "Name").translation == "Formulario"
    _noted(plan, places=1)


def test_i_a_source_that_already_shows_the_words_still_notes_a_dropped_span(
    monkeypatch, tmp_path
):
    core = "IRS (Internal Revenue Service)"
    result, plan = _line_case(
        monkeypatch, tmp_path, "IRS (Internal Revenue Service) (= Internal Revenue Service)",
        core=core, fit=NEVER,
    )
    assert _outcome(result, core).translation == core
    _noted(plan, places=1)


def test_j_a_source_holding_a_span_plus_an_added_digit_span_is_noted_with_room(
    monkeypatch, tmp_path
):
    core = "Name (= b)"
    result, plan = _line_case(monkeypatch, tmp_path, "Nombre (= b) (= 12 c)", core=core)
    assert result.meaning_forms == {core: None}
    _noted(plan, places=1)


def test_k_the_comparison_folds_white_space_and_removed_bold_tags():
    assert am.same_drawn_text("Nombre\u00a0(un sentido)", "Nombre (un sentido)")
    assert am.same_drawn_text("Nombre (un\tsentido)", "Nombre (un sentido)")
    assert am.same_drawn_text(" primera (un sentido) segunda", "primera (un sentido)  segunda")
    # a paragraph whose first piece is empty joins with a leading space
    assert am.same_drawn_text(" ".join(["", "Primera (un sentido)"]), "Primera (un sentido)")
    # a bold tag removed from the end leaves a trailing space
    assert am.same_drawn_text("<b>Sección</b> ", "Sección")
    assert not am.same_drawn_text("Sección", "Sección (un sentido)")


def test_l_the_two_counts_leave_help_text_and_unplaced_where_they_were():
    notes = {"printed": KEPT, "help": KEPT, "lost": KEPT, "plain": "figures_mismatch"}
    item_cores = {t: (t,) for t in notes}
    out = line_notes.plan_notes(
        notes, item_cores, {"help"}, [occ("printed", 1, 0), occ("plain", 1, 1)],
        meaning_gate={"printed": True, "help": True, "lost": True},
    )
    assert out.counts["help_text"] == 1 and out.counts["unplaced"] == 1
    assert out.counts["meaning_printed"] == 1 and out.counts["meaning_noted"] == 0
    assert out.counts["noted_lines"] == 4 and out.counts["places"] == 1
    # the keyword's default keeps today's counts and log line
    plain = line_notes.plan_notes(notes, item_cores, {"help"}, [occ("printed", 1, 0)])
    assert "meaning_printed" not in plain.counts
    assert "meaning_" not in line_notes.log_line(plain)


def test_m_the_pipeline_plans_notes_with_the_gate_and_the_request_text_is_paired():
    calls = [
        node for node in ast.walk(ast.parse(inspect.getsource(pl)))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "plan_notes"
    ]
    assert calls, "pipeline no longer plans notes"
    for call in calls:
        gate = [kw.value for kw in call.keywords if kw.arg == "meaning_gate"]
        assert len(gate) == 1
        # a call to `_meaning_gate`, not None, `{}` or a name bound elsewhere (BUILD-REVIEW-27 M-1)
        assert isinstance(gate[0], ast.Call) and getattr(gate[0].func, "id", "") == "_meaning_gate"
    # AC 58 (conductor reading, BUILD-REVIEW-27 M-2): the text that asks for `(= meaning)` ships
    # only with the gate. Skipped only when apps/api itself is absent from this tree.
    apps = Path(__file__).parents[2]
    if not (apps / "api").is_dir():
        pytest.skip("apps/api is absent from this checkout")
    api = apps / "api" / "api" / "jobs" / "request_text.py"
    assert api.exists(), "apps/api exists but request_text.py moved: update this pin"
    version = re.search(r'^REQUEST_TEXT_VERSION = "([^"]+)"', api.read_text("utf-8"), re.M)
    assert version and version.group(1) == am.GATE_PAIRED_REQUEST_TEXT


def test_n_the_gate_joins_a_masked_line_through_the_notes_item_key(monkeypatch, tmp_path):
    tables = {"Pay 12": ("Pay \u00abaa\u00bb", {"\u00abaa\u00bb": MaskEntry("12", "number")})}
    kwargs = dict(core="Pay 12", tables=tables)
    result, plan = _line_case(monkeypatch, tmp_path, "Pago \u00abaa\u00bb (= un sentido)", **kwargs)
    assert list(result.meaning_forms) == ["Pay \u00abaa\u00bb"]
    _printed(plan)
    result, plan = _line_case(
        monkeypatch, tmp_path, "Pago \u00abaa\u00bb (= un sentido)", fit=NEVER, **kwargs
    )
    _noted(plan, places=1)


def test_o_the_gate_joins_a_tagged_line_through_the_notes_item_key(monkeypatch, tmp_path):
    tagged = {"Name": "<b>Name</b>"}
    result, plan = _line_case(
        monkeypatch, tmp_path, "<b>Nombre</b> (= un sentido)", tagged=tagged
    )
    assert list(result.meaning_forms) == ["<b>Name</b>"]
    _printed(plan)
    _result, plan = _line_case(
        monkeypatch, tmp_path, "<b>Nombre</b> (= un sentido)", tagged=tagged, fit=NEVER
    )
    _noted(plan, places=1)


def test_p_white_space_before_a_span_or_a_line_break_after_it_still_gates_the_line(
    monkeypatch, tmp_path
):
    # BUILD-REVIEW-27 M-4: the API's second test folds any Unicode white space, so the engine
    # reads the same span and drops it with the white space before it.
    for answer in (
        "Nombre\u00a0(= un sentido)", "Nombre\u3000(= un sentido)", "Nombre (= un sentido)\n",
    ):
        result, plan = _line_case(monkeypatch, tmp_path, answer, fit=NEVER)
        assert am.same_drawn_text(_outcome(result, "Name").translation, "Nombre")
        _noted(plan, places=1)
    result, plan = _line_case(monkeypatch, tmp_path, "Nombre\u00a0(= un sentido)")
    assert _outcome(result, "Name").translation == "Nombre (un sentido)"
    _printed(plan)


def test_q_a_source_span_rewritten_with_the_mark_is_an_added_span_the_engine_gates():
    # The API does not call this line meaning-only (it takes the normal path); the engine
    # still reads "(= b)" as added, so a reply that drops it is never left unrecorded.
    assert am.added_spans("Nombre (= b)", "Name (b)") == ["(= b)"]
    assert am.added_spans("Nombre (= b)", "Name (= b)") == []


def test_r_a_span_holding_the_lines_own_token_is_recorded_as_dropped_and_noted(
    monkeypatch, tmp_path
):
    # BUILD-REVIEW-27 M-3 (AC 9): settle reduces the span to its token, so the strip never
    # sees it; the line is still recorded (None) and takes the note.
    tables = {"Pay 12": ("Pay \u00abaa\u00bb", {"\u00abaa\u00bb": MaskEntry("12", "number")})}
    result, plan = _line_case(
        monkeypatch, tmp_path, "Pago (= vea \u00abaa\u00bb)", core="Pay 12", tables=tables
    )
    assert result.meaning_forms == {"Pay \u00abaa\u00bb": None}
    _noted(plan, places=1)
