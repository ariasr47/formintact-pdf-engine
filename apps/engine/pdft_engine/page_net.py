"""Page safety net: a page that cannot be settled is delivered as printed, the rest is placed.

Ledger `stuck-line-costs-only-itself`; plan docs/plans/2026-12-02-page-safety-net.md.
`skill_placement.place_prepared_document` drops a stuck page's rows from a copy of the
segments file, lets the library place every other page, then copies that page's content
and resources back from the source here. Pages are chosen only from refusal `page`
numbers and `core_pages`; no text is read. Every failure ends in the caller's
whole-document copy, so nothing here may leave a half-written file in place.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pikepdf
import pymupdf
from pdf_translate.strip_text import field_full_name, resources_of


class PageNetError(RuntimeError):
    """The kept page could not be put back, or the read-back found a difference."""


def _page_number(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def refusal_pages(failure, kinds: tuple[str, ...] | None = None) -> set[int]:
    """Every 0-based `page` named by the refusal items of `failure`, of `kinds` or all."""
    pages: set[int] = set()
    for kind, items in (failure.refusals or {}).items():
        if kinds is not None and kind not in kinds:
            continue
        for item in items or ():
            if isinstance(item, dict) and _page_number(item.get("page")) is not None:
                pages.add(item["page"])
    return pages


def write_segments(payload, kept_pages: set[int] | frozenset[int], path: Path) -> Path:
    """Write `payload` without the rows on `kept_pages`. The input file is never touched."""
    rows = payload.get("segments") if isinstance(payload, dict) else payload
    left = [
        row for row in rows or ()
        if not (isinstance(row, dict) and row.get("page") in kept_pages)
    ]
    data = {**payload, "segments": left} if isinstance(payload, dict) else left
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def fields_on_pages(page_pdf: Path, pages: set[int] | frozenset[int]) -> set[str]:
    """Full names of the form fields that have a widget on one of `pages` (0-based)."""
    names: set[str] = set()
    with pikepdf.open(str(page_pdf)) as pdf:
        for index in sorted(pages):
            if index >= len(pdf.pages):
                continue
            for annot in pdf.pages[index].obj.get("/Annots") or ():
                if annot.get("/Subtype") == pikepdf.Name("/Widget"):
                    name = field_full_name(annot)
                    if name:
                        names.add(name)
    return names


def _effective_box(page: pikepdf.Page, which: str) -> tuple[float, ...]:
    return tuple(round(float(item), 3) for item in getattr(page, which))


def _rotate(page_obj) -> int:
    node = page_obj
    for _ in range(64):  # a malformed /Parent cycle ends here
        if node is None:
            break
        if node.get("/Rotate") is not None:
            return int(node["/Rotate"]) % 360
        node = node.get("/Parent")
    return 0


def _content_bytes(page_obj) -> bytes:
    """The page's decoded content stream, the streams of an array joined."""
    contents = page_obj.get("/Contents")
    if contents is None:
        return b""
    if isinstance(contents, pikepdf.Array):
        return b"\n".join(stream.read_bytes() for stream in contents)
    return contents.read_bytes()


def _indirect(pdf, obj):
    """`copy_foreign` takes an indirect object; a direct one is made indirect in the source,
    which is never saved."""
    return obj if obj.is_indirect else pdf.make_indirect(obj)


def restore_pages(out: Path, source: Path, kept_pages: set[int] | frozenset[int]) -> None:
    """Copy each kept page's `/Contents` and `/Resources` from `source` into `out`.

    Annotations, the page tree and every other key stay as placed, so field names do not
    change. `out` is replaced only after a clean save that left every other page's content
    as it was; a failed save or check leaves no temp file behind.
    """
    temp = out.with_name("placed.page-net.pdf")
    try:
        with pikepdf.open(str(source)) as src, pikepdf.open(str(out)) as dst:
            if len(src.pages) != len(dst.pages):
                raise PageNetError("page counts differ")
            others = {
                index: _content_bytes(page.obj)
                for index, page in enumerate(dst.pages)
                if index not in kept_pages
            }
            for index in sorted(kept_pages):
                if index >= len(dst.pages):
                    raise PageNetError(f"page {index} is not in the placed file")
                s_page, d_page = src.pages[index], dst.pages[index]
                s_obj, d_obj = s_page.obj, d_page.obj
                if (
                    _effective_box(s_page, "mediabox") != _effective_box(d_page, "mediabox")
                    or _effective_box(s_page, "cropbox") != _effective_box(d_page, "cropbox")
                    or _rotate(s_obj) != _rotate(d_obj)
                ):
                    raise PageNetError(f"page {index} boxes or rotation differ")
                if "/Contents" in s_obj:
                    d_obj["/Contents"] = dst.copy_foreign(_indirect(src, s_obj["/Contents"]))
                elif "/Contents" in d_obj:
                    del d_obj["/Contents"]
                resources = resources_of(s_obj)
                if resources is not None:
                    d_obj["/Resources"] = dst.copy_foreign(_indirect(src, resources))
                elif "/Resources" in d_obj:
                    del d_obj["/Resources"]
            dst.save(str(temp))
        with pikepdf.open(str(temp)) as saved:
            for index, before in others.items():
                if _content_bytes(saved.pages[index].obj) != before:
                    raise PageNetError(f"page {index} content changed by the restore")
        os.replace(temp, out)
    finally:
        temp.unlink(missing_ok=True)


def _ink(doc, index: int):
    """What page `index` draws: per text span its font, size and every glyph with its origin,
    plus its image sizes and drawing count. A trace of the content, not a picture; the page's
    annotation list is dropped from this in-memory copy first (nothing is saved), so field
    appearances never enter it."""
    doc.xref_set_key(doc[index].xref, "Annots", "null")
    page = doc.reload_page(doc[index])
    trace = [
        (
            span.get("font"),
            round(float(span.get("size", 0)), 2),
            tuple(
                (char[0], char[1], round(char[2][0], 2), round(char[2][1], 2))
                for char in span.get("chars", ())
            ),
        )
        for span in page.get_texttrace()
    ]
    images = sorted((image[2], image[3]) for image in page.get_images())
    return trace, images, len(page.get_drawings())


def check_restored(out: Path, source: Path, kept_pages: set[int] | frozenset[int]) -> None:
    """Raise PageNetError unless every kept page draws exactly what the source page draws
    (content bytes, glyph trace, images, drawings) and every page keeps its fields."""
    with pikepdf.open(str(out)) as placed_pdf, pikepdf.open(str(source)) as source_pdf:
        for index in sorted(kept_pages):
            if _content_bytes(placed_pdf.pages[index].obj) != _content_bytes(
                source_pdf.pages[index].obj
            ):
                raise PageNetError(f"page {index} content differs after restore")
    with pymupdf.open(str(out)) as placed, pymupdf.open(str(source)) as original:
        if placed.page_count != original.page_count:
            raise PageNetError("page counts differ after restore")
        for index in range(original.page_count):
            if sum(1 for _ in placed[index].widgets()) != sum(
                1 for _ in original[index].widgets()
            ):
                raise PageNetError(f"page {index} field count differs after restore")
        for index in sorted(kept_pages):
            if _ink(placed, index) != _ink(original, index):
                raise PageNetError(f"page {index} drawing differs after restore")
