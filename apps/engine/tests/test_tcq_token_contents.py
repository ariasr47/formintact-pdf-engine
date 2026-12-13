"""AC 70 (translation-call-quality): what a number placeholder may hide.

The API sets aside every mask token when it asks whether a line has no letters
(`no_letters`, kept-lines-sitting-2 card 1). That is only safe if no token hides a word
that needs translating. A number placeholder may hide ASCII digits, the separators
`. - # _`, a comma, colon or slash that sits between two digits (`1,250.00`, `10:30`, `1/2`:
one token per figure since 2026-12-13, ledger `every-figure-hidden-both-parts`), and at most
one letter or a short run of capitals (`10g`, `1040EZ`, `3D`);
every other token hides only an email, a web address, a date, a do-not-translate term or a
field mark (the place of a fill-in field inside a line, library `field_core`: no word at all).

The hidden text is read from the engine's own line cores: the masked results the
engine prepares for every small fixture PDF (text extraction and masking only, no
rasterising, no placement run).
"""
from __future__ import annotations

import re
from pathlib import Path

import fitz
from pdf_translate.extract_segments import FIELD_MARK

from pdft_engine import skill_runtime as skill_placement

FIXTURES = Path(__file__).parent / "fixtures"
_MAX_PAGES = 12  # skips the 200-page size-limit fixtures
DNT_TERMS = ("Superior Court", "Judicial Council")
_OTHER_CATEGORIES = {"date", "url", "email"}
_NUMBER_SEPARATORS = re.compile(r"[0-9.\-#_]|(?<=[0-9])[,:/](?=[0-9])")
_NUMBER_REMAINDER = re.compile(r"(?:[A-Za-z]?|[A-Z]{1,4})")


def _small_fixtures() -> list[Path]:
    pdfs: list[Path] = []
    for pdf in sorted(FIXTURES.rglob("*.pdf")):
        with fitz.open(pdf) as doc:
            if doc.needs_pass or not 0 < doc.page_count <= _MAX_PAGES:  # zero pages: no text
                continue
        pdfs.append(pdf)
    return pdfs


def _entries(prepared) -> list:
    entries = [result for _core, result in prepared.masked]
    entries += [group.masked for group in prepared.paragraphs]
    return [entry for result in entries for entry in result.table.values()]


def token_content_offenders(forms: dict[str, list]) -> tuple[list[str], int]:
    """Return (offenders, number of tokens checked) for {form: [MaskEntry]}."""
    offenders: list[str] = []
    checked = 0
    for form, entries in forms.items():
        for entry in entries:
            checked += 1
            hidden = entry.original_text
            if entry.category == "number":
                rest = _NUMBER_SEPARATORS.sub("", hidden)
                if not _NUMBER_REMAINDER.fullmatch(rest):
                    offenders.append(f"{form}: number {hidden!r}")
            elif entry.category == "glossary":
                if hidden not in DNT_TERMS and hidden != FIELD_MARK:
                    offenders.append(f"{form}: glossary {hidden!r}")
            elif entry.category not in _OTHER_CATEGORIES:
                offenders.append(f"{form}: {entry.category} {hidden!r}")
    return offenders, checked


def test_number_tokens_hide_digits_separators_and_a_short_code_only(tmp_path) -> None:
    forms: dict[str, list] = {}
    for pdf in _small_fixtures():
        with fitz.open(pdf) as doc:
            pages = doc.page_count
        prepared = skill_placement.prepare_document_translation(
            source_pdf=pdf,
            workdir=tmp_path / pdf.stem,
            dnt_terms=DNT_TERMS,
            selected_original_pages=tuple(range(1, pages + 1)),
            target_lang="es",
        )
        forms[str(pdf.relative_to(FIXTURES))] = _entries(prepared)
    assert len(forms) >= 5  # the fixtures were read
    offenders, checked = token_content_offenders(forms)
    # and they hold tokens: 78 in the public engine tree (no court form), more here
    assert checked > 50
    assert offenders == []
