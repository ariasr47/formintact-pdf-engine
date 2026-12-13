#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage 2 of pdf-translate: extract translatable segments from the ORIGINAL PDF.

Reads text with exact geometry and writes two files:

  segments.json     every placeable segment: page, bbox, baseline origin,
                    font size, bold/italic, raw text, parsed marker / gap /
                    body_dx / core /
                    dot-leader info. retypeset.py consumes this.
  to_translate.json unique normalized "core" strings that need translation,
                    with occurrence counts. Author translations for ALL of
                    these (pass-through items are pre-filtered out).
  widget_text.json  the translatable strings that live in annotation
                    dictionaries and never reach a content stream: /TU
                    tooltips, choice /Opt display labels, text-field /V and
                    /DV defaults. Author the "target" of each, then pass the
                    file to strip_text.py --widget-text. Empty object when
                    the PDF has none. A value that is DATA — a 2D-barcode
                    payload such as USCIS's PDF417BarCode1
                    ("I-864|08/24/26|1"), an ID, a date stamp — gets its
                    source string back as the target: identity-mapped,
                    never translated (null refuses the build; a translation
                    corrupts what the form submits).

segments.json also carries a "document" block: the source /Lang, /Title and
the outline (bookmark) titles. The title and the outline entries are added
to to_translate.json as cores, because the window caption, the bookmarks
pane and every screen reader read them.

Page text is read from an annotation-free display list. get_text() includes
widget appearance streams, so a text field's default value and a combo
box's current choice would otherwise arrive as page text: the author
translates them, retypeset draws the translation on the page, and the
widget keeps drawing the source value on top of it.

Segmentation rules (why they matter):
- A visual line is split at horizontal gaps > GAP pt between spans: one line
  often holds several independent cells (CITY: STATE: ZIP:) or a label and a
  dot-leader run separated by a checkbox gap. Each piece is placed on its own.
- The line's direction vector is recorded per segment ("dir"). Rotated
  lines (side labels, stamps) keep their angle at re-typeset time; a
  rotated line is never gap-split, because the x distance between its
  spans is not a horizontal gap.
- List markers (a., (1), 12.) are peeled off and kept verbatim, together
  with the whitespace that followed them ("gap") and the measured distance
  from the origin to the body's first glyph ("body_dx", from the
  characters the source drew). retypeset draws the marker in Helvetica
  whatever the source font, so Helvetica's own advance is right only for
  a Helvetica-metric source; the measured offset is right for any.
- Trailing dot leaders + optional currency symbol are peeled off; retypeset
  refills dots anchored to the right so they never invade mid-line gaps.
- Segments whose core is empty or purely numbers/symbols are pass-through
  (re-inserted verbatim) and excluded from to_translate.json.
- Segments containing a run of >= 6 spaces INSIDE one span are flagged in
  "warnings": they usually hide a mid-line gap (checkboxes between phrases)
  that gap-splitting cannot see. Handle each with an "overrides" entry in
  translations.json rather than a plain translation.
- Write/find/say candidates (quoted strings, form/document names, URLs,
  emails) are flagged for confirmation — they often must stay verbatim.
- Image regions big enough to carry words (banners, seals, stamps,
  screenshots) are listed as "image-region" review items. Nothing here
  translates pixels; a person looks at each one.
- Consecutive same-column lines that look like a wrapped paragraph are
  flagged as merge *candidates* (kind "merge-candidate"). Never
  auto-merged; declare each merge
  explicitly in translations.json.
- Segments that share a right edge while their left edges differ, and
  sit within one em of a rule, a field or the next segment, are flagged
  "right-aligned": a longer translation anchored at the left grows past
  the edge it was tucked against. Justified text shares a right edge too
  and is a merge, never a column. The author lists those cores in
  "right"; nothing is realigned automatically.
- Three or more stacked cores sharing a skinny column (same left edge,
  bbox under 90 pt wide) are flagged "narrow-column": a pay-stub box or
  label stack, where translating each line-break on its own turns the
  box to crumbs. Warn only — never merged, and no verify gate.
- A page whose text is invisible (an OCR layer over a scanned image, or
  text hidden under an image) is refused: the words the reader sees are
  pixels, and retypeset would print the translation over them. The
  script exits non-zero and names the pages (kind: invisible-text).

--pages takes 1-based, inclusive page numbers ("1-10", "3", "11-20,25-")
so a long manual can be worked in slices: extract a range, author it, and
combine the mappings with `pipeline.py merge-mappings` before the single
retypeset over the whole document.

Usage:
  python3 extract_segments.py ORIGINAL.pdf [--gap 12] [--outdir .]
                                           [--pages 1-10] [--max-per-kind 10]
"""
import json
import logging
import os
import re
import sys
import unicodedata

import pymupdf

from ._console import console, _arg
from ._pixels import VISIBLE_INK, dark_pixels
from .results import ExtractResult
from .strip_text import (
    GEOMETRY_SPACE, invisible_text_pages, page_textdict_without_annots,
    page_rawdict_without_annots, page_glyph_spans_without_annots,
    widget_text_is_authored, widget_text_scaffold)

MARKER = re.compile(
    r'^\s*(\(?[a-z]\.|\([a-z0-9]{1,3}\)|\d{1,2}\.)\s+'
    r'|^\s*(\(?[a-z]\.|\([a-z0-9]{1,3}\)|\d{1,2}\.)$')
# Trailing leaders: dots, or an underscore blank ("Borrower Name: ____"),
# which went to the model and came back drawn over its field (HUD-92900-A).
DOTS = re.compile(r'^(.*?)([.…]{3,}|_{3,})(\s*[$€£¥]?\s*)$')
# Pass-through ONLY when the core contains no letters at all. An earlier
# version also passed any string of <=4 chars, which silently shipped short
# words ("may", "or", "Yes") in the source language — a defect no gate
# catches. Short real words must appear in to_translate.json; if a token
# genuinely should stay verbatim (a form number like "FL-150"), map it to
# itself in translations.json so the decision is explicit and reviewable.
PASS = re.compile(r'^[^\w]*$|^[\d\s.,:;$€£¥%–—\-()/§*+=&#\'"°]*$', re.UNICODE)
# A character the source font cannot map to Unicode extracts as U+FFFD. Text
# holding one is not text anyone can translate: sent to a model it comes back
# with the boxes (or without them), and drawn it is a row of replacement
# boxes. The whole run passes through, and retypeset keeps its source glyphs.
UNMAPPED = '\ufffd'


def passes_through(core):
    """True when a core is drawn as the source drew it, never translated."""
    return bool(not core or PASS.match(core) or UNMAPPED in core)


def _unmapped_only(text):
    """True for a run that holds unmapped glyphs and nothing else but space."""
    body = text.strip()
    return bool(body) and set(body) <= {UNMAPPED}


# A dingbat font draws pictures, not letters: a printed checkbox in
# WP-IconicSymbolsA extracts as U+2019 and was translated with its label,
# so "’ Yes" came back as an apostrophe and "Sí" drawn from under the box
# (Spanish corpus 2026-10-20, AO 240 and the civil complaint). Such a run is
# its own segment, a drawing kept from its source glyphs. The math font
# "Symbol" is not one: it sets Greek and operators inside sentences.
DINGBAT_FONT = re.compile(r'(?:^|\+)(?:WP-?IconicSymbols|ZapfDingbats|Dingbats|Wingdings|Webdings)',
                          re.IGNORECASE)


def _dingbat(span):
    return bool(DINGBAT_FONT.search(span.get('font') or '')) and bool(span['text'].strip())


INNER_GAP = re.compile(r'\S(\s{6,})\S')
# A page with VISIBLE_INK dark pixels (_pixels) counts as "has visible ink"
# even if get_text() is empty: the scanned-PDF case.


def page_has_visible_content(page):
    """True if the page has an image or enough ink to not be blank."""
    if page.get_images():
        return True
    pix = page.get_pixmap(dpi=72)
    return dark_pixels(pix.samples, pix.n) >= VISIBLE_INK
# Write/find/say candidates: the reader may have to write, hand over, or
# search for these. Flag them; do not auto-passthrough (that decision is
# the mapping author's).
QUOTED = re.compile(r'[“"]([^”"]{3,80})[”"]')
FORM_NAME = re.compile(
    r'\b(?:Form|Schedule|Attachment|Exhibit)\s+[A-Z0-9][-A-Z0-9./]*\b')
URL_EMAIL = re.compile(
    r'https?://[^\s]+|\b[\w.+-]+@[\w.-]+\.\w{2,}\b', re.IGNORECASE)


def write_find_say_hits(text):
    """Return (kind, snippet) pairs that usually must stay verbatim."""
    hits = []
    for m in QUOTED.finditer(text):
        hits.append(('quoted', m.group(1)))
    for m in FORM_NAME.finditer(text):
        hits.append(('form-name', m.group(0)))
    for m in URL_EMAIL.finditer(text):
        hits.append(('url-or-email', m.group(0)))
    return hits


def raw_char_lines(page):
    """[[char, ...], ...] per line of the annotation-free text page."""
    lines = []
    for b in page_rawdict_without_annots(page)['blocks']:
        if b.get('type') != 0:
            continue
        for ln in b.get('lines', []):
            chars = [c for sp in ln.get('spans', []) for c in sp.get('chars', [])]
            if chars:
                lines.append(chars)
    return lines


# The same character at the same place in two readings of one span, to this many points.
ALIGN_TOLERANCE = 0.02


def span_key(span):
    """A span's identity in either reading of a page: origin, font, size."""
    return (round(span['origin'][0], 2), round(span['origin'][1], 2),
            span['font'], round(span['size'], 2))


def pair_glyph(key, width, first_counts, glyph_by_key):
    """The glyph reading of one span, or None when the pairing is in doubt.
    A span pairs only when its key occurs exactly once in each reading and the partner
    holds no U+FFFD. A span with no partner and zero width (a declared-text-only span:
    no glyph under it) pairs with ''. Anything else is doubt."""
    partners = glyph_by_key.get(key, [])
    if first_counts.get(key, 0) == 1 and len(partners) == 1:
        return None if UNMAPPED in partners[0] else partners[0]
    if not partners and width < 0.01:
        return ''
    return None


def slice_members(members, start, end):
    """The member records of g['text'][start:end], offsets relative to start.
    A member wholly inside is kept as it is; one the cut goes through is kept only when it
    is aligned (its glyph reading holds the same characters at the same origins), with the
    matching slice of its glyph; otherwise that part is doubt (glyph None)."""
    out = []
    for lo, hi, glyph, aligned in members:
        if hi <= start or lo >= end:
            continue
        if lo >= start and hi <= end:
            out.append((lo - start, hi - start, glyph, aligned))
            continue
        top = min(hi, end)
        cut = glyph[max(start - lo, 0):top - lo] if aligned and glyph is not None else None
        out.append((max(lo, start) - start, top - start, cut, aligned and cut is not None))
    return out


def glyph_text_of(members, text):
    """The run as its font names its glyphs, or None when any part is in doubt or the member
    records do not cover ``text`` end to end."""
    at, parts = 0, []
    for lo, hi, glyph, _ in members:
        if lo != at or glyph is None:
            return None
        parts.append(glyph)
        at = hi
    return ''.join(parts) if at == len(text) else None


class GlyphReading:
    """One page read twice: as declared (ActualText honoured) and as the fonts name the
    glyphs. Hands out the member record of each declared span."""

    def __init__(self, page, spans):
        self.page = page
        self.counts = {}
        for s in spans:
            key = span_key(s)
            self.counts[key] = self.counts.get(key, 0) + 1
        self.by_key, self.chars = {}, {}
        for origin, font, size, text, width, chars in page_glyph_spans_without_annots(page):
            key = (round(origin[0], 2), round(origin[1], 2), font, round(size, 2))
            self.by_key.setdefault(key, []).append((text, width))
            self.chars.setdefault(key, []).append(chars)
        self.by_key_text = {k: [t for t, _ in v] for k, v in self.by_key.items()}
        self._declared = None

    def _declared_chars(self):
        if self._declared is None:
            self._declared = {}
            for block in page_rawdict_without_annots(self.page)['blocks']:
                if block['type'] != 0:
                    continue
                for line in block['lines']:
                    for s in line['spans']:
                        self._declared.setdefault(span_key(s), []).append(
                            (''.join(c['c'] for c in s['chars']),
                             tuple((c['c'], c['origin'][0], c['origin'][1]) for c in s['chars'])))
        return self._declared

    def aligned(self, span, key):
        """True when the declared span and its partner hold the same number of characters
        at the same origins (within ALIGN_TOLERANCE)."""
        declared = self._declared_chars().get(key, [])
        partners = self.chars.get(key, [])
        if len(declared) != 1 or len(partners) != 1 or declared[0][0] != span['text']:
            return False
        mine, theirs = declared[0][1], partners[0]
        return len(mine) == len(theirs) and all(
            abs(a[1] - b[1]) <= ALIGN_TOLERANCE and abs(a[2] - b[2]) <= ALIGN_TOLERANCE
            for a, b in zip(mine, theirs))

    def member(self, span, lo):
        """(lo, hi, glyph, aligned) for a declared span that starts at offset lo."""
        key = span_key(span)
        text = span['text']
        glyph = pair_glyph(key, span['bbox'][2] - span['bbox'][0], self.counts, self.by_key_text)
        aligned = glyph is not None and (glyph == text or self.aligned(span, key))
        return (lo, lo + len(text), glyph, aligned)


def start_at_first_letter(group, lines, fields):
    """Move a horizontal group that begins with spaces under a form field to
    its first drawn glyph: origin, left edge, text and weight offsets. A radio
    label printed as " Male" started under its own button, and the translation
    was drawn from there (Spanish corpus 2026-10-20, CMS-1490S: nine labels).
    Only spaces under a field move a line: typewriter forms indent every line
    with spaces from the margin, and their paragraph grouping relies on those
    shared origins (HUD-90105-A). False when nothing moved, no field lies under
    the spaces, or the characters cannot be matched. A form can print two
    characters at the same spot (two spaces of different sizes, NY DMV MV-82,
    89.0.23), so a candidate whose following characters do not match the text is
    skipped and the next printed character at the origin is tried.
    """
    text = group['text']
    lead = len(text) - len(text.lstrip())
    if not lead or not text.strip() or group.get('dir', [1.0, 0.0])[:2] != [1.0, 0.0]:
        return False
    ox, oy = group['origin']
    for chars in lines:
        for j, ch in enumerate(chars):
            cx, cy = ch['origin']
            if abs(cx - ox) > 1.0 or abs(cy - oy) > 1.0:
                continue
            seq = ''.join(c['c'] for c in chars[j:j + lead + 1])
            if seq != text[:lead + 1]:
                continue
            first = chars[j + lead]
            y0, y1 = group['bbox'][1], group['bbox'][3]
            if not any(f[0] < first['bbox'][0] and f[2] > ox and f[1] < y1 and f[3] > y0
                       for f in fields):
                return False
            group['origin'] = [first['origin'][0], first['origin'][1]]
            group['bbox'][0] = max(group['bbox'][0], first['bbox'][0])
            group['text'] = text[lead:]
            group['weights'] = [(max(lo - lead, 0), hi - lead, bold)
                                for lo, hi, bold in group['weights'] if hi > lead]
            if 'members' in group:
                group['members'] = slice_members(group['members'], lead, len(text))
            return True
    return False


INNER_LEADER = re.compile(r'([.…]{4,}|_{3,})(?=\s*\S)')
LEADER_LEFT = re.compile(r'[.…]{4,}|_{3,}')
# A gap this many ems wide is more than one word space: a column, not a phrase.
COLUMN_GAP = 0.4


def _group_chars(group, lines):
    """The source characters of a horizontal group, aligned with its text, or None."""
    text = group['text']
    ox, oy = group['origin']
    for chars in lines:
        for j, ch in enumerate(chars):
            cx, cy = ch['origin']
            if abs(cx - ox) > 1.0 or abs(cy - oy) > 1.0:
                continue
            run = chars[j:j + len(text)]
            if ''.join(c['c'] for c in run) != text:
                # Another line's character printed within a point of this origin (a
                # rule drawn as the letter "I" beside the first word, FL HSMV 82040)
                # is not this line: keep looking (89.0.22; it used to end the search,
                # and the line was then read as having no characters at all).
                continue
            return run
    return None


def split_at_field_leaders(group, lines, fields):
    """Cut a horizontal group after each inner leader run that a form field covers,
    so the words after it are their own segment with their own room. "Name: ....
    Mobile #: ...." on the Ready.gov card, and the typed utility rows of
    HUD-90105-A, were one run each: drawn whole, the longer translation covered
    the next field, and the safety net kept the whole line in the source
    language. Returns the pieces, or [group] when nothing is cut.
    """
    if group.get('drawing') or group.get('dir', [1.0, 0.0])[:2] != [1.0, 0.0]:
        return [group]
    text = group['text']
    cuts = []
    chars = None
    y0, y1 = group['bbox'][1], group['bbox'][3]
    for m in INNER_LEADER.finditer(text):
        if chars is None:
            chars = _group_chars(group, lines)
            if chars is None:
                return [group]
        lx0, lx1 = chars[m.start()]['bbox'][0], chars[m.end() - 1]['bbox'][2]
        if not any(f[0] < lx1 and f[2] > lx0 and f[1] < y1 and f[3] > y0 for f in fields):
            continue
        nxt = m.end()
        while nxt < len(text) and text[nxt].isspace():
            nxt += 1
        # Only between labels: the words before the blank end a label (a colon, or
        # nothing but the blank) and the words after it start one (not a lowercase
        # word, and not punctuation such as a date's "/"; "#:" is a label). A blank
        # inside a sentence ("are ____, referred to as the") stays whole: cut there,
        # it would go to the model as fragments.
        # With no label before the blank, only a table column (a gap wider than one
        # space after the blank) is cut: "____ District of ____" is one phrase whose
        # blank the model moves ("Distrito ____ de ____"). A word with that gap on
        # both sides of a blank is a column too ("____  Case number  ____", B101, where
        # the words drawn with their blanks landed on a field), and so is a label that
        # ends the line after its blank ("____ When").
        wide = COLUMN_GAP * group['size']
        before = text[cuts[-1][1] if cuts else 0:m.start()].strip()
        column = chars[nxt]['bbox'][0] - chars[m.end() - 1]['bbox'][2] >= wide
        head = text[nxt]
        last = m.start() - 1
        while last > 0 and text[last].isspace():
            last -= 1
        if (head.islower() or not (head.isalnum() or head == '#')
                or (before and not before.endswith(':') and not (
                    column and chars[m.start()]['bbox'][0] - chars[last]['bbox'][2] >= wide))
                or (not before and not column and LEADER_LEFT.search(text, nxt))):
            continue
        cuts.append((m.end(), nxt))
    if not cuts:
        return [group]
    pieces, start = [], 0
    for end, nxt in cuts + [(len(text), None)]:
        piece = dict(group)
        piece['text'] = text[start:end]
        first, last = chars[start], chars[end - 1]
        piece['origin'] = [first['origin'][0], first['origin'][1]]
        piece['bbox'] = [first['bbox'][0] if start else group['bbox'][0], group['bbox'][1],
                         last['bbox'][2] if nxt is not None else group['bbox'][2], group['bbox'][3]]
        piece['weights'] = [(max(lo - start, 0), min(hi, end) - start, bold)
                            for lo, hi, bold in group['weights'] if hi > start and lo < end]
        if 'members' in group:
            piece['members'] = slice_members(group['members'], start, end)
        pieces.append(piece)
        start = nxt if nxt is not None else len(text)
    return pieces


# Where a form field sits inside a sentence. The engine sends it to the model as a
# masked token and gets it back in the place the target language wants; retypeset
# draws the words before it up to the field and the rest after it.
FIELD_MARK = '￼'


def fields_inside(group, lines, fields, core_start=0, core_end=None):
    """(gaps, the text with every fixed point replaced by one FIELD_MARK, leaders,
    glyphs) when form fields sit over only blanks (spaces or underscores) or printed
    marks (characters none of which is a letter or digit, 89.0.22) inside a horizontal
    line, else None. gaps is one [x0, x1] per fixed point, left to right: the piece
    before it ends by x0 - 1.5, the piece after starts at x1 + 1.5. leaders is one
    [x0, x1] per blank (the underscores dropped with it) or None. glyphs is None for a
    blank or [the characters printed under the field, x of the first] for a printed
    mark; the mark's characters stay where they were printed and are not translated.
    A field over a letter or digit is no fixed point. One blank needs words after it
    (IES certificate, 2026-10-24: "by completing ____ online sessions"); the piece
    before it may be empty, at the start of the line or right after a list marker
    (89.0.23). A blank with words only before it is no fixed point. Two or more
    need a letter somewhere in the words left, and a piece at either end of the line
    may be empty (89.0.22). A blank that opens the line ends where the next word
    starts, as a printed mark does, so the words keep their printed x (89.0.23). Two
    fields over one run of blanks with no word between
    them are one blank whose gap spans both; a second field over characters a blank
    already holds is dropped. The dropped run is the characters under the field plus
    the spaces and underscores beside them that the text loses. The band is the
    baseline's, not the bbox: some fonts report a line box several times their size.
    core_start / core_end are the offsets in group['text'] where the line's core begins
    and ends (a list marker before it and a trailing leader after it are not the core):
    a field over the characters outside them is no fixed point (89.0.22).
    """
    text = group['text']
    if core_end is None:
        core_end = len(text)
    if group.get('drawing') or group.get('dir', [1.0, 0.0])[:2] != [1.0, 0.0] or not text.strip():
        return None
    chars = _group_chars(group, lines)
    if chars is None:
        return None
    size, base = group['size'], group['origin'][1]
    y0, y1 = base - size, base + 0.25 * size
    mid = [(c['bbox'][0] + c['bbox'][2]) / 2 for c in chars]
    blanks, taken = [], set()
    for f in fields:
        # On the line: the field covers 0.4 of the band, or 0.4 of its own height lies
        # in it (a tick-box field 4.5 pt tall on a 10 pt line covers 0.37 of the band
        # and its printed box stayed in the words, MDHS GF-900 "Cell [box]Yes [box]No").
        if min(f[3], y1) - max(f[1], y0) < 0.4 * min(y1 - y0, f[3] - f[1]):
            continue
        under = [i for i, m in enumerate(mid) if f[0] <= m <= f[2] and core_start <= i < core_end]
        if not under:
            continue
        inked = [i for i in under if chars[i]['c'].strip()]
        # A letter, a digit, or a mark that belongs to one (a vowel sign): categories
        # L, N and M, so a field over part of a word in any script is no fixed point.
        if any(unicodedata.category(chars[i]['c'][:1] or ' ')[0] in 'LNM' for i in inked):
            continue
        if taken.intersection(under):
            continue
        taken.update(under)
        entry = [under[0], under[-1], f[0], f[2], None]
        if any(chars[i]['c'] != '_' for i in inked):
            # A printed mark (a box, a bullet, a tick): it stays where it was printed
            # and the words go around it. The piece after it starts where the source's
            # next character was, but never inside the field.
            first, last = chars[inked[0]], chars[inked[-1]]
            entry[2] = min(f[0], first['bbox'][0])
            entry[3] = max(f[2], last['bbox'][2])
            # The mark as printed, with the spaces inside it ("( )", "__ / __"), so
            # its last character is redrawn where it was.
            entry[4] = [''.join(chars[i]['c'] for i in range(inked[0], inked[-1] + 1)),
                        round(first['origin'][0], 2)]
        blanks.append(entry)
    if not blanks:
        return None
    blanks.sort(key=lambda b: b[0])
    merged = [blanks[0]]
    for b in blanks[1:]:
        if (merged[-1][4] is None and b[4] is None
                and not text[merged[-1][1] + 1:b[0]].strip('_ ')):
            merged[-1][1] = b[1]
            merged[-1][2] = min(merged[-1][2], b[2])
            merged[-1][3] = max(merged[-1][3], b[3])
        else:
            merged.append(b)
    # A piece of words owns the room its ink already takes: where the source printed a
    # word right up to a fixed point, or right after one, the room ends and starts at
    # that ink, not 1.5 pt inside it. Without this a line could not hold its own
    # source words, and one such line kept a whole form as printed (FL HSMV 82040,
    # "Ft.___ In": the field starts 0.3 pt after "Ft.").
    # Beside a blank the underscores are the blank's own writing line: they are
    # dropped with it and come back as its leader. Beside a printed mark they are the
    # line's own print and stay in the words (review V1 S3: "Age ____ [box] Male"
    # lost its writing line).
    def word(c, b):
        return c['c'].strip() and (b[4] is not None or c['c'] != '_')

    def edge(b):
        return ' ' if b[4] is not None else '_ '
    for k, b in enumerate(merged):
        lo = merged[k - 1][1] + 1 if k else core_start
        hi = merged[k + 1][0] if k + 1 < len(merged) else core_end
        before = next((chars[j] for j in range(b[0] - 1, lo - 1, -1) if word(chars[j], b)), None)
        after = next((chars[j] for j in range(b[1] + 1, hi) if word(chars[j], b)), None)
        if before is not None:
            b[2] = max(b[2], before['bbox'][2] + 1.5)
        if after is not None:
            # A blank that opens the line (no word before it) ends where the next word
            # starts, as a printed mark does: the words stay at their printed x instead
            # of moving back to the field's right edge (89.0.23).
            opens = k == 0 and before is None
            b[3] = (after['bbox'][0] - 1.5 if b[4] is not None or opens
                    else min(b[3], after['bbox'][0] - 1.5))
    pieces, prev_end = [], core_start
    for k, b in enumerate(merged):
        piece = text[prev_end:b[0]].rstrip(edge(b))
        pieces.append((piece.lstrip(edge(merged[k - 1])) if k else piece).strip())
        prev_end = b[1] + 1
    pieces.append(text[prev_end:core_end].lstrip(edge(merged[-1])).strip())
    words = ''.join(pieces)
    if not any(ch.isalpha() for ch in words):
        return None
    # One blank is a fixed point when words follow it; the piece before it may be empty
    # (the start of the line, or right after a list marker). Words only before it: the
    # field is the line's right wall, not a fixed point (89.0.23).
    if len(merged) == 1 and merged[0][4] is None and not pieces[1]:
        return None
    leaders = []
    for b in merged:
        if b[4] is not None:
            leaders.append(None)
            continue
        tail = text[b[1] + 1:core_end]
        dropped = chars[max(core_start, len(text[:b[0]].rstrip('_ '))):
                        b[1] + 1 + len(tail) - len(tail.lstrip('_ '))]
        bars = [c['bbox'] for c in dropped if c['c'] == '_']
        leaders.append([round(min(x[0] for x in bars), 2), round(max(x[2] for x in bars), 2)]
                       if bars else None)
    gaps = [[round(b[2], 2), round(b[3], 2)] for b in merged]
    return (gaps, (' ' + FIELD_MARK + ' ').join(pieces).strip(), leaders,
            [b[4] for b in merged])


def run_length(group, lines):
    """Length of a rotated group's source text along its direction, from the
    characters the source drew: origin to the last glyph's origin plus one
    mean advance. retypeset keeps a stamp printed over other text within it
    (CMS-1490S, 2026-10-23). None when the characters cannot be matched.
    """
    ox, oy = group['origin']
    dx, dy = group['dir'][:2]
    for chars in lines:
        if not chars:
            continue
        cx, cy = chars[0]['origin']
        if abs(cx - ox) > 1.0 or abs(cy - oy) > 1.0:
            continue
        along = [(c['origin'][0] - ox) * dx + (c['origin'][1] - oy) * dy for c in chars]
        if len(along) < 2 or along[-1] <= 0:
            return None
        return round(along[-1] + along[-1] / (len(along) - 1), 2)
    return None


def label_end(group, upto, lines):
    """Right edge of the ink of the group's first ``upto`` characters (its
    label before the leaders), from the characters the source drew. retypeset
    keeps a longer label off a field that starts after it. None when the
    characters cannot be matched.
    """
    text = group['text']
    ox, oy = group['origin']
    for chars in lines:
        for j, ch in enumerate(chars):
            cx, cy = ch['origin']
            if abs(cx - ox) > 1.0 or abs(cy - oy) > 1.0:
                continue
            k = j
            while k < len(chars) and chars[k]['c'].isspace():
                k += 1
            body = text.strip()
            if ''.join(c['c'] for c in chars[k:k + upto]) != body[:upto]:
                return None
            inked = [c['bbox'][2] for c in chars[k:k + upto] if not c['c'].isspace()]
            return round(max(inked), 2) if inked else None
    return None


def body_offset(group, marker, gap, core, lines):
    """Distance from the group's origin to the first glyph of the core,
    along the line direction, measured from the characters the source
    drew (row 23). None when the characters cannot be matched, in which
    case retypeset falls back to Helvetica's advance for marker + gap.
    """
    if not (marker and core):
        return None
    ox, oy = group['origin']
    dx, dy = (group.get('dir') or [1.0, 0.0])[:2]
    want = marker + gap + core[0]
    for chars in lines:
        for j, ch in enumerate(chars):
            cx, cy = ch['origin']
            if abs(cx - ox) > 1.0 or abs(cy - oy) > 1.0:
                continue
            k = j
            while k < len(chars) and chars[k]['c'].isspace():
                k += 1
            seq = ''.join(c['c'] for c in chars[k:k + len(want)])
            if seq != want:
                return None
            body = chars[k + len(marker) + len(gap)]
            bx, by = body['origin']
            return round((bx - ox) * dx + (by - oy) * dy, 2)
    return None


def merge_candidate_warnings(segments):
    """Suggest wrapped-paragraph merges. Never apply them automatically."""
    warnings = []
    by_page = {}
    for s in segments:
        if s['passthrough']:
            continue
        by_page.setdefault(s['page'], []).append(s)
    ender = re.compile(r'[.!?…:;]$')
    for page, segs in by_page.items():
        segs = sorted(segs, key=lambda s: (s['origin'][1], s['origin'][0]))
        run = []
        def flush():
            if len(run) >= 2:
                warnings.append({
                    'kind': 'merge-candidate',
                    'page': page,
                    'ids': [s['id'] for s in run],
                    'why': 'possible wrapped paragraph — declare a merge in '
                           'translations.json if these lines are one unit; '
                           'do not auto-merge (sibling list items share x); '
                           'a longer target may need a "box" you choose',
                    'lines': [s['text'].strip() for s in run],
                })
        for s in segs:
            if not run:
                run = [s]
                continue
            prev = run[-1]
            same_col = abs(s['origin'][0] - prev['origin'][0]) < 4
            dy = s['origin'][1] - prev['origin'][1]
            stacked = 0.5 < dy < max(prev['size'], s['size']) * 2.2
            prev_open = not ender.search(prev['core'].rstrip())
            if same_col and stacked and prev_open:
                run.append(s)
            else:
                flush()
                run = [s]
        flush()
    return warnings


NARROW_WIDTH = 90.0
NARROW_RUN = 3


def narrow_column_warnings(segments):
    """Warn on >=3 stacked short cores in a skinny column. Never merge them.

    Pay-stub boxes and label stacks are many one-word cores at the same x
    with a bbox about one word wide. merge_candidate_warnings only fires on
    *open sentences*, so a stack of short labels never trips it and the
    author translates each fragment independently -- the box turns to
    crumbs. Warn; the author decides whether one override with a max_width
    is right. Merging by geometry would swallow sibling list items, which
    is why this stays a warning.
    """
    warnings = []
    by_page = {}
    for s in segments:
        if s['passthrough']:
            continue
        if s['bbox'][2] - s['bbox'][0] >= NARROW_WIDTH:
            continue
        by_page.setdefault(s['page'], []).append(s)
    for page, segs in sorted(by_page.items()):
        segs = sorted(segs, key=lambda s: (s['bbox'][0], s['origin'][1]))
        run = []

        def flush():
            if len(run) >= NARROW_RUN:
                warnings.append({
                    'page': page,
                    'kind': 'narrow-column',
                    'ids': [s['id'] for s in run],
                    'width': round(max(s['bbox'][2] - s['bbox'][0]
                                       for s in run), 2),
                    'why': 'stacked cores share a column narrower than '
                           f'{NARROW_WIDTH:g} pt; translating each line on '
                           'its own breaks the box. Consider one merge, or '
                           'one override with max_width. Not auto-merged',
                    'lines': [s['core'] for s in run],
                })

        for s in segs:
            if not run:
                run = [s]
                continue
            prev = run[-1]
            same_col = abs(s['bbox'][0] - run[0]['bbox'][0]) < 4
            dy = s['origin'][1] - prev['origin'][1]
            stacked = 0.5 < dy < max(prev['size'], s['size']) * 2.2
            if same_col and stacked:
                run.append(s)
            else:
                flush()
                run = [s]
        flush()
    return warnings


def _catalog_key(doc, key):
    """(type, value) of a catalog key, or ('null', '') when absent."""
    try:
        cat = doc.pdf_catalog()
        if not cat:
            return 'null', ''
        kind, val = doc.xref_get_key(cat, key)
        return kind, val
    except Exception:
        return 'null', ''


def _is_marked(doc):
    kind, val = _catalog_key(doc, 'MarkInfo')
    return kind != 'null' and 'Marked' in str(val) and 'true' in str(val)


def _has_struct_tree(doc):
    kind, _ = _catalog_key(doc, 'StructTreeRoot')
    return kind != 'null'


def document_strings(src):
    """Document-level translatable text: /Lang, /Title and outline titles.

    None of this is page text, so strip-and-retypeset never touches it: an
    output keeps the English /Title in the window caption, the source
    /Lang for screen readers and hyphenation, and an untranslated
    bookmark tree. All three are visible to the reader and to assistive
    technology.
    """
    doc = pymupdf.open(src)
    try:
        meta = doc.metadata or {}
        try:
            lang = doc.language or ''
        except Exception:
            lang = ''
        toc = []
        for entry in doc.get_toc(simple=True) or []:
            if len(entry) >= 2 and str(entry[1]).strip():
                toc.append(str(entry[1]))
        return {
            'lang': lang,
            'title': (meta.get('title') or '').strip(),
            'subject': (meta.get('subject') or '').strip(),
            'keywords': (meta.get('keywords') or '').strip(),
            'outline': toc,
            'marked': _is_marked(doc),
            'struct_tree': _has_struct_tree(doc),
        }
    finally:
        doc.close()


RIGHT_EDGE_TOL = 1.5
RIGHT_LEFT_SPREAD = 4.0
# A label sits against the thing to its right by about one letter; column
# gutters are two ems or more. Measured on seventeen real documents
# (dev/wild/ANALYSIS.md): within one em the proposals fall from 1,485 groups
# to 158 and every caption stack on FL-100 survives; at two ems the
# justified columns of the IRS booklet come back.
TUCK_EM = 1.0
# An obstacle counts for a row it overlaps by at least this much of the
# row's height, so a rule that ends above the label does not count.
TUCK_ROW_OVERLAP = 0.3


def page_obstacles(page):
    """Verticals a label can be tucked against: [(x, top, bottom)].

    The left edge of every widget, and every vertical rule or box edge in
    the page's drawings. Segment left edges are added by
    right_alignment_warnings itself, because the next cell's text is an
    obstacle too.
    """
    out = []
    for w in page.widgets():
        r = w.rect
        out.append((r.x0, r.y0, r.y1))
    try:
        drawings = page.get_drawings()
    except Exception:
        drawings = []
    for d in drawings:
        for it in d.get('items', []):
            if it[0] == 'l':
                p, q = it[1], it[2]
                if abs(p.x - q.x) < 1.5 and abs(p.y - q.y) > 4:
                    out.append((p.x, min(p.y, q.y), max(p.y, q.y)))
            elif it[0] == 're':
                r = it[1]
                if r.height > 4:
                    out.append((r.x0, r.y0, r.y1))
                    out.append((r.x1, r.y0, r.y1))
    return out


def _tucked(seg, verticals):
    """True when something starts within TUCK_EM of the segment's right
    edge and overlaps its row."""
    x0, y0, x1, y1 = seg['bbox']
    size = seg.get('size') or 10.0
    h = max(y1 - y0, 1.0)
    for x, top, bottom in verticals:
        if x < x1 - 1.0 or x - x1 > TUCK_EM * size:
            continue
        if bottom < y0 + TUCK_ROW_OVERLAP * h or top > y1 - TUCK_ROW_OVERLAP * h:
            continue
        return True
    return False


def right_alignment_warnings(segments, obstacles=None):
    """Propose cores that look right-aligned. Never applied automatically.

    Only `center` existed, so a right-aligned label grew rightward past its
    original right edge: "Total" at x1 540 became "Gesamt" ending at 555.3,
    over the rule it was tucked against.

    A shared right edge with spread left edges is also the shape of a
    justified paragraph with an indented first line, a hanging indent and
    a table of contents: that shape alone proposed 11,507 segments for
    "right" on the wild corpus (row 21). What makes a label column is what
    it sits against — a rule, a field or the next segment starting within
    one em of the edge — so a group is proposed only when at least half
    its members are tucked like that. `obstacles` maps page ->
    [(x, top, bottom)] from page_obstacles(); every segment's left edge
    counts as well. With nothing to sit against, nothing is proposed.
    """
    warnings = []
    by_page = {}
    all_by_page = {}
    for s in segments:
        all_by_page.setdefault(s['page'], []).append(s)
        if s['passthrough']:
            continue
        by_page.setdefault(s['page'], []).append(s)
    for page, segs in sorted(by_page.items()):
        verticals = list((obstacles or {}).get(page, []))
        verticals.extend((o['bbox'][0], o['bbox'][1], o['bbox'][3])
                         for o in all_by_page.get(page, []))
        buckets = {}
        for s in segs:
            buckets.setdefault(round(s['bbox'][2] / RIGHT_EDGE_TOL), []).append(s)
        for _, group in sorted(buckets.items()):
            if len(group) < 2:
                continue
            lefts = [s['bbox'][0] for s in group]
            if max(lefts) - min(lefts) <= RIGHT_LEFT_SPREAD:
                continue
            tucked = sum(1 for s in group if _tucked(s, verticals))
            if tucked < max(1, (len(group) + 1) // 2):
                continue
            warnings.append({
                'page': page,
                'kind': 'right-aligned',
                'ids': [s['id'] for s in group],
                'right_edge': round(max(s['bbox'][2] for s in group), 2),
                'why': 'these share a right edge but not a left one, and sit '
                       'against a rule, a field or the next segment: a '
                       'right-aligned column. A longer translation anchored '
                       'left grows past that edge — list these cores in "right"',
                'lines': [s['core'] for s in group],
            })
    return warnings


def parse_pages(spec, npages):
    """"2", "1-4", "1-4,9,12-" -> a sorted set of 0-based page indices.

    1-based and inclusive, the way a person reads a page number. An empty
    or missing spec means every page.
    """
    if not spec:
        return set(range(npages))
    out = set()
    for part in str(spec).split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            a, _, b = part.partition('-')
            start = int(a) if a.strip() else 1
            end = int(b) if b.strip() else npages
        else:
            start = end = int(part)
        for n in range(start, end + 1):
            if 1 <= n <= npages:
                out.add(n - 1)
    return out


IMAGE_REVIEW_MIN_AREA = 400.0


def image_region_warnings(doc, wanted):
    """List image regions per page as review items.

    Nothing in this pipeline can translate pixels. A banner, a masthead, a
    seal or a "SAMPLE" stamp with words baked into it survives untouched
    and looks deliberate — the page renders perfectly and every gate is
    green. The reader still meets the source language. Listing the regions
    is the whole fix: a person looks at each one and decides.
    """
    warnings = []
    for pno, page in enumerate(doc):
        if pno not in wanted:
            continue
        for info in page.get_image_info() or []:
            bbox = info.get('bbox')
            if not bbox:
                continue
            x0, y0, x1, y1 = bbox
            if (x1 - x0) * (y1 - y0) < IMAGE_REVIEW_MIN_AREA:
                continue
            warnings.append({
                'page': pno,
                'kind': 'image-region',
                'bbox': [round(v, 2) for v in bbox],
                'why': 'an image this size can carry words (banner, seal, '
                       'stamp, screenshot). Nothing here translates pixels: '
                       'look at it, and tell the user if text stays in the '
                       'source language',
            })
    return warnings


log = logging.getLogger(__name__)


def run_extract(src, outdir, *, typography=False, gap=12.0, pages=None):
    """Extract geometry and unique cores. Silent. Returns an ExtractResult.

    `outdir` is **required**, unlike `extract_segments`'s `outdir='.'`. The
    default there means "wherever this process happens to be", which is the
    same class of defect as `Archive('.')` and the one C1 forbids — a service
    must not have its output location decided by its working directory. The
    old default stays on the loud function, where the CLI depends on it.

    The thinnest of the seven twins, and the plan says so rather than leaving
    the asymmetry to be discovered: `extract_segments` never printed and
    already returned its refusal reasons as data (`unextractable_pages`,
    `invisible_text_pages`). This is a shape adapter so a consumer learns one
    result type instead of one dict schema per stage. The dict is not going
    anywhere — `extract_segments` keeps returning it.
    """
    result = extract_segments(src, outdir=outdir, gap=gap, pages=pages,
                              typography=typography)
    return ExtractResult(
        segments=tuple(result.get('segments') or ()),
        cores=tuple(result.get('cores') or ()),
        warnings=tuple(result.get('warnings') or ()),
        document=result.get('document') or {},
        pages=len(result.get('pages') or ()),
        unextractable_pages=tuple(result.get('unextractable_pages') or ()),
        invisible_text_pages=tuple(result.get('invisible_text_pages') or ()),
        segments_path=result.get('segments_path') or '',
        to_translate_path=result.get('to_translate_path') or '',
        widget_text_path=result.get('widget_text_path') or '',
        widget_text_kept=bool(result.get('widget_text_kept')),
        typography=result.get('typography'),
    )


def bold_runs(raw, weights):
    """The bold runs of a line that mixes weights, as [start, end) offsets into
    ``raw.strip()``; [] when the line is all one weight.

    ``weights`` holds one (start, end, bold) per span, offsets into ``raw``.
    Whitespace has no visible weight: a run reaches from its first bold
    character to its last, across the spaces between bold words, and a line
    whose only regular characters are spaces is not mixed.
    """
    lead = len(raw) - len(raw.lstrip())
    marks = [None] * len(raw)
    for start, end, bold in weights:
        for index in range(start, min(end, len(raw))):
            if not raw[index].isspace():
                marks[index] = bool(bold)
    seen = [mark for mark in marks if mark is not None]
    if all(seen) or not any(seen):
        return []
    runs, start, last = [], None, None
    for index, mark in enumerate(marks):
        if mark is None:
            continue
        if mark and start is None:
            start = index
        elif not mark and start is not None:
            runs.append([start - lead, last + 1 - lead])
            start = None
        last = index
    if start is not None:
        runs.append([start - lead, last + 1 - lead])
    return runs


def extract_segments(src, outdir='.', gap=12.0, pages=None, *, typography=False):
    """Extract geometry + unique cores. Writes segments.json and to_translate.json."""
    os.makedirs(outdir, exist_ok=True)
    doc = pymupdf.open(src)
    wanted = parse_pages(pages, len(doc))
    from .typography import FontWeights, majority_bold
    weights = FontWeights(doc)
    if typography:
        from . import typography as typo
        font_observations = typo.observe_fonts(doc)
        typography_data = {'schema': 1, 'source_sha256': typo.source_digest(src),
                           'options': {'gap': float(gap), 'pages': sorted(wanted)},
                           'page_geometry': typo.page_geometry(doc),
                           'fields': typo.field_identities(doc),
                           'fonts': font_observations['fonts']}
    segments, warnings = [], []
    obstacles = {}
    raw_lines = {}   # page -> character lines, read only where a marker needs one
    field_rects = {}  # page -> widget rects, read only for a line that starts with spaces
    # Every coordinate below is in the unrotated page space get_text uses.
    # A consumer that draws over a render maps a rotated page's coordinates
    # through page.rotation_matrix; these entries say which pages need it.
    rotated_pages = {}
    sid = 0
    for pno, page in enumerate(doc):
        if pno not in wanted:
            continue
        if page.rotation:
            frame = page.rect * page.derotation_matrix
            rotated_pages[str(pno)] = {'rotation': page.rotation,
                                       'width': round(frame.width, 2),
                                       'height': round(frame.height, 2)}
        obstacles[pno] = page_obstacles(page)
        page_blocks = page_textdict_without_annots(page)['blocks']
        reading = GlyphReading(page, [s for b in page_blocks if b['type'] == 0
                                      for ln in b['lines'] for s in ln['spans']])
        for b in page_blocks:
            if b['type'] != 0:
                continue
            for line in b['lines']:
                # Line direction as a unit vector, (1, 0) for ordinary rows.
                # Gap-splitting is a horizontal idea: on a rotated line the
                # x distance between spans means nothing, so a rotated line
                # stays one group.
                ldir = tuple(line.get('dir') or (1.0, 0.0))[:2]
                if len(ldir) != 2:
                    ldir = (1.0, 0.0)
                rotated = abs(ldir[0] - 1.0) > 1e-6 or abs(ldir[1]) > 1e-6
                groups = []
                for s in line['spans']:
                    if not typography and not s['text'].strip() and not groups:
                        continue
                    # A line that starts with glyphs the font cannot map
                    # (a Wingdings bullet extracts as U+FFFD) keeps them
                    # as their own pass-through run. Merged, the whole
                    # list item passed through and shipped in the source
                    # language with no outcome to say so (dogfood
                    # 2026-10-10, flu VIS: eight bullet items).
                    lead_unmapped = (not rotated and bool(groups)
                                     and _unmapped_only(groups[-1]['text'])
                                     and not _unmapped_only(s['text'])
                                     and bool(s['text'].strip()))
                    # A dingbat run and the words beside it never share a
                    # group (DINGBAT_FONT); a space between them joins either.
                    drawing_edge = (not rotated and bool(groups)
                                    and bool(s['text'].strip())
                                    and _dingbat(s) != groups[-1]['drawing'])
                    if groups and not lead_unmapped and not drawing_edge and (
                            rotated
                            or s['bbox'][0] - groups[-1]['bbox'][2] < gap):
                        g = groups[-1]
                        g['members'].append(reading.member(s, len(g['text'])))
                        g['text'] += s['text']
                        # On a +x line each span starts right of the last, so
                        # the first span's left edge is the line's. A line
                        # that advances any other way (upside down, or at
                        # 135 or 225 degrees) puts later spans to the LEFT,
                        # and keeping the first span's edge dropped them.
                        g['bbox'] = [min(g['bbox'][0], s['bbox'][0]) if rotated
                                     else g['bbox'][0],
                                     min(g['bbox'][1], s['bbox'][1]),
                                     max(g['bbox'][2], s['bbox'][2]),
                                     max(g['bbox'][3], s['bbox'][3])]
                        g['weights'].append((len(g['text']) - len(s['text']),
                                             len(g['text']),
                                             weights.bold(s, page)))
                        g['italic'] = g['italic'] or (
                            'Italic' in s['font'] or 'Oblique' in s['font'])
                        if typography:
                            g['spans'].append(s)
                    else:
                        groups.append({
                            'text': s['text'],
                            'bbox': list(s['bbox']),
                            'origin': [s['origin'][0], s['origin'][1]],
                            'size': s['size'],
                            'color': s.get('color', 0),
                            'bold': weights.bold(s, page),
                            'weights': [(0, len(s['text']), weights.bold(s, page))],
                            'italic': ('Italic' in s['font']
                                       or 'Oblique' in s['font']),
                            'dir': [round(ldir[0], 4), round(ldir[1], 4)],
                            'drawing': not rotated and _dingbat(s),
                            # Internal, never written: offsets into 'text' and the
                            # glyph reading of each span (glyph_text).
                            'members': [reading.member(s, 0)],
                            **({'spans': [s]} if typography else {}),
                        })
                if not typography and not rotated and any(
                        INNER_LEADER.search(g['text']) for g in groups):
                    if pno not in field_rects:
                        field_rects[pno] = [tuple(w.rect) for w in page.widgets()]
                    if field_rects[pno]:
                        if pno not in raw_lines:
                            raw_lines[pno] = raw_char_lines(page)
                        groups = [piece for g in groups for piece in
                                  split_at_field_leaders(g, raw_lines[pno], field_rects[pno])]
                for g in groups:
                    if not g['text'].strip():
                        continue
                    # The typography records keep source span offsets, so
                    # only the legacy mapping moves a line to its first letter.
                    if not typography and g['text'][:1].isspace():
                        if pno not in field_rects:
                            field_rects[pno] = [tuple(w.rect) for w in page.widgets()]
                        if field_rects[pno]:
                            if pno not in raw_lines:
                                raw_lines[pno] = raw_char_lines(page)
                            start_at_first_letter(g, raw_lines[pno], field_rects[pno])
                    text = g['text'].strip()
                    m = MARKER.match(text)
                    # `gap` is this function's split threshold; the marker's
                    # whitespace gets its own name. Shadowing it once made
                    # every multi-span line after a list item raise on the
                    # wild corpus while the single-span fixtures stayed green.
                    marker, core, marker_gap = '', text, ''
                    if m:
                        marker = m.group(0).strip()
                        # The whitespace the source printed between marker
                        # and body, verbatim. retypeset re-emits it; until
                        # row 19 it wrote one space whatever the source had,
                        # and a two-space list body moved 3.06 pt left.
                        marker_gap = text[len(marker):m.end()]
                        core = text[m.end():].strip()
                    dm = DOTS.match(core)
                    dots, tail, core_x1 = None, '', None
                    if dm:
                        core, dots, tail = (
                            dm.group(1).strip(), dm.group(2), dm.group(3).strip())
                        if core and not rotated:
                            if pno not in raw_lines:
                                raw_lines[pno] = raw_char_lines(page)
                            core_x1 = label_end(
                                g, len(text) - len(dm.group(2)) - len(dm.group(3)),
                                raw_lines[pno])
                    body_dx = None
                    if marker and core:
                        if pno not in raw_lines:
                            raw_lines[pno] = raw_char_lines(page)
                        body_dx = body_offset(g, marker, marker_gap, core,
                                              raw_lines[pno])
                    run_len = None
                    if rotated:
                        if pno not in raw_lines:
                            raw_lines[pno] = raw_char_lines(page)
                        run_len = run_length(g, raw_lines[pno])
                    in_field = None
                    if not (typography or rotated):
                        if pno not in field_rects:
                            field_rects[pno] = [tuple(w.rect) for w in page.widgets()]
                        # A line needs a look when a field rectangle overlaps its box
                        # (a printed mark under a field has no six spaces or ___ to
                        # show it, 89.0.22).
                        bb = g['bbox']
                        if any(f[0] < bb[2] and f[2] > bb[0] and f[1] < bb[3] and f[3] > bb[1]
                               for f in field_rects[pno]):
                            if pno not in raw_lines:
                                raw_lines[pno] = raw_char_lines(page)
                            # Where the core sits in g['text']: after the marker, and
                            # (for a line that ends in a leader) before the leader run.
                            lead = len(g['text']) - len(g['text'].lstrip())
                            rest = text[m.end():] if m else text
                            core_lo = lead + (m.end() if m else 0) + len(rest) - len(rest.lstrip())
                            core_hi = core_lo + len(dm.group(1).rstrip()) if dm else None
                            in_field = fields_inside(g, raw_lines[pno], field_rects[pno],
                                                     core_lo, core_hi)
                    ink_x1 = None
                    if g.get('dir', [1.0, 0.0])[:2] == [1.0, 0.0] and not g['drawing']:
                        # The page's width in the space retypeset measures in
                        # (its unrotated_frame; not imported, to keep this module
                        # free of retypeset).
                        old_limit = (page.rect * page.derotation_matrix).width - 33.5
                        if g['bbox'][2] > old_limit:
                            if pno not in raw_lines:
                                raw_lines[pno] = raw_char_lines(page)
                            chars = _group_chars(g, raw_lines[pno])
                            ink = [c['bbox'][2] for c in chars or () if c['c'].strip()]
                            if ink:
                                ink_x1 = round(max(ink), 2)
                            elif g['text'] != g['text'].rstrip():
                                # Blanks at the end and no characters to measure
                                # them by: the line claims no room past the margin.
                                ink_x1 = round(min(g['bbox'][2], old_limit), 2)
                        elif (not typography and g['text'] != g['text'].rstrip()
                              and any(f[0] < g['bbox'][2] and f[2] > g['bbox'][0]
                                      and f[1] < g['bbox'][3] and f[3] > g['bbox'][1]
                                      for f in field_rects.get(pno, ()))):
                            # A line whose box takes in the blanks after its last word,
                            # with a field over them: the field is the line's right wall
                            # where the ink ends, not where the blanks end (89.0.22).
                            if pno not in raw_lines:
                                raw_lines[pno] = raw_char_lines(page)
                            chars = _group_chars(g, raw_lines[pno])
                            ink = [c['bbox'][2] for c in chars or () if c['c'].strip()]
                            if ink:
                                ink_x1 = round(max(ink), 2)
                    seg = {
                        'id': sid, 'page': pno,
                        'bbox': [round(v, 2) for v in g['bbox']],
                        'origin': [round(g['origin'][0], 2),
                                   round(g['origin'][1], 2)],
                        'size': round(g['size'], 2),
                        # sRGB int; retypeset re-applies it. Losing this is
                        # how white-on-dark headings turn black-on-dark —
                        # a defect the ink-density gate cannot see.
                        'color': int(g.get('color', 0)),
                        'bold': majority_bold((g['text'][lo:hi], bold)
                                              for lo, hi, bold in g['weights']),
                        'italic': g['italic'],
                        # A line that mixes weights says where its bold runs
                        # are; the line's own 'bold' is its majority weight.
                        **({'bold_runs': runs}
                           if (runs := bold_runs(g['text'], g['weights'])) else {}),
                        # Line direction: retypeset rotates the run about
                        # this origin. Without it a 90-degree side label is
                        # re-typeset flat across the page.
                        'dir': g.get('dir', [1.0, 0.0]),
                        # A rotated run's source length along its direction.
                        **({'run_len': run_len} if run_len is not None else {}),
                        'text': g['text'],
                        # The run as its fonts name its glyphs, only where that
                        # differs from the declared text (ActualText) and every
                        # part of it pairs one to one.
                        **({'glyph_text': gt}
                           if (gt := glyph_text_of(g['members'], g['text'])) is not None
                           and gt != g['text'] else {}),
                        'marker': marker,
                        'gap': marker_gap, 'core': core,
                        **({'body_dx': body_dx} if body_dx is not None else {}),
                        'dots': dots or '', 'tail': tail,
                        # Where the label's ink ended before its leaders.
                        **({'core_x1': core_x1} if core_x1 is not None else {}),
                        # Where the line's ink ends, for a line whose box runs past the
                        # page margin: the room it owns is its ink, not the blanks
                        # after it (a box includes trailing spaces; 89.0.21).
                        **({'ink_x1': ink_x1} if ink_x1 is not None else {}),
                        'passthrough': passes_through(core) or g['drawing'],
                        # retypeset replays a drawing's source glyphs.
                        **({'drawing': True} if g['drawing'] else {}),
                        # A form field inside the sentence: where it sits, and the
                        # text the engine sends with the field as FIELD_MARK.
                        # One entry per blank in field_gaps / field_leaders (89.0.22);
                        # a line with exactly one blank also carries the single-blank
                        # keys field_gap / field_leader (89.0.21).
                        **({'field_gaps': in_field[0], 'field_core': in_field[1],
                            'field_leaders': in_field[2]} if in_field else {}),
                        # A printed mark under a field (a box character): None for a blank,
                        # [characters, x of the first] for a mark; only written when one
                        # fixed point is a mark. Such a line has no single-blank keys.
                        **({'field_glyphs': in_field[3]}
                           if in_field and any(in_field[3]) else {}),
                        **({'field_gap': in_field[0][0]}
                           if in_field and len(in_field[0]) == 1 and not any(in_field[3]) else {}),
                        # The blank's own line the reader writes on, when the gap
                        # was printed as underscores; retypeset refills it (89.0.21).
                        **({'field_leader': in_field[2][0]}
                           if in_field and len(in_field[0]) == 1 and in_field[2][0]
                           and not any(in_field[3]) else {}),
                    }
                    if typography:
                        occurrence_id = f's{sid}'
                        candidates = {font_id: font_observations['fonts'][font_id]
                                      for font_id in font_observations['pages'][pno]}
                        runs = typo.source_runs(g['spans'], occurrence_id, candidates)
                        seg.update({'occurrence_id': occurrence_id, 'style_runs': runs})
                        for run in runs:
                            if run['unresolved']:
                                warnings.append({'kind': 'typography', 'id': sid,
                                                 'page': pno, 'text': g['text'],
                                                 'run_id': run['run_id'],
                                                 'why': ', '.join(run['unresolved'])})
                    if INNER_GAP.search(g['text']):
                        warnings.append({
                            'id': sid, 'page': pno,
                            'kind': 'inner-gap',
                            'text': g['text'][:80],
                            'why': 'run of >=6 spaces inside one span; '
                                   'likely a mid-line gap — use an override',
                        })
                    for kind, snippet in write_find_say_hits(g['text']):
                        warnings.append({
                            'id': sid, 'page': pno,
                            'kind': 'write-find-say',
                            'hit': kind,
                            'text': snippet,
                            'why': 'write/find/say candidate — confirm before '
                                   'translating (reader may have to write, '
                                   'hand over, or search for this)',
                        })
                    segments.append(seg)
                    sid += 1

    unextractable_pages = []
    for pno, page in enumerate(doc):
        if pno not in wanted:
            continue
        if any(s['page'] == pno for s in segments):
            continue
        if page_has_visible_content(page):
            unextractable_pages.append(pno)
            warnings.append({
                'page': pno,
                'kind': 'no-text-layer',
                'why': 'visible ink or an embedded image but no extractable '
                       'text — this looks scanned. Scans are out of scope with or '
                       'without an OCR layer; do not ship an untranslated file',
            })
    # Collected while `doc` is still open, so the source is opened once
    # instead of twice; the warnings are still appended in their original
    # place below, so the order of `result.warnings` is unchanged. The
    # `finally` is why this is safe: the second open it replaced had one, and
    # without it a raising image scan would leave the source handle open.
    try:
        image_warnings = image_region_warnings(doc, wanted)
    finally:
        doc.close()

    warnings.extend(merge_candidate_warnings(segments))
    warnings.extend(narrow_column_warnings(segments))
    warnings.extend(right_alignment_warnings(segments, obstacles))

    # Only the pages asked for are judged; the strip it compares against is
    # still of the whole document, which is what makes the verdicts the same.
    invisible = invisible_text_pages(src, pages=wanted)
    for pno, fraction in invisible:
        warnings.append({
            'page': pno,
            'kind': 'invisible-text',
            'fraction': fraction,
            'why': 'the text layer is invisible (an OCR layer over a scanned '
                   'image, or text hidden under an image): stripping it '
                   'changes nothing the reader sees. The visible words are '
                   'pixels; do not ship',
        })

    document = document_strings(src)
    warnings.extend(image_warnings)

    uniq = {}
    for s in segments:
        if not s['passthrough']:
            uniq[s['core']] = uniq.get(s['core'], 0) + 1
    # The document title and every outline entry are read by the window
    # caption, the bookmarks pane and every screen reader. They are cores.
    for extra in [document['title']] + document['outline']:
        if extra and not passes_through(extra):
            uniq.setdefault(extra, 0)
            uniq[extra] += 1

    seg_path = os.path.join(outdir, 'segments.json')
    to_path = os.path.join(outdir, 'to_translate.json')
    widget_path = os.path.join(outdir, 'widget_text.json')
    widget_text = widget_text_scaffold(src)
    # The author fills widget_text.json in place and passes it back through
    # `pipeline.py init --widget-text`, which extracts again into the same
    # directory. A fresh scaffold written over it would lose every target.
    widget_kept = widget_text_is_authored(widget_path)
    segment_data = {'source': src, 'segments': segments, 'warnings': warnings,
                    'document': document, 'pages': sorted(wanted),
                    'geometry': {'space': GEOMETRY_SPACE,
                                 'rotated_pages': rotated_pages}}
    if typography:
        segment_data['typography'] = typography_data
        typography_data = typo.bind_extraction(segment_data)
        segment_data['typography'] = typography_data
    if not widget_kept:
        with open(widget_path, 'w', encoding='utf-8') as f:
            json.dump(widget_text, f, ensure_ascii=False, indent=1)
    with open(seg_path, 'w', encoding='utf-8') as f:
        json.dump(segment_data, f, ensure_ascii=False, indent=1)
    cores = [{'text': k, 'count': v} for k, v in uniq.items()]
    to_data = {'cores': cores}
    if typography:
        to_data.update(format='typography-1', segments='segments.json',
                       extraction_id=typography_data['extraction_id'])
    with open(to_path, 'w', encoding='utf-8') as f:
        json.dump(to_data, f, ensure_ascii=False, indent=1)
    return {
        'segments': segments,
        'warnings': warnings,
        'cores': cores,
        'document': document,
        'pages': sorted(wanted),
        'unextractable_pages': unextractable_pages,
        'invisible_text_pages': invisible,
        'segments_path': seg_path,
        'to_translate_path': to_path,
        'widget_text': widget_text,
        'widget_text_path': widget_path,
        'widget_text_kept': widget_kept,
        **({'typography': typography_data} if typography else {}),
    }


# What each warning kind asks of the author, printed once with a count.
# The old printout was one line per warning: 2,394 lines on a 126-page
# booklet, 1,093 of them write/find/say hits the skill said to confirm one
# at a time, and the one that mattered scrolled past (dev/wild/ANALYSIS.md
# section 4). Only inner-gap needs an entry each; the rest are decisions
# about a list. Every warning stays in segments.json.
WARNING_ASKS = [
    ('inner-gap', 'one "overrides" entry each, with explicit x per part'),
    ('narrow-column', 'one decision per stack: one merge, or one override with max_width'),
    ('right-aligned', 'a label column tucked against a rule or field: list those cores in "right"'),
    ('image-region', 'look at each; nothing here translates pixels — say what stays in the source language'),
    ('merge-candidate', 'accept in bulk with pipeline.py propose-merges, then delete the sibling-list entries'),
    ('write-find-say', 'confirm the list: each stays verbatim unless listed in allow_translate, and verify fails a dropped one'),
    ('no-text-layer', 'a refusal: the page is a scan'),
    ('invisible-text', 'a refusal: the words the reader sees are pixels'),
]
DEFAULT_MAX_PER_KIND = 10


def print_warning_digest(warnings, max_per_kind=DEFAULT_MAX_PER_KIND):
    """Per-kind counts and what each kind asks, then at most max_per_kind
    lines per kind. Nothing is dropped from the JSON."""
    by_kind = {}
    for w in warnings:
        by_kind.setdefault(w.get('kind') or 'other', []).append(w)
    asks = dict(WARNING_ASKS)
    order = [k for k, _ in WARNING_ASKS if k in by_kind]
    order += sorted(k for k in by_kind if k not in asks)
    log.info(f'WARNINGS: {len(warnings)} in {len(by_kind)} kind(s); every one is in '
          f'segments.json under "warnings" (--max-per-kind N lists more here):')
    width = max(len(k) for k in order)
    for k in order:
        log.info(f'  {k:{width}s} {len(by_kind[k]):5d}  {asks.get(k, "review")}')
    for k in order:
        items = by_kind[k]
        log.info(f'{k}:')
        for w in items[:max_per_kind]:
            preview = (w.get('text') or (w.get('lines') or [''])[0]
                       or w.get('why') or '')
            pid = w.get('id', ','.join(str(i) for i in w.get('ids', [])))
            log.info(f"  p{w['page']} seg {pid} [{k}]: {preview}")
        if len(items) > max_per_kind:
            log.info(f'  … {len(items) - max_per_kind} more {k} in segments.json')


def main(argv=None):
    with console():
        return _main(argv)


def _main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    from ._console import missing_option_value
    missing = missing_option_value(argv, ('--gap', '--outdir', '--pages', '--max-per-kind'))
    if missing:
        log.info(f'usage: {missing} requires a value')
        return 2
    src = argv[0]
    gap = float(_arg(argv, '--gap', 12.0))
    outdir = _arg(argv, '--outdir', '.')
    pages = _arg(argv, '--pages')
    max_per_kind = int(_arg(argv, '--max-per-kind', DEFAULT_MAX_PER_KIND))
    result = extract_segments(src, outdir=outdir, gap=gap, pages=pages,
                              typography='--typography' in argv)
    nseg = len(result['segments'])
    nuniq = len(result['cores'])
    nw = len(result['warnings'])
    nwidget = len(result['widget_text'])
    log.info(f'{nseg} segments, {nuniq} unique strings to translate, '
          f'{nw} warnings -> segments.json / to_translate.json')
    if result['widget_text_kept']:
        log.info(f'kept {result["widget_text_path"]}: it holds authored widget '
              f'text, so no fresh scaffold was written over it (delete it for one)')
    elif nwidget:
        log.info(f'{nwidget} field(s) carry widget text (tooltips, dropdown '
              f'labels, defaults) -> widget_text.json; author each "target" '
              f'and pass it to strip_text.py --widget-text')
    if result['warnings']:
        print_warning_digest(result['warnings'], max_per_kind)
    rc = 0
    if result.get('unextractable_pages'):
        pages = ', '.join(str(p) for p in result['unextractable_pages'])
        log.info(f'FAIL: pages with visible content but no extractable text: {pages}')
        log.info('  This looks scanned. The pipeline cannot translate images, and an '
              'OCR layer would not help (it is refused too); say so.')
        rc = 1
    if result.get('invisible_text_pages'):
        pages = ', '.join(f'{p} ({f:.1%} of text area changes)'
                          for p, f in result['invisible_text_pages'])
        log.info(f'FAIL: pages whose text layer is invisible: {pages}')
        log.info('  This looks like an OCR\'d scan (image + invisible OCR text layer). '
              'The words the reader sees are pixels; strip-and-retypeset would print '
              'the translation over them. This pipeline has no masking mode; do not ship.')
        rc = 1
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
