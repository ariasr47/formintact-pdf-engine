"""Kept-line read-back: a line kept as printed must be painted and must not be overdrawn.

Plan docs/plans/2026-12-04-library-release-89-0-19.md section 2.3 (fail-safe E2). A kept
line is one the library draws from its source glyphs (its core is in `source_glyphs` and its
translation is its own text). The library paints it as filled shapes, so a visible letter
over its box means a neighbour was drawn on top of it, and no filled shape in its box while
the source shows a visible letter there means it was not painted. Either way the page is
delivered as printed. This module reads only geometry, never text.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

import pymupdf

from pdft_engine.field_overlap import _BAND, _SEEN, _under

# A shape painted for a line may stick out of the line's box by this much.
_GROW = 0.5
# A placed letter is the source's own print when its origin and size are within this much.
_SAME = 0.1


def _kept_rows(rows, source_glyphs, translations, kept_pages) -> list[dict]:
    kept = []
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        core, page, bbox = row.get("core"), row.get("page"), row.get("bbox")
        if (
            isinstance(core, str)
            and core in source_glyphs
            and translations.get(core) == core
            and isinstance(page, int)
            and not isinstance(page, bool)
            and page >= 0
            and page not in kept_pages
            and isinstance(bbox, (list, tuple))
            and len(bbox) == 4
        ):
            kept.append(row)
    return kept


def _drop_annotations(doc, number: int):
    """The page without its annotation list, in memory only: a field's value is not a letter."""
    doc.xref_set_key(doc[number].xref, "Annots", "null")
    return doc.reload_page(doc[number])


def _visible(page) -> list[tuple]:
    """(character, origin x, origin y, size, band) for every visible, non-blank character.
    `band` is the letter's body as field_overlap measures it, for a horizontal letter or digit,
    and None for any other character."""
    out = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            horizontal = abs(line["dir"][1]) <= 0.01
            for span in line["spans"]:
                if not span["char_flags"] & _SEEN:
                    continue
                size = float(span["size"])
                for char in span["chars"]:
                    if char["c"].isspace():
                        continue
                    ox, oy = float(char["origin"][0]), float(char["origin"][1])
                    band = None
                    if horizontal and char["c"].isalnum():
                        band = (char["bbox"][0], oy - _BAND * size, char["bbox"][2], oy)
                    out.append((char["c"], ox, oy, size, band))
    return out


def _same_print(letter, source) -> bool:
    """A placed letter is the source's own print: same character, origin and size."""
    return (
        letter[0] == source[0]
        and abs(letter[1] - source[1]) <= _SAME
        and abs(letter[2] - source[2]) <= _SAME
        and abs(letter[3] - source[3]) <= _SAME
    )


def _inside(point_x: float, point_y: float, bbox) -> bool:
    x0, y0, x1, y1 = (float(v) for v in bbox)
    return x0 <= point_x <= x1 and y0 <= point_y <= y1


def _source_has_ink(source_letters, bbox) -> bool:
    """The source draws a visible, non-blank character whose origin is inside `bbox`."""
    return any(_inside(letter[1], letter[2], bbox) for letter in source_letters)


def _painted(drawings, bbox) -> bool:
    """A filled shape lies inside `bbox` grown by half a point."""
    x0, y0, x1, y1 = (float(v) for v in bbox)
    x0, y0, x1, y1 = x0 - _GROW, y0 - _GROW, x1 + _GROW, y1 + _GROW
    for drawing in drawings:
        if drawing.get("fill") is None:
            continue
        rect = drawing["rect"]
        if rect.x0 >= x0 and rect.y0 >= y0 and rect.x1 <= x1 and rect.y1 <= y1:
            return True
    return False


def overdrawn_pages(
    source_pdf: Path,
    placed_pdf: Path,
    rows: Iterable[dict],
    source_glyphs: Iterable[str],
    translations: dict[str, str],
    kept_pages: Iterable[int],
) -> set[int]:
    """0-based pages whose kept line is overdrawn, or shows no painted ink where the source
    shows a visible glyph. A kept line is a row whose core is in `source_glyphs` and whose
    translation is its own text, on a page not already kept. Never raises: on any error every
    page with a kept line is returned, so it is kept as printed."""
    kept = _kept_rows(rows, set(source_glyphs), translations, set(kept_pages))
    if not kept:
        return set()
    by_page: dict[int, list[dict]] = {}
    for row in kept:
        by_page.setdefault(row["page"], []).append(row)
    bad: set[int] = set()
    try:
        with pymupdf.open(str(source_pdf)) as source, pymupdf.open(str(placed_pdf)) as placed:
            for number, page_rows in sorted(by_page.items()):
                if number >= source.page_count or number >= placed.page_count:
                    bad.add(number)
                    continue
                boxes = [tuple(float(v) for v in row["bbox"]) for row in page_rows]
                source_letters = _visible(_drop_annotations(source, number))
                placed_page = _drop_annotations(placed, number)
                # A placed letter that is the source's own print (a retained occurrence of a
                # kept core keeps its source text object) is neither an overdraw nor missing
                # paint: it is set aside from both rules, and counts as painted for (ii).
                retained, others = [], []
                for letter in _visible(placed_page):
                    own = any(_same_print(letter, src) for src in source_letters)
                    (retained if own else others).append(letter)
                # (i) a visible letter over a kept line's box
                if any(
                    _under(letter[4], box)
                    for letter in others
                    if letter[4] is not None
                    for box in boxes
                ):
                    bad.add(number)
                    continue
                # (ii) nothing painted where the source shows a visible glyph
                drawings = placed_page.get_drawings()
                for box in boxes:
                    if (
                        not _painted(drawings, box)
                        and not any(_inside(letter[1], letter[2], box) for letter in retained)
                        and _source_has_ink(source_letters, box)
                    ):
                        bad.add(number)
                        break
    except Exception as exc:  # every failure keeps every page that holds a kept line
        logging.getLogger("pdft_engine.page_net").warning("kept-line read-back refused: %s", exc)
        return set(by_page)
    return bad
