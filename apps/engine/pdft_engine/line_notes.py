"""Line notes (translation-call-quality E3, SPEC §2.7, AC 62-63).

A line the API sent back with a note kind (`kept_as_original`, `figures_mismatch`) gets a
numbered note at every place it is printed. Each place uses one of its own page's
`MAX_NOTES_PER_PAGE` notes, with no priority among kinds. A page that needs more is flagged
through the existing source-text flag. A note on a help-text item is counted and not drawn.

`NOTE_WORDS` is empty until design canvas D1: empty means count, flag and report, draw nothing.
Never logged: line text. The report is one line of counts.
"""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from pdft_engine_contract.wire import NoteKind

logger = logging.getLogger(__name__)
NOTE_WORDS: dict[NoteKind, str] = {}
MAX_NOTES_PER_PAGE = 3

_GAP = 1.5
_MARGIN = 14.0


@dataclass(frozen=True)
class Place:
    original_page: int
    subset_page: int
    number: int
    kind: str
    bbox: tuple[float, float, float, float]
    size: float


@dataclass(frozen=True)
class NotePlan:
    places: tuple[Place, ...] = ()
    flagged_pages: frozenset[int] = frozenset()
    counts: Mapping[str, int] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.counts


def plan_notes(
    notes_by_text: Mapping[str, str],
    item_cores: Mapping[str, tuple[str, ...]],
    help_texts: set[str],
    occurrences: Iterable,
    *,
    meaning_gate: Mapping[str, bool] | None = None,
) -> NotePlan:
    """Decide which places get a marker. Pure: no words, no PDF.

    `notes_by_text` maps a sent item's masked text to its note kind; `item_cores` maps that text
    to the cores it prints (a paragraph item prints several lines, and takes one place per page,
    at its first line); `help_texts` are the items that are help text.

    `meaning_gate` (Z-13) maps each item whose reply added a meaning to whether that meaning
    prints in the item's final drawn text. A `kept_as_original` item in it whose meaning prints
    gets no place (`meaning_printed`); one whose does not is planned as any other
    (`meaning_noted`). None keeps the plan, and its log line, as before.
    """
    if not notes_by_text:
        return NotePlan()
    by_core: dict[str, list] = {}
    for occurrence in occurrences:
        by_core.setdefault(occurrence.core, []).append(occurrence)
    wanted: list[tuple[object, str]] = []
    help_count = unplaced = printed = noted = 0
    for text, kind in notes_by_text.items():
        if text in help_texts:
            help_count += 1
            continue
        gated = (
            meaning_gate is not None and kind == "kept_as_original" and text in meaning_gate
        )
        found: list = []
        seen_pages: set[int] = set()
        for core in item_cores.get(text, ()):
            for occurrence in by_core.get(core, ()):
                if len(item_cores[text]) > 1 and occurrence.original_page in seen_pages:
                    continue
                seen_pages.add(occurrence.original_page)
                found.append(occurrence)
        if not found:
            unplaced += 1
            continue
        if gated:
            if meaning_gate[text]:
                printed += 1
                continue
            noted += 1
        wanted.extend((occurrence, kind) for occurrence in found)
    wanted.sort(key=lambda pair: (pair[0].original_page, pair[0].page_segment_ordinal))
    used: dict[int, int] = {}
    flagged: set[int] = set()
    places: list[Place] = []
    over = 0
    for occurrence, kind in wanted:
        page = occurrence.original_page
        if used.get(page, 0) >= MAX_NOTES_PER_PAGE:
            over += 1
            flagged.add(page)
            continue
        used[page] = used.get(page, 0) + 1
        places.append(
            Place(
                original_page=page,
                subset_page=occurrence.subset_page,
                number=used[page],
                kind=kind,
                bbox=tuple(float(v) for v in occurrence.bbox),
                size=float(occurrence.source_size),
            )
        )
    counts = {
        "noted_lines": len(notes_by_text),
        "places": len(places),
        "over_budget": over,
        "help_text": help_count,
        "unplaced": unplaced,
        "flagged_pages": len(flagged),
    }
    if meaning_gate is not None:
        counts["meaning_printed"] = printed
        counts["meaning_noted"] = noted
    return NotePlan(
        places=tuple(places),
        flagged_pages=frozenset(flagged),
        counts=counts,
    )


def log_line(plan: NotePlan) -> str | None:
    """One engine log line per render, counts only. None when the reply carried no note."""
    if plan.is_empty:
        return None
    return "line_notes " + " ".join(f"{key}={value}" for key, value in plan.counts.items())


def _viewed_runs_left_to_right(page, bbox) -> bool:
    """False when the line at `bbox` (unrotated space) reads vertically as viewed."""
    box = pymupdf.Rect(bbox)
    matrix = page.rotation_matrix
    for block in page.get_text("dict").get("blocks", ()):
        for ln in block.get("lines", ()):
            if not pymupdf.Rect(ln["bbox"]).intersects(box):
                continue
            dx, dy = ln["dir"]
            vx = dx * matrix.a + dy * matrix.c
            vy = dx * matrix.b + dy * matrix.d
            return vx > 0 and abs(vx) >= abs(vy)
    return True


def _drawn_extent(line, words, size):
    """The line's rect as actually drawn: the chain of words on its row, start at the line."""
    row = sorted(
        (w for w in words if line.y0 <= (w.y0 + w.y1) / 2 <= line.y1 and w.x0 >= line.x0 - 2),
        key=lambda w: w.x0,
    )
    if not row:
        return pymupdf.Rect(line)
    extent = pymupdf.Rect(row[0])
    for word in row[1:]:
        if word.x0 - extent.x1 > 2 * size:
            break
        extent.include_rect(word)
    return extent


def _clear(rects, obstacles, page_rect) -> bool:
    return all(
        page_rect.contains(rect) and not any(rect.intersects(o) for o in obstacles)
        for rect in rects
    )


def _fail(stage: str, pages: frozenset[int]) -> frozenset[int]:
    logger.warning("line_notes draw_failed=1 stage=%s", stage)
    return pages


def draw_notes(pdf_path, plan: NotePlan, font_path) -> frozenset[int]:
    """Draw each place's marker beside its line and its word in a page margin.

    All maths runs in viewed space (`page.rect`); the marker is written back through the page's
    derotation matrix. Returns the original pages the caller must flag: a marker found no spot
    clear of form fields and printed words, or the draw failed (then the file is left as it was
    and the order delivers). A no-op, without opening the file, when no word is set or nothing
    is planned.
    """
    drawable = [p for p in plan.places if NOTE_WORDS.get(p.kind)]
    if not drawable:
        return frozenset()
    pdf_path = Path(pdf_path)
    tmp = pdf_path.with_suffix(".notes.tmp")
    every_page = frozenset(p.original_page for p in drawable)
    stage = "open"
    try:
        failed: set[int] = set()
        drew = False
        with pymupdf.open(str(pdf_path)) as doc:
            stage = "font"
            font = pymupdf.Font(fontfile=str(font_path))
            by_page: dict[int, list[Place]] = {}
            for place in drawable:
                by_page.setdefault(place.subset_page, []).append(place)
            stage = "draw"
            for index, places in by_page.items():
                page = doc[index]
                visual = page.rect
                matrix = page.rotation_matrix
                fields = [pymupdf.Rect(w.rect) * matrix for w in page.widgets() or ()]
                words = [pymupdf.Rect(w[:4]) * matrix for w in page.get_text("words")]
                obstacles = fields + words
                jobs = []
                ok = True
                for k, place in enumerate(sorted(places, key=lambda p: p.number)):
                    size = max(6.0, min(place.size, 9.0))
                    label = str(place.number)
                    width = font.text_length(label, size) + 1.0
                    line = pymupdf.Rect(place.bbox) * matrix
                    if not _viewed_runs_left_to_right(page, place.bbox):
                        ok = False
                        break
                    extent = _drawn_extent(line, words, place.size)
                    foot_text = f"{label}  {NOTE_WORDS[place.kind]}"
                    foot_w = font.text_length(foot_text, size) + 1
                    bottom = visual.y1 - 4 - (len(places) - 1 - k) * (size + 2)
                    top = visual.y0 + 4 + k * (size + 2) + size + 1
                    foots = [
                        pymupdf.Rect(_MARGIN, y - size - 1, _MARGIN + foot_w, y)
                        for y in (bottom, top)
                    ]
                    right = pymupdf.Rect(
                        extent.x1 + _GAP, extent.y0, extent.x1 + _GAP + width, extent.y1
                    )
                    left = pymupdf.Rect(
                        extent.x0 - _GAP - width, extent.y0, extent.x0 - _GAP, extent.y1
                    )
                    marker = next(
                        (r for r in (right, left) if _clear([r], obstacles, visual)), None
                    )
                    foot = next((r for r in foots if _clear([r], obstacles, visual)), None)
                    if marker is None or foot is None:
                        ok = False
                        break
                    obstacles = obstacles + [marker, foot]
                    jobs.append((marker, label, foot, foot_text, size))
                if not ok:
                    failed.update(p.original_page for p in places)
                    continue
                page.insert_font(fontname="tcqnote", fontfile=str(font_path))
                back = page.derotation_matrix
                for marker, label, foot, foot_text, size in jobs:
                    for rect, text in ((marker, label), (foot, foot_text)):
                        corner = pymupdf.Point(rect.x0, rect.y1 - 1.5) * back
                        page.insert_text(
                            corner, text, fontsize=size, fontname="tcqnote", rotate=page.rotation
                        )
                        drew = True
            if drew:
                stage = "save"
                doc.save(str(tmp))
        if drew:
            os.replace(tmp, pdf_path)
        return frozenset(failed)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        return _fail(stage, every_page)
