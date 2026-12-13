"""prompt-fit-and-bold: per-item character budgets (SPEC AC 3-6).

The formula and constants are the measured ones (docs/reviews/2026-10-10-fit-experiment.md);
these tests pin them, the faces they were measured on, and the library internals they read.
"""
from __future__ import annotations

import pytest

from pdft_engine import fit_budget, skill_placement

_rt = fit_budget._rt


def test_line_budget_pinned_value() -> None:
    """0.95*100/(0.75*10*0.4747) = 26.68 -> 26"""
    assert fit_budget.line_budget(room=100, size=10, adv=0.4747, floor=0.75) == 26


def test_paragraph_budget_pinned_value() -> None:
    """lines = floor(40/(0.75*12)) = floor(4.44) = 4;
    0.95*0.9*4*300/(0.75*10*0.4747) = 288.18 -> 288"""
    assert fit_budget.paragraph_budget(w=300, h=40, size=10, lead=12, adv=0.4747,
                                       floor=0.75) == 288


def test_marker_pinned_values() -> None:
    """60 < 2*40 -> 60 - (9-4) = 55;  90 >= 80 -> None;  3 - (8-4) = -1 -> None.
    A token counts as written: a three-letter one is 5 characters, so 60 - (9-5) = 56."""
    assert fit_budget.marker(budget=60, source_len=40,
                             token_originals=[("«aa»", "123456789")]) == 55
    assert fit_budget.marker(budget=60, source_len=40,
                             token_originals=[("«bbb»", "123456789")]) == 56
    assert fit_budget.marker(budget=90, source_len=40, token_originals=[]) is None
    # A short label is told a small limit even with room for twice its length ("To", 4).
    assert fit_budget.marker(budget=4, source_len=2, token_originals=[]) == 4
    assert fit_budget.marker(budget=29, source_len=2, token_originals=[]) == 29
    assert fit_budget.marker(budget=30, source_len=2, token_originals=[]) is None
    assert fit_budget.marker(budget=3, source_len=40,
                             token_originals=[("«aa»", "12345678")]) is None


@pytest.mark.parametrize("role", ["regular", "bold"])
def test_advance_was_measured_on_the_shipped_spanish_faces(role) -> None:
    face = skill_placement.resolve_font_roles("es")[role]
    assert fit_budget.face_digest(face) == fit_budget.ADVANCE_FACES["es"][role]


def test_the_pinned_library_internals_still_exist() -> None:
    assert _rt.__name__ == "pdf_translate.retypeset"
    for name in ("unrotated_frame", "_right_limit", "_legacy_field_limit",
                 "_legacy_form_obstacles", "_row_obstacles"):
        assert callable(getattr(_rt, name)), name


def test_a_list_marker_takes_its_floor_scaled_advance_from_the_room() -> None:
    """GATE Z amendment 2, VIS heading "6. The National Vaccine Injury": room 256.75 pt,
    body_dx 14.78 pt, 14 pt bold. 0.95*(256.75-0.75*14.78)/(0.75*14*0.5017) = 44.3 -> 44
    (46 without the marker)."""
    row = {"marker": "6.", "gap": " ", "body_dx": 14.78, "size": 14.0, "bold": True}
    assert fit_budget.marker_dx(row) == 14.78
    assert fit_budget.marker_dx({**row, "marker": ""}) == 0.0
    assert fit_budget.marker_dx({k: v for k, v in row.items() if k != "body_dx"}) > 0
    room = 256.75 - 0.75 * fit_budget.marker_dx(row)
    assert fit_budget.line_budget(room=room, size=14.0, adv=0.5017, floor=0.75) == 44


def _width_ratio(rooms):
    # one unit per character, so a line's ratio is its room over its length
    return lambda line, text: min(1.0, rooms[line] / len(text))


def test_the_heading_split_keeps_every_word_in_order_and_picks_the_widest_tighter_line() -> None:
    first, second = "Programa Nacional de Compensación por Lesiones", "causadas por Vacunas"
    split = skill_placement._heading_split(first, second, ratio=_width_ratio((34, 34)), floor=0.75)
    assert split == ("Programa Nacional de Compensación", "por Lesiones causadas por Vacunas")
    assert " ".join(split).split() == f"{first} {second}".split()


def test_the_heading_split_leaves_the_answers_when_no_boundary_reaches_the_floor() -> None:
    first, second = "Programa Nacional de Compensación por Lesiones", "causadas por Vacunas"
    assert skill_placement._heading_split(
        first, second, ratio=_width_ratio((20, 20)), floor=0.75) is None
    # already the best split: nothing to change
    assert skill_placement._heading_split(
        "Programa Nacional de Compensación", "por Lesiones causadas por Vacunas",
        ratio=_width_ratio((34, 34)), floor=0.75) is None


def test_a_label_before_its_blank_is_budgeted_to_the_field_over_the_blank(tmp_path) -> None:
    """HUD-92900-A (2026-10-25): measured to the line's end, "Borrower Name:" got no [max N],
    and the model wrote "Nombre del prestatario:" where only "Prestatario:" fits."""
    import pymupdf
    from pdf_translate.extract_segments import run_extract

    source = tmp_path / "form.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=500, height=200)
        page.insert_text((40, 60), "Borrower Name: " + "_" * 40, fontname="helv", fontsize=10)
        start = 40 + pymupdf.get_text_length("Borrower Name: ", fontname="helv", fontsize=10)
        field = pymupdf.Widget()
        field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        field.field_name = "name"
        field.rect = pymupdf.Rect(start, 48, start + 200, 62)
        page.add_widget(field)
        document.save(source)
    segments = run_extract(str(source), str(tmp_path)).segments
    row = next(s for s in segments if s["core"] == "Borrower Name:")
    [room] = fit_budget.line_rooms(source_pdf=source, segments=segments, merge_rows=[],
                                   right_cores=set(), rows=[row])
    assert room <= start - row["origin"][0]


def test_a_line_with_a_blank_inside_is_budgeted_to_its_tighter_side(tmp_path) -> None:
    """Texas DL-14A, "Y ___ N" (2026-12-10): told 11, answered in 9, still no room for the
    piece after the blank. The library draws each side of the blank in its own room."""
    import pymupdf
    from pdf_translate.extract_segments import FIELD_MARK

    source = tmp_path / "form.pdf"
    with pymupdf.open() as document:
        document.new_page(width=500, height=200)
        document.save(source)
    mark = FIELD_MARK
    row = {"page": 0, "bbox": [40.0, 50.0, 100.0, 62.0], "origin": [40.0, 60.0],
           "core": f"Sign here {mark} ok", "field_core": f"Sign here {mark} ok",
           "field_gap": [200.0, 440.0]}

    def room_of(r):
        [room] = fit_budget.line_rooms(source_pdf=source, segments=[r], merge_rows=[],
                                       right_cores=set(), rows=[r])
        return room

    # Page 500 wide: the line may run to 468 - 1.5 = 466.5. The head "Sign here" (9 characters)
    # has 200 - 1.5 - 40 = 158.5 of room; the tail "ok" (2) has 466.5 - (440 + 1.5) = 25.
    # Whole-line room at which even growth fits the tighter side: 25 * 11 / 2 = 137.5
    # (the head allows 158.5 * 11 / 9 = 193.7).
    assert room_of(row) == pytest.approx(137.5)
    # The same row with no blank keeps the old whole-line room, 466.5 - 40.
    assert room_of({k: v for k, v in row.items() if k != "field_gap"}) == pytest.approx(426.5)
    # A blank that leaves no room after it (it ends at 470, past 466.5): no per-side limit can
    # be stated, so the whole-line room stays and the line keeps a limit.
    assert room_of({**row, "field_gap": [200.0, 470.0]}) == pytest.approx(426.5)


def test_a_right_anchored_line_with_a_blank_is_told_what_each_side_holds(tmp_path) -> None:
    """Texas DL-14A, "Y ___ N" (2026-12-10): right-anchored, so it skipped the per-side rule,
    was told 11 and answered "Sí ___ No" where one letter fits after the blank; the line
    stayed in English. The library draws a blank line side by side before it looks at the
    anchor, so the limit does too, in whole characters per side."""
    from types import SimpleNamespace

    import pymupdf
    from pdf_translate.extract_segments import FIELD_MARK

    source = tmp_path / "form.pdf"
    with pymupdf.open() as document:
        document.new_page(width=612, height=792)
        document.save(source)
    core = "Y ___ N"
    row = {"page": 0, "bbox": [556.6, 72.8, 585.0, 86.5], "origin": [556.6, 84.0], "size": 8.5,
           "core": core, "field_core": f"Y {FIELD_MARK} N", "field_gap": [565.2, 577.7]}
    result = SimpleNamespace(masked_text="Y «af» N",
                             table={"«af»": SimpleNamespace(original_text=FIELD_MARK)})

    def told(r, right):
        return fit_budget.item_budgets(
            source_pdf=source, segments=[r], item_sources=[("line", core, result)],
            right_cores=right, target_tag="es", floor=0.75)

    # The line may run to its own printed edge, 585. Before the blank: 565.2 - 1.5 - 556.6 =
    # 7.1 pt; after it: 585 - (577.7 + 1.5) = 5.8 pt. One character at the floor takes
    # 0.75 * 8.5 * 0.4747 = 3.03 pt, so each side may grow 0.95 * 5.8 / 3.03 = 1.8 times: one
    # letter each. With the blank's mark (4) and the two spaces beside it: 8, the length of
    # "S «af» N". Anchored right or left, the count is the same.
    assert told(row, {core}) == (8,)
    assert told(row, set()) == (8,)
    # No blank: the right-anchored line keeps its old rule (room to the left margin, no limit).
    plain = {k: v for k, v in row.items() if k not in ("field_gap", "field_core")}
    assert told(plain, {core}) == (None,)


def test_a_line_with_two_blanks_is_told_what_its_tightest_piece_holds(tmp_path) -> None:
    """A line with two blanks is drawn as three pieces at one size (library 89.0.22): the
    limit is what the piece with the least room per character allows, in whole characters."""
    from types import SimpleNamespace

    import pymupdf
    from pdf_translate.extract_segments import FIELD_MARK

    source = tmp_path / "form.pdf"
    with pymupdf.open() as document:
        document.new_page(width=500, height=200)
        document.save(source)
    first, middle, last = "Name of the person applying", "Date of the last renewal given", \
        "Place of issue of the card"
    core = f"{first} {FIELD_MARK} {middle} {FIELD_MARK} {last}"
    row = {"page": 0, "bbox": [40.0, 50.0, 100.0, 62.0], "origin": [40.0, 60.0], "size": 8.5,
           "core": core, "field_core": core, "field_gaps": [[200.0, 220.0], [300.0, 330.0]]}
    result = SimpleNamespace(masked_text=core.replace(FIELD_MARK, "«af»"),
                             table={"«af»": SimpleNamespace(original_text=FIELD_MARK)})

    def told(r):
        return fit_budget.item_budgets(
            source_pdf=source, segments=[r], item_sources=[("line", core, result)],
            right_cores=set(), target_tag="es", floor=0.75)

    # The line may run to 468 - 1.5 = 466.5. Room per character: first 200 - 1.5 - 40 = 158.5
    # over 27 = 5.87; middle (starts at 221.5) 300 - 1.5 - 221.5 = 77 over 30 = 2.567; last
    # (starts at 331.5) 466.5 - 331.5 = 135 over 26 = 5.19. One character at the floor takes
    # 0.75 * 8.5 * 0.4747 = 3.0262 pt, so each piece may grow 0.95 * 2.567 / 3.0262 = 0.8057:
    # floor(27 * .8057) + floor(30 * .8057) + floor(26 * .8057) = 21 + 24 + 20 = 65 characters
    # of words, plus the two marks and four spaces beside them (6) = 71; the item's limit adds
    # 3 for each mark's longer masked token: 77.
    assert told(row) == (77,)
    # Without field_core the line is one piece: floor(0.95 * 426.5 / 3.0262) = 133, plus 6 = 139.
    assert told({k: v for k, v in row.items() if k != "field_core"}) == (139,)


def test_a_line_with_fields_goes_as_pieces_each_with_its_own_limit_and_comes_back_whole(
    tmp_path,
) -> None:
    """Two tick boxes (2026-12-11): no room before the first, so nothing is sent for it; each
    worded piece is an item with its own limit; their answers rebuild the line's answer. A
    wrong limit or a wrong join would leave the line in the source language, or put words
    beside the wrong field, with no error."""
    from types import SimpleNamespace

    import pymupdf
    from pdf_translate.extract_segments import FIELD_MARK

    source = tmp_path / "form.pdf"
    with pymupdf.open() as document:
        document.new_page(width=500, height=200)
        document.save(source)
    core = f"{FIELD_MARK} Owner or {FIELD_MARK} Lessee 2024 {FIELD_MARK} ."
    row = {"page": 0, "bbox": [40.0, 50.0, 400.0, 62.0], "origin": [40.0, 60.0], "size": 8.5,
           "core": core, "field_core": core,
           "field_gaps": [[40.0, 50.0], [100.0, 110.0], [300.0, 390.0]]}
    table = {t: SimpleNamespace(original_text=o) for t, o in
             (("«aa»", FIELD_MARK), ("«ab»", FIELD_MARK), ("«ac»", "2024"), ("«ad»", FIELD_MARK))}
    line = SimpleNamespace(masked_text="«aa» Owner or «ab» Lessee «ac» «ad» .", table=table)
    other = SimpleNamespace(masked_text="Owner or", table={})

    def sent(rows, sources, texts):
        return fit_budget.sent_items(
            texts, source_pdf=source, segments=rows, item_sources=sources,
            right_cores=set(), target_tag="es", floor=0.75)

    # One character at the floor takes 0.75 * 8.5 * 0.4747 = 3.0262 pt. "Owner or" starts at
    # 50 + 1.5 and ends at 100 - 1.5: 47 pt, floor(0.95 * 47 / 3.0262) = 14. "Lessee «ac»"
    # has 300 - 1.5 - 111.5 = 187 pt: 58, and its token stands for 4 characters: 58. The "."
    # holds no letter and is not sent.
    texts, limits = sent([row], [("line", core, line)], (line.masked_text,))
    assert dict(zip(texts, limits, strict=True)) == {"Owner or": 14, "Lessee «ac»": 58}
    # The same words elsewhere (a tooltip, no room of its own) are the same item, once.
    assert sent([row], [("line", core, line), None], (line.masked_text, "Owner or")) == (
        texts, limits)

    prepared = SimpleNamespace(masked=((core, line), ("Owner or", other)), masked_texts=texts)
    joined = fit_budget.joined_answers(
        prepared, {"Owner or": "Titular o", "Lessee «ac»": "Arrendatario «ac»"})
    assert joined[line.masked_text] == "«aa» Titular o «ab» Arrendatario «ac» «ad» ."
    # Answered as sent, the line reads exactly as it was (cores_answered_as_printed).
    assert fit_budget.joined_answers(prepared, {t: t for t in texts})[line.masked_text] == (
        line.masked_text)
    # One piece unanswered: no answer for the line, so it is kept and reported.
    assert line.masked_text not in fit_budget.joined_answers(prepared, {"Owner or": "Titular o"})
    # A note on a piece is one note on its line; on words that are also an item, on both.
    assert fit_budget.joined_notes(prepared, {t: "kept_as_original" for t in texts}, {"Owner or"}) \
        == {"Owner or": "kept_as_original", line.masked_text: "kept_as_original"}
