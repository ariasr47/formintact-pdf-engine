"""Hidden text taken out of the working copy before anything reads it.

Ledger `hidden-text-is-removed-before-reading`; plan docs/plans/2026-12-04-hidden-text-removal.md.

"Hidden" means PDF text render mode 3 and nothing else. A page that has a visible letter and a
hidden character that is not white space has the hidden shows cut out of its content stream; a
per-page read-back (drawn glyphs, drawings, pictures, fields) then proves nothing visible
changed, else that page gets its untouched content back, and any error leaves the file as it
was. A page whose hidden characters sit on drawn curves (outlined words) is not edited.

Language-neutral: only the render mode, `str.isspace()` and geometry are used. No letter, word,
font name or language is tested anywhere in this module.
"""
from __future__ import annotations

import contextlib
import io
import logging
import os
from collections.abc import Iterable
from pathlib import Path

import pikepdf
import pymupdf

log = logging.getLogger("pdft_engine.hidden_text")

_HIDDEN = 3  # text render mode 3: neither filled nor stroked
_SHOW = {"Tj", "TJ", "'", '"'}
_MOVE = {"Tm", "Td", "TD", "T*", "BT", "ET"}
_REPOSITION = _MOVE | {"'", '"'}
# Outlined words: at least this many hidden characters sit on a filled drawing with a curve
# that is no taller than twice the character's size, and they are at least half the page's.
_OUTLINE_MIN = 4


def _seen(span) -> bool:
    return span["type"] != _HIDDEN and span["opacity"] > 0


def _hidden_chars(page) -> tuple[int, list[tuple[float, float, float]]]:
    """(visible non-space characters, [(centre x, centre y, size)] of hidden non-space ones)."""
    visible = 0
    hidden: list[tuple[float, float, float]] = []
    for span in page.get_texttrace():
        for char in span["chars"]:
            if chr(char[0]).isspace():
                continue
            if span["type"] == _HIDDEN:
                x0, y0, x1, y1 = char[3]
                hidden.append(((x0 + x1) / 2, (y0 + y1) / 2, float(span["size"])))
            elif _seen(span):
                visible += 1
    return visible, hidden


def _on_shapes(page, hidden: list[tuple[float, float, float]]) -> int:
    """How many of the hidden characters sit on a curved filled drawing. Drawings are read only
    here, for a page that has hidden characters."""
    shapes = []
    for drawing in page.get_drawings():
        if drawing.get("fill") is None or not any(item[0] == "c" for item in drawing["items"]):
            continue
        shapes.append(drawing["rect"])
    count = 0
    for x, y, size in hidden:
        for rect in shapes:
            if rect.height <= 2 * size and rect.x0 <= x <= rect.x1 and rect.y0 <= y <= rect.y1:
                count += 1
                break
    return count


def _outlined(page, hidden) -> bool:
    on = _on_shapes(page, hidden)
    return on >= _OUTLINE_MIN and 2 * on >= len(hidden)


def _scan(doc) -> tuple[list[int], set[int]]:
    """(candidate pages, outlined pages), 0-based. A candidate has a visible letter, a hidden
    character that is not white space, and is not outlined."""
    candidates: list[int] = []
    outlined: set[int] = set()
    for index in range(doc.page_count):
        visible, hidden = _hidden_chars(doc[index])
        if not visible or not hidden:
            continue
        if _outlined(doc[index], hidden):
            outlined.add(index)
        else:
            candidates.append(index)
    return candidates, outlined


def outlined_pages(path: Path) -> set[int]:
    """0-based pages with visible letters whose hidden words are drawn outlines."""
    with pymupdf.open(str(path)) as doc:
        return _scan(doc)[1]


def _mode_of(operands) -> int:
    return int(float(operands[0]))


def _visible_follows(ops: list, start: int, mode: int, stack: list[int]) -> bool:
    """After a hidden show, does a visible show follow with no repositioning in between?"""
    stack = list(stack)
    for index in range(start, len(ops)):
        op = str(ops[index].operator)
        if op in _REPOSITION:
            return False
        if op == "q":
            stack.append(mode)
        elif op == "Q":
            mode = stack.pop() if stack else 0
        elif op == "Tr":
            mode = _mode_of(ops[index].operands)
        elif op in _SHOW and mode != _HIDDEN:
            return True
    return False


def strip_page(pdf: pikepdf.Pdf, page) -> dict:
    """Cut the hidden shows out of one page's own content. Returns {dropped, kept_unsafe}.
    A hidden show that a visible show follows with no repositioning stays, so no visible word
    moves. A show inside a form XObject is not entered. The page gets a new content stream;
    nothing else is touched."""
    stats = {"dropped": 0, "kept_unsafe": 0}
    ops = list(pikepdf.parse_content_stream(page))
    out: list = []
    mode = 0
    stack: list[int] = []
    for index, ins in enumerate(ops):
        op = str(ins.operator)
        if op == "q":
            stack.append(mode)
        elif op == "Q":
            mode = stack.pop() if stack else 0
        elif op == "Tr":
            mode = _mode_of(ins.operands)
        if op in _SHOW and mode == _HIDDEN:
            if _visible_follows(ops, index + 1, mode, stack):
                stats["kept_unsafe"] += 1
                out.append(ins)
                continue
            stats["dropped"] += 1
            operands = list(ins.operands)
            if op == "'":
                out.append(([], pikepdf.Operator("T*")))
            elif op == '"':
                out.append(([operands[0]], pikepdf.Operator("Tw")))
                out.append(([operands[1]], pikepdf.Operator("Tc")))
                out.append(([], pikepdf.Operator("T*")))
            continue
        out.append(ins)
    if stats["dropped"]:
        page.obj["/Contents"] = pdf.make_stream(pikepdf.unparse_content_stream(out))
    return stats


def _rounded(values: Iterable[float]) -> tuple[float, ...]:
    return tuple(round(float(v), 2) for v in values)


def _trace(doc, index: int):
    """What page `index` shows a reader: every drawn (not hidden) glyph with its font, size,
    colour and origin, the drawings, the pictures, and how many hidden characters that are not
    white space remain. A trace of the content, not a picture. The page's annotation list is
    dropped from this in-memory copy first (nothing is saved), so field appearances never
    enter it; read fields before calling this."""
    doc.xref_set_key(doc[index].xref, "Annots", "null")
    page = doc.reload_page(doc[index])
    glyphs = []
    hidden = 0
    for span in page.get_texttrace():
        if span["type"] == _HIDDEN:
            hidden += sum(1 for char in span["chars"] if not chr(char[0]).isspace())
            continue
        # One row per glyph: removing a hidden span merges the visible spans around it.
        face = (span["font"], round(float(span["size"]), 2), span["type"], span["color"],
                span["opacity"], span["wmode"])
        glyphs.extend((*face, char[0], char[1], *_rounded(char[2])) for char in span["chars"])
    drawings = [
        (d["type"], _rounded(d["rect"]), len(d["items"]), d.get("fill"), d.get("color"),
         round(float(d.get("width") or 0), 2))
        for d in page.get_drawings()
    ]
    pictures = [
        (_rounded(i["bbox"]), i["width"], i["height"]) for i in page.get_image_info()
    ]
    return (glyphs, drawings, pictures), hidden


def _fields(doc) -> list[list[tuple]]:
    return [
        [(w.field_name, w.field_type, _rounded(w.rect), w.field_value)
         for w in doc[index].widgets() or ()]
        for index in range(doc.page_count)
    ]


def _differing(before: bytes, after: bytes, pages: Iterable[int]) -> tuple[set[int], int] | None:
    """(pages whose read-back differs, hidden characters left on the edited pages), or None
    when the documents cannot be compared (page counts differ)."""
    with (pymupdf.open(stream=before, filetype="pdf") as old,
          pymupdf.open(stream=after, filetype="pdf") as new):
        if old.page_count != new.page_count:
            return None
        fields_old, fields_new = _fields(old), _fields(new)
        bad: set[int] = set()
        left = 0
        for index in pages:
            seen_old, hidden_old = _trace(old, index)
            seen_new, hidden_new = _trace(new, index)
            left += hidden_new
            if (seen_old != seen_new or fields_old[index] != fields_new[index]
                    or hidden_new > hidden_old):
                bad.add(index)
        return bad, left


def _save(pdf: pikepdf.Pdf) -> bytes:
    # deterministic_id: the same source gives the same bytes (static_id is test-only).
    buffer = io.BytesIO()
    pdf.save(buffer, deterministic_id=True)
    return buffer.getvalue()


def strip_bytes(data: bytes) -> tuple[bytes, dict]:
    """The stripped file for `data`, or `data` itself when nothing is edited or refused, and
    the counts. Raises on any error: callers keep the untouched file."""
    report = {"candidates": 0, "edited": 0, "dropped": 0, "kept_unsafe": 0, "put_back": 0,
              "flipped": 0, "outlined": 0, "hidden_left": 0}
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        candidates, outlined = _scan(doc)
    report["candidates"], report["outlined"] = len(candidates), len(outlined)
    if not candidates:
        report["hidden_left"] = _hidden_left(data)
        return data, report
    edited: list[int] = []
    with pikepdf.open(io.BytesIO(data)) as pdf:
        for index in candidates:
            try:
                stats = strip_page(pdf, pdf.pages[index])
            except (ValueError, TypeError, IndexError, pikepdf.PdfError):
                continue  # a content stream this step cannot read: that page is not edited
            report["dropped"] += stats["dropped"]
            report["kept_unsafe"] += stats["kept_unsafe"]
            if stats["dropped"]:
                edited.append(index)
        stripped = _save(pdf) if edited else data
    if edited:
        result = _differing(data, stripped, edited)
        if result is None:
            raise ValueError("page counts differ after the strip")
        # Placement asks `outlined_pages` again on this file, and only the letters the strip
        # could not take are left to count, so the answer can flip: such a page goes back too.
        flipped = _outlined_of(stripped) ^ outlined
        bad = result[0] | flipped
        if bad:
            stripped = _put_back(stripped, data, bad)
            report["put_back"], report["flipped"] = len(bad), len(flipped)
            edited = [index for index in edited if index not in bad]
            if edited:
                result = _differing(data, stripped, edited)
                if result is None or result[0]:
                    raise ValueError("read-back differs after putting pages back")
        if _outlined_of(stripped) != outlined:
            raise ValueError("outlined pages differ after the strip")
    if not edited:
        stripped = data
    report["edited"] = len(edited)
    report["hidden_left"] = _hidden_left(stripped)
    return stripped, report


def _outlined_of(data: bytes) -> set[int]:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return _scan(doc)[1]


def _hidden_left(data: bytes) -> int:
    """Hidden characters that are not white space on every page that has a visible letter,
    read from the final file's text trace (a show inside a form XObject included, if the trace
    reaches into it)."""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        total = 0
        for index in range(doc.page_count):
            visible, hidden = _hidden_chars(doc[index])
            if visible:
                total += len(hidden)
        return total


def _put_back(stripped: bytes, data: bytes, pages: set[int]) -> bytes:
    """`stripped` with each page in `pages` given its untouched `/Contents` from `data`."""
    with pikepdf.open(io.BytesIO(stripped)) as pdf, pikepdf.open(io.BytesIO(data)) as src:
        for index in sorted(pages):
            contents = src.pages[index].obj.get("/Contents")
            if contents is None:
                raise ValueError(f"page {index} has no content to put back")
            if not contents.is_indirect:
                contents = src.make_indirect(contents)
            pdf.pages[index].obj["/Contents"] = pdf.copy_foreign(contents)
        return _save(pdf)


def remove_hidden_text(path: Path) -> dict | None:
    """Edit the working copy at `path` in place (one atomic replace), or leave it untouched.
    Never raises: any error is one warning and the untouched file. Returns the counts."""
    temp = path.with_name("subset.hidden.pdf")
    try:
        data = path.read_bytes()
        stripped, report = strip_bytes(data)
        if stripped is not data:
            temp.write_bytes(stripped)
            os.replace(temp, path)
        log.info(
            "hidden text: candidates %d, edited %d, ops dropped %d, kept unsafe %d, "
            "pages put back %d (outlined flipped %d), outlined %d, hidden letters left %d",
            report["candidates"], report["edited"], report["dropped"], report["kept_unsafe"],
            report["put_back"], report["flipped"], report["outlined"], report["hidden_left"],
        )
        return report
    except Exception as exc:  # the untouched working copy is today's behaviour
        log.warning("hidden text step refused, file left untouched: %s", exc)
        return None
    finally:
        with contextlib.suppress(OSError):  # a locked temp file must not fail the job
            temp.unlink(missing_ok=True)
