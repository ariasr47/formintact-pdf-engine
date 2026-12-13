"""Read-only source counting for quote preflight; never authors native requests."""
from __future__ import annotations

from pathlib import Path

from pdft_engine_contract.billing import BillableUnits

from pdft_engine import pdfops
from pdft_engine.preflight import letter_counts

__all__ = ["BillableUnits", "count_billable_units", "count_pages"]


def _page_stats(
    pdf_path: Path, page_number: int, unreadable: bool = False
) -> tuple[int, int, int, int]:
    import pymupdf

    if unreadable:
        # Never priced (ruling unreadable-page-sorted-like-a-scan (1)): kept as printed.
        return 0, 0, 0, 0

    with pymupdf.open(pdf_path) as document:
        page = document[page_number - 1]
        if not pdfops._visible_chars(page, 1):
            # No visible letter: the page is copied through and its hidden text dropped
            # before translation (pipeline.prepare_document_state), so it adds nothing.
            return 0, 0, 0, 0
        blocks = page.get_text("blocks")
    texts = [
        str(block[4])
        for block in blocks
        if len(block) > 4 and str(block[4]).strip()
    ]
    letters, rtl = letter_counts(texts)
    return sum(len(text) for text in texts), len(texts), letters, rtl


def count_billable_units(pdf_path: Path, kept_pages: list[int]) -> BillableUnits:
    found = pdfops.unreadable_pages(pdf_path, strict=True)
    per_page = [_page_stats(pdf_path, page, page in found)[:2] for page in kept_pages]
    return BillableUnits(
        source_chars=sum(chars for chars, _blocks in per_page),
        text_block_count=sum(blocks for _chars, blocks in per_page),
        kept_page_count=len(kept_pages),
        per_page_block_counts=tuple(blocks for _chars, blocks in per_page),
    )


def count_pages(
    pdf_path: Path,
    pages: list[int],
) -> tuple[tuple[int, int], list[tuple[int, int, bool, int]], tuple[int, int]]:
    source_chars = 0
    text_blocks = 0
    letters = rtl = 0
    observations: list[tuple[int, int, bool, int]] = []
    found = pdfops.unreadable_pages(pdf_path, strict=True)
    for page in pages:
        try:
            chars, blocks, page_letters, page_rtl = _page_stats(pdf_path, page, page in found)
        except Exception:
            observations.append((page, 0, True, 0))
            continue
        source_chars += chars
        text_blocks += blocks
        letters += page_letters
        rtl += page_rtl
        observations.append((page, blocks, False, blocks))
    return (source_chars, text_blocks), observations, (letters, rtl)


from pdft_engine.native_owner import on_native_thread as _on_native_thread  # noqa: E402

_page_stats = _on_native_thread(_page_stats)
