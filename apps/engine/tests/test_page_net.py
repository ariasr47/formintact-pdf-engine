"""Page safety net: a stuck page is delivered as printed and the rest is placed.

Ledger `stuck-line-costs-only-itself`; plan docs/plans/2026-12-02-page-safety-net.md section 8.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pikepdf
import pymupdf
from pdf_translate.strip_text import page_text_without_annots

from pdft_engine import page_net, pipeline, skill_placement
from pdft_engine.field_overlap import Cover
from pdft_engine.skill_placement import PlacementFailure, place_document

_FONTS = Path(__file__).parents[1] / "pdft_engine" / "assets" / "fonts"
_ROLES = {
    "regular": _FONTS / "NotoSans-Regular.ttf",
    "bold": _FONTS / "NotoSans-Bold.ttf",
    "italic": _FONTS / "NotoSans-Italic.ttf",
    "bold_italic": _FONTS / "NotoSans-BoldItalic.ttf",
}


def _two_page_form(path: Path) -> None:
    with pymupdf.open() as doc:
        for number, (line, tip) in enumerate(
            [("Applicant information", "First tooltip"), ("Mailing address", "Second tooltip")]
        ):
            page = doc.new_page(width=612, height=792)
            page.insert_text((72, 100), line, fontname="helv", fontsize=11)
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = f"field_{number}"
            widget.field_label = tip
            widget.rect = pymupdf.Rect(72, 140, 300, 160)
            page.add_widget(widget)
        doc.save(path)


def _widgets(path: Path):
    with pymupdf.open(path) as doc:
        return [
            [(widget.field_name, widget.field_label) for widget in page.widgets()]
            for page in doc
        ]


def _stuck_page_zero(monkeypatch) -> None:
    real = skill_placement._run_retypeset_native

    def run(**kw):
        payload = json.loads(Path(kw["segments"]).read_text(encoding="utf-8"))
        rows = payload["segments"] if isinstance(payload, dict) else payload
        stuck = [row for row in rows if row.get("page") == 0 and row.get("core")]
        if stuck:
            raise PlacementFailure(
                reason="source glyphs",
                refusals={
                    "source_glyphs": (
                        {"page": 0, "core": stuck[0]["core"], "reason": "unbound-glyphs"},
                    )
                },
                details={},
            )
        return real(**kw)

    monkeypatch.setattr(skill_placement, "_run_retypeset_native", run)


def test_a_stuck_page_is_delivered_as_printed_and_the_rest_placed(tmp_path, monkeypatch):
    """Money: a page nothing can settle shipped as the whole source with every line refunded,
    or a blank, half-restored or field-damaged page shipped while the report said 'left in
    original'. Here page 0 is refused for its source glyphs: it must print as the source,
    page 1 must be translated, and every field must survive with its own tooltip."""
    source = tmp_path / "source.pdf"
    _two_page_form(source)
    _stuck_page_zero(monkeypatch)

    result = place_document(
        source_pdf=source,
        translate=lambda items: {item: "Traducido " + item for item in items},
        lang="es", font=_ROLES, workdir=tmp_path / "work",
    )

    assert result.kept_pages == frozenset({0})
    with pymupdf.open(source) as original, pymupdf.open(result.pdf) as placed:
        assert page_text_without_annots(placed[0]) == page_text_without_annots(original[0])
        assert "Traducido Mailing address" in page_text_without_annots(placed[1])
    with pikepdf.open(source) as original, pikepdf.open(result.pdf) as placed:
        assert page_net._content_bytes(placed.pages[0].obj) == page_net._content_bytes(
            original.pages[0].obj
        ), "the kept page draws the source's own content"
        assert page_net._content_bytes(placed.pages[1].obj) != page_net._content_bytes(
            original.pages[1].obj
        ), "the other page is placed, not restored"
    before, after = _widgets(source), _widgets(result.pdf)
    assert [[name for name, _tip in page] for page in after] == [
        [name for name, _tip in page] for page in before
    ]
    assert after[0] == before[0], "a kept page keeps its source tooltip"
    assert after[1][0][1].startswith("Traducido"), after[1]
    by_core = {item.core: item for item in result.outcomes}
    assert by_core["Applicant information"].outcome == "left_in_original"
    assert result.retention_kinds["Applicant information"] == "unsettled_native_page"
    assert by_core["Mailing address"].outcome in {"placed", "shrunk"}
    assert "unsettled_native_document" not in result.retention_kinds.values()


def test_kept_page_lines_are_reported_skipped_and_flagged() -> None:
    """A kept page reported as translated would be silent unprocessed delivery and a wrong
    refund decision: every line on it is skipped / engine_error and the page is flagged;
    a core also printed on a placed page stays fitted there."""

    def occurrence(subset_page, core, ordinal):
        return skill_placement.NativeOccurrence(
            subset_page=subset_page, native_id=f"n{ordinal}", duplicate_ordinal=0,
            original_page=subset_page + 1, page_segment_ordinal=ordinal,
            bbox=(10.0, 20.0, 80.0, 32.0), origin=(10.0, 30.0), source_size=12.0,
            style_key="native-sha256:" + "a" * 64, core=core, source_text=core,
            source_sha256="b" * 64,
        )

    prepared = SimpleNamespace(
        selected_original_pages=(1, 2),
        native_occurrences=(
            occurrence(0, "only on page one", 0),
            occurrence(0, "shared", 1),
            occurrence(1, "shared", 0),
        ),
        masked=(),
    )
    result = SimpleNamespace(
        outcomes=[
            skill_placement.CoreOutcome(
                core="only on page one", translation="x", outcome="left_in_original", ratio=None
            ),
            skill_placement.CoreOutcome(
                core="shared", translation="y", outcome="placed", ratio=None
            ),
        ],
        reverted=frozenset({"only on page one"}),
        retention_kinds={"only on page one": "unsettled_native_page"},
        kept_pages=frozenset({0}),
    )

    first, second = pipeline._occurrence_coverage(prepared, result, None)

    assert [(b.outcome, b.reason) for b in first.blocks] == [("skipped", "engine_error")] * 2
    assert first.page_source_text_flag == "page_text_left_in_source_language"
    assert [b.outcome for b in second.blocks] == ["fitted"]
    assert second.page_source_text_flag is None


def test_a_covered_field_no_line_is_named_for_keeps_its_page(tmp_path, monkeypatch):
    """Guards a failed job, or a page shipping with letters on a field: letters over a field
    that no line can be named for keep their page as printed, and the job still delivers."""
    source = tmp_path / "source.pdf"
    _two_page_form(source)
    real = skill_placement.field_overlap.covering
    calls: list[int] = []

    def covering(*args, **kw):
        calls.append(1)
        if len(calls) == 1:
            return Cover(set(), 3, frozenset({0}))
        return real(*args, **kw)

    monkeypatch.setattr(skill_placement.field_overlap, "covering", covering)

    result = place_document(
        source_pdf=source,
        translate=lambda items: {item: "Traducido " + item for item in items},
        lang="es", font=_ROLES, workdir=tmp_path / "work",
    )

    assert result.kept_pages == frozenset({0})
    with pymupdf.open(source) as original, pymupdf.open(result.pdf) as placed:
        assert page_text_without_annots(placed[0]) == page_text_without_annots(original[0])
        assert "Traducido Mailing address" in page_text_without_annots(placed[1])
    assert result.retention_kinds["Applicant information"] == "unsettled_native_page"
    assert "unsettled_native_document" not in result.retention_kinds.values()


def test_a_glyph_miss_on_text_the_engine_never_sent_keeps_only_its_page(tmp_path, monkeypatch):
    """Guards keeping the wrong page (page 0 shipped as printed while its neighbour holds the
    miss), keeping none, or a failed job: a glyph miss whose core the engine never sent has no
    remedy, so its page prints as the source and the other page is translated."""
    source = tmp_path / "source.pdf"
    _two_page_form(source)
    real = skill_placement._run_retypeset_native

    def run(**kw):
        payload = json.loads(Path(kw["segments"]).read_text(encoding="utf-8"))
        rows = payload["segments"] if isinstance(payload, dict) else payload
        if any(row.get("page") == 0 and row.get("core") for row in rows):
            raise PlacementFailure(
                reason="glyph misses",
                refusals={
                    "glyph_misses": (
                        {"page": 0, "char": "", "core": "a run the engine never sent"},
                    )
                },
                details={},
            )
        return real(**kw)

    monkeypatch.setattr(skill_placement, "_run_retypeset_native", run)

    result = place_document(
        source_pdf=source,
        translate=lambda items: {item: "Traducido " + item for item in items},
        lang="es", font=_ROLES, workdir=tmp_path / "work",
    )

    assert result.kept_pages == frozenset({0})
    with pymupdf.open(source) as original, pymupdf.open(result.pdf) as placed:
        assert page_text_without_annots(placed[0]) == page_text_without_annots(original[0])
        assert "Traducido Mailing address" in page_text_without_annots(placed[1])
    assert "unsettled_native_document" not in result.retention_kinds.values()


def test_unknown_glyph_pages_is_scoped_and_never_a_catch_all() -> None:
    """Guards the scope drifting into a catch-all, which would deliver pages silently for
    failures that must stay loud: an item without a page, a non-string core, or another
    refusal kind in the same failure all return nothing, so the round raises as before."""

    def failure(**refusals):
        return PlacementFailure(reason="x", refusals=refusals, details={})

    known = {"known line"}
    good = {"page": 2, "char": "x", "core": "unknown run"}
    assert skill_placement._unknown_glyph_pages(failure(glyph_misses=(good,)), known) == {2}
    assert skill_placement._unknown_glyph_pages(
        failure(glyph_misses=({"char": "x", "core": "unknown run"},)), known
    ) == set()
    assert skill_placement._unknown_glyph_pages(
        failure(glyph_misses=({"page": 0, "char": "x", "core": 7},)), known
    ) == set()
    assert skill_placement._unknown_glyph_pages(
        failure(glyph_misses=(good,), typography=({"page": 0},)), known
    ) == set()


def _kept_line_case(
    tmp_path: Path, *, source_mode: int, paint: bool, letters: bool, retained: bool = False
):
    """A one-line source (visible or invisible), a placed copy that may hold a filled
    shape for the kept line, visible letters of another line over it, and/or the source's own
    text at its source origin (a retained occurrence), and the engine's row for it."""
    source, placed = tmp_path / "source.pdf", tmp_path / "placed.pdf"
    with pymupdf.open() as doc:
        doc.new_page(width=200, height=200).insert_text(
            (72, 100), "AB", fontname="helv", fontsize=11, render_mode=source_mode
        )
        doc.save(source)
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        if paint:
            page.draw_rect(pymupdf.Rect(72, 92, 90, 100), color=None, fill=(0, 0, 0))
        if letters:
            page.insert_text((72, 100), "XY", fontname="helv", fontsize=11)
        if retained:
            page.insert_text((72, 100), "AB", fontname="helv", fontsize=11)
        doc.save(placed)
    row = {"core": "AB", "page": 0, "bbox": [70, 88, 92, 102], "origin": [72, 100]}
    return source, placed, [row]


def _overdrawn(tmp_path: Path, **case) -> set[int]:
    from pdft_engine import line_net

    source, placed, rows = _kept_line_case(tmp_path, **case)
    return line_net.overdrawn_pages(source, placed, rows, {"AB"}, {"AB": "AB"}, set())


def test_a_kept_line_overdrawn_or_unpainted_keeps_its_page(tmp_path) -> None:
    """Guards a kept line shipped with letters drawn over it, or with nothing drawn where the
    source shows ink (P2), and a false page keep on a run whose own glyphs are invisible, or
    on a page that carries the source's own text at its source origin (a retained occurrence
    of the kept core: not an overdraw, and it counts as painted)."""
    assert _overdrawn(tmp_path, source_mode=0, paint=True, letters=True) == {0}
    assert _overdrawn(tmp_path, source_mode=0, paint=False, letters=False, retained=True) == set()
    assert _overdrawn(tmp_path, source_mode=0, paint=True, letters=False, retained=True) == set()
    assert _overdrawn(tmp_path, source_mode=0, paint=True, letters=False) == set()
    assert _overdrawn(tmp_path, source_mode=0, paint=False, letters=False) == {0}
    assert _overdrawn(tmp_path, source_mode=3, paint=False, letters=False) == set()


def test_a_piece_the_library_could_not_draw_keeps_only_its_page(tmp_path, monkeypatch):
    """Money: a page delivered with a tick box or a letter missing and reported as translated.
    A not-drawn row for page 0 keeps page 0 as printed and page 1 is translated; a piece
    redrawn by its font's own names keeps nothing; a not-drawn row that names no page raises
    (a page is named, never guessed)."""
    import dataclasses

    source = tmp_path / "source.pdf"
    _two_page_form(source)
    real = skill_placement._run_retypeset_native

    def place(name, rows_for):
        def run(**kw):
            payload = json.loads(Path(kw["segments"]).read_text(encoding="utf-8"))
            rows = payload["segments"] if isinstance(payload, dict) else payload
            result = real(**kw)
            extra = rows_for(any(row.get("page") == 0 and row.get("core") for row in rows))
            return dataclasses.replace(result, warnings=(*result.warnings, *extra))

        monkeypatch.setattr(skill_placement, "_run_retypeset_native", run)
        return place_document(
            source_pdf=source,
            translate=lambda items: {item: "Traducido " + item for item in items},
            lang="es", font=_ROLES, workdir=tmp_path / name,
        )

    # the library names the page while page 0 is still being placed, as it does for a real run
    result = place("undrawn", lambda page_zero_placed: (
        [{"kind": "unmapped_text_not_drawn", "page": 0, "segment_id": 9, "reason": "clipped"}]
        if page_zero_placed else []
    ))
    assert result.kept_pages == frozenset({0})
    with pymupdf.open(source) as original, pymupdf.open(result.pdf) as placed:
        assert page_text_without_annots(placed[0]) == page_text_without_annots(original[0])
        assert "Traducido Mailing address" in page_text_without_annots(placed[1])
    assert result.retention_kinds["Applicant information"] == "unsettled_native_page"
    assert "unsettled_native_document" not in result.retention_kinds.values()

    result = place("by-names", lambda _placed: [
        {"kind": "replayed_by_glyph_codes", "page": 0, "segment_id": 9}
    ])
    assert result.kept_pages == frozenset()
    with pymupdf.open(result.pdf) as placed:
        assert "Traducido Applicant information" in page_text_without_annots(placed[0])

    try:
        place("no-page", lambda _placed: [{"kind": "unmapped_text_not_drawn", "segment_id": 9}])
    except PlacementFailure as failure:
        assert failure.reason == "undrawn piece without a page"
    else:
        raise AssertionError("a not-drawn row without a page must raise")
