"""Small PDF service utilities retained beside the sole native transform.

PyMuPDF remains deferred inside functions so schema-only imports do not load it.
This module contains no text extraction, fit, face selection, strip matching,
prepared drawing, or insertion-based translation implementation.
"""
from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

THUMB_TARGET_WIDTH = 320
MAX_ZOOM = 2.0
GOLDEN_DIFF_ZOOM = 2.0
FONTS_DIR = Path(__file__).parent / "assets" / "fonts"


class PdfValidationError(Exception):
    def __init__(
        self,
        cause: str,
        value: int | None = None,
        limit: int | None = None,
    ) -> None:
        super().__init__(cause)
        self.cause = cause
        self.value = value
        self.limit = limit


INVISIBLE_TEXT_TYPE = 3  # get_texttrace "type" for render mode 3 (neither fill nor stroke)
SCAN_IMAGE_COVER = 0.2  # share of the page that images must cover for a page to read as a scan
# Low on purpose: a photo of a form placed with wide margins is still a scan, and erring this way
# only gives a picture-only page the scanned-page notice it got before ruling A.
PHOTO_COVER = 0.5  # share images must cover for a text page to read as mostly a photo
PHOTO_WORDS_MAX_LETTERS = 200  # from this many visible letters on, it is a text page with a picture
PHOTO_WORDS_CUT = 120  # the pages step quotes about this many characters


class PageKind(NamedTuple):
    """How the upload probe sorts one page (Rodrigo's ruling A, 2026-11-02: picture first).

    has_text: any visible letter, so it is translated (Rodrigo, 2026-11-03: a page with any
    text at all can be translated). scanned: a picture covers the page and no letter is
    visible, so it gets the scanned-page notice. Neither: blank or lines only, kept as is.
    photo_words: on a text page that is mostly a photo, the typed words a reader sees, which
    the pages step quotes as the only words translated there.
    """

    has_text: bool
    scanned: bool
    photo_words: str | None = None


def _visible_chars(page, stop_at: int) -> int:
    # Only text a reader can see counts. An OCR'd scan carries its words as
    # invisible text over the picture, so get_text() alone would call it a text
    # page: it would be priced, and then the library's invisible-text check
    # (pdf_translate.strip_text.invisible_text_pages) would refuse it after
    # payment. That render check stays the backstop for text hidden in other
    # ways, such as under an image.
    visible = 0
    for span in page.get_texttrace():
        if span["type"] == INVISIBLE_TEXT_TYPE or span["opacity"] <= 0:
            continue
        visible += sum(1 for char in span["chars"] if not chr(char[0]).isspace())
        if visible >= stop_at:
            break
    return visible


def _image_cover(page) -> float:
    # A scanner photographs the paper, so a scan is a picture over the page. A blank or
    # ruled page has none. Read from placements, so nothing is drawn.
    area = page.rect.get_area()
    if area <= 0:
        return 0.0
    covered = sum(
        (page.rect & type(page.rect)(info["bbox"])).get_area() for info in page.get_image_info()
    )
    return min(covered / area, 1.0)


def _visible_text(page) -> str:
    # The letters a reader sees, in drawing order, whitespace collapsed. A PDF need not draw
    # its spaces, so a gap wider than a third of the font size, or a new line, reads as one.
    parts: list[str] = []
    for span in page.get_texttrace():
        if span["type"] == INVISIBLE_TEXT_TYPE or span["opacity"] <= 0:
            continue
        gap = span["size"] / 3
        previous = None
        for char in span["chars"]:
            if previous is not None and (
                char[2][0] - previous[3][2] > gap or abs(char[2][1] - previous[2][1]) > gap
            ):
                parts.append(" ")
            parts.append(chr(char[0]))
            previous = char
        parts.append(" ")
    return " ".join("".join(parts).split())


def _photo_words(page) -> str | None:
    if (
        _image_cover(page) < PHOTO_COVER
        or _visible_chars(page, PHOTO_WORDS_MAX_LETTERS) >= PHOTO_WORDS_MAX_LETTERS
    ):
        return None
    words = _visible_text(page)
    if len(words) > PHOTO_WORDS_CUT:
        cut = words.rfind(" ", 0, PHOTO_WORDS_CUT)
        words = words[: cut if cut > PHOTO_WORDS_CUT // 2 else PHOTO_WORDS_CUT - 1].rstrip() + "…"
    return words or None


def _page_kind(page, *, words: bool = False) -> PageKind:
    # A scan with a typed line on it, such as a court filing stamp, is a text page: the
    # stamp is translated and the picture stays as it is.
    if _visible_chars(page, 1) > 0:
        return PageKind(has_text=True, scanned=False,
                        photo_words=_photo_words(page) if words else None)
    return PageKind(has_text=False, scanned=_image_cover(page) >= SCAN_IMAGE_COVER)


def _has_text(page) -> bool:
    return _page_kind(page).has_text


def probe_pages(path: Path, max_pages: int, *, words: bool = True) -> list[PageKind]:
    import pymupdf

    try:
        document = pymupdf.open(path)
    except Exception as exc:
        raise PdfValidationError("not_a_pdf") from exc
    with document:
        if not document.is_pdf:
            raise PdfValidationError("not_a_pdf")
        if document.needs_pass:
            raise PdfValidationError("encrypted")
        count = document.page_count
        if count == 0:
            raise PdfValidationError("zero_pages", value=0)
        if count > max_pages:
            raise PdfValidationError("too_many_pages", value=count, limit=max_pages)
        return [_page_kind(page, words=words) for page in document]


def probe(path: Path, max_pages: int) -> list[bool]:
    return [kind.has_text for kind in probe_pages(path, max_pages, words=False)]


def page_size(pdf_path: Path, page_number: int) -> tuple[float, float]:
    import pymupdf

    with pymupdf.open(pdf_path) as document:
        rectangle = document[page_number - 1].rect
        return rectangle.width, rectangle.height


def _rasterize_page(page, zoom: float, *, alpha: bool):
    import pymupdf

    return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=alpha)


def render_thumbnail(pdf_path: Path, number: int, out_path: Path) -> None:
    import pymupdf

    with pymupdf.open(pdf_path) as document:
        page = document[number - 1]
        width = page.rect.width or float(THUMB_TARGET_WIDTH)
        zoom = min(THUMB_TARGET_WIDTH / width, MAX_ZOOM)
        _rasterize_page(page, zoom, alpha=True).save(out_path, output="png")


def render_for_golden_diff(pdf_path: Path, number: int, out_path: Path) -> None:
    import pymupdf

    with pymupdf.open(pdf_path) as document:
        pixmap = _rasterize_page(document[number - 1], GOLDEN_DIFF_ZOOM, alpha=False)
        pixmap.save(out_path, output="png")


def field_names(pdf_path: Path) -> list[str]:
    import pymupdf

    with pymupdf.open(pdf_path) as document:
        return [
            widget.field_name
            for page in document
            for widget in page.widgets()
        ]


def field_inventory(pdf_path: Path) -> list[dict]:
    """Raw fully-qualified widget facts for fidelity checks."""
    import pymupdf

    inventory: list[dict] = []
    with pymupdf.open(pdf_path) as document:
        for page_number, page in enumerate(document, start=1):
            for widget in page.widgets():
                inventory.append(
                    {
                        "page": page_number,
                        "name": widget.field_name,
                        "type": widget.field_type,
                        "value": widget.field_value,
                        "rect": tuple(widget.rect),
                    }
                )
    return inventory


def _drop_hidden_text(page) -> None:
    # A page with no visible letter, such as a scan the customer kept, is copied through as
    # it is. Text it still carries is hidden, an OCR layer over the picture, and the library
    # would print its translation over the picture. Only that text goes: pictures, drawings
    # and form fields stay. Done in place, because moving pages between documents renames
    # form fields.
    import pymupdf

    if _visible_chars(page, 1) or not page.get_text().strip():
        return
    page.add_redact_annot(page.rect)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )
    if page.get_text().strip():
        raise ValueError("hidden text left on a page copied through")


def write_page_subset_pdf(
    source_pdf_path: Path,
    kept_pages: list[int],
    out_path: Path,
    *,
    drop_hidden_text: bool = False,
) -> None:
    """Delete excluded pages from a source copy before native extraction."""
    import pymupdf

    with pymupdf.open(source_pdf_path) as document:
        keep = {number - 1 for number in kept_pages}
        if (
            not kept_pages
            or len(keep) != len(kept_pages)
            or min(kept_pages) < 1
            or max(kept_pages) > document.page_count
            or kept_pages != sorted(kept_pages)
        ):
            raise ValueError("invalid selected page vector")
        if drop_hidden_text:
            for number in kept_pages:
                _drop_hidden_text(document[number - 1])
        excluded = [
            index
            for index in range(document.page_count)
            if index not in keep
        ]
        if excluded:
            document.delete_pages(excluded)
        out_path.write_bytes(document.tobytes(no_new_id=True))


def write_single_page_pdf(
    original_pdf_path: Path,
    page_number: int,
    out_path: Path,
) -> None:
    """Create a preview slice only; this artifact is never the download."""
    import pymupdf

    output = pymupdf.open()
    try:
        with pymupdf.open(original_pdf_path) as original:
            output.insert_pdf(
                original,
                from_page=page_number - 1,
                to_page=page_number - 1,
            )
        out_path.write_bytes(output.tobytes(no_new_id=True))
    finally:
        output.close()


def assemble_result_pdf(
    original_pdf_path: Path,
    job_dir: Path,
    kept_pages: list[int],
) -> bytes:
    """Legacy endpoint utility for already committed page artifacts, not a transform."""
    del original_pdf_path
    import pymupdf

    output = pymupdf.open()
    try:
        for page_number in kept_pages:
            artifact = job_dir / f"page-{page_number}.pdf"
            if artifact.is_file():
                with pymupdf.open(artifact) as page_document:
                    output.insert_pdf(page_document)
        return output.tobytes(no_new_id=True)
    finally:
        output.close()


def page_count(pdf_path: Path) -> int:
    import pymupdf

    with pymupdf.open(pdf_path) as document:
        return document.page_count


# Bind whole native lifetimes, including closing documents, to the same owner.
# Kept below the existing code so published source-line citations remain stable.
from pdft_engine.native_owner import on_native_thread as _on_native_thread  # noqa: E402

probe = _on_native_thread(probe)
probe_pages = _on_native_thread(probe_pages)
page_size = _on_native_thread(page_size)
render_thumbnail = _on_native_thread(render_thumbnail)
render_for_golden_diff = _on_native_thread(render_for_golden_diff)
field_names = _on_native_thread(field_names)
field_inventory = _on_native_thread(field_inventory)
write_page_subset_pdf = _on_native_thread(write_page_subset_pdf)
write_single_page_pdf = _on_native_thread(write_single_page_pdf)
assemble_result_pdf = _on_native_thread(assemble_result_pdf)
page_count = _on_native_thread(page_count)
