"""Per-item character budgets: the most characters a model item can hold at the shrink floor.

Measured on feat/dogfood-all-ltr (docs/reviews/2026-10-10-fit-experiment.md,
docs/reviews/2026-10-11-blind-prompt-check.md). The formula and constants are the measured ones;
changing any of them needs a new replay (escalate-do-not-substitute). Runs under the caller's
_LIBRARY_LOCK: it opens the PDF with PyMuPDF and calls the pinned library's own width functions.
"""
from __future__ import annotations

import hashlib
import importlib
import math
from pathlib import Path

import pymupdf
from pdf_translate.extract_segments import FIELD_MARK

from pdft_engine.masking import MASK_TOKEN_RE

# The module, not the package's `retypeset` function of the same name: pinned 89.0.23
# internals, guarded by test_fit_budget.
_rt = importlib.import_module("pdf_translate.retypeset")

SAFETY = 0.95
WRAP = 0.9
NEED = 2.0
# A limit this small is always stated, even with room for NEED times the source: a two- or
# three-letter label often grows past twice its length ("To" -> "Hasta", "Gas" -> "Gasolina").
# Measured 2026-12-09 on 18 forms with AI wording (RE-EVALUATION section 10): of 1,074 lines
# sent with no limit, 9 answers were longer than the room, 6 of them with a limit under 10;
# the rule adds a limit to 79 lines, and 73 of those answers already fit.
# Raised from 10 on 2026-12-11 (docs/plans/2026-12-11-limit-per-piece.md, 3.2): on 22 forms
# with AI wording a told limit was kept by 2,449 of 2,455 answers, and 7 short labels told
# nothing overran rooms of 10 to 29 characters. 30 reaches all 7.
SMALL_LIMIT = 30
MERGE_SLOP_W, MERGE_SLOP_H = 1.5, 2.0
MAX_BUDGET = 10000

# Mean advance per character (em) of the role face on real answers in the target language,
# each «xy» counted as "00" (tools/dogfood/fit_budget.py mean_advance, store
# replay-store-bold-rebudget, the values the blind check ran with).
ADVANCE_EM: dict[str, dict[str, float]] = {"es": {"regular": 0.4747, "bold": 0.5017}}
# The face files those numbers were measured on. A different face invalidates them.
ADVANCE_FACES: dict[str, dict[str, str]] = {
    "es": {
        "regular": "b8b1cd33eb50fb86d75842cf20745e671400427113c9d8b3c0555afcdd1f6d5b",
        "bold": "00cbb0080774b052fcd9a5deab1bd9933f33aa36e33302ccef9194e54a9f514c",
    },
}


def line_budget(*, room: float, size: float, adv: float, floor: float) -> int:
    return math.floor(SAFETY * max(room, 0.0) / (floor * size * adv))


def paragraph_budget(*, w: float, h: float, size: float, lead: float, adv: float,
                     floor: float) -> int:
    lines = max(1, math.floor(h / (floor * lead)))
    return math.floor(SAFETY * WRAP * lines * w / (floor * size * adv))


def marker(*, budget: int, source_len: int, token_originals) -> int | None:
    """The [max N] number, or None when the item needs no marker or has no room.
    `token_originals` is (token, original) pairs: a token counts as written, and it is
    4 to 6 characters long (grammar.py)."""
    if budget >= NEED * source_len and budget >= SMALL_LIMIT:
        return None
    n = budget - sum(len(original) - len(token) for token, original in token_originals)
    return n if 1 <= n <= MAX_BUDGET else None


def face_digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _unmasked_len(result) -> int:
    table = result.table
    return len(MASK_TOKEN_RE.sub(
        lambda m: table[m.group(0)].original_text if m.group(0) in table else m.group(0),
        result.masked_text))


def _token_originals(result) -> list[tuple[str, str]]:
    return [(t, result.table[t].original_text)
            for t in MASK_TOKEN_RE.findall(result.masked_text) if t in result.table]


def marker_dx(row: dict) -> float:
    """The advance the library gives a row's list marker at its source size (retypeset
    `marker_adv`): the measured `body_dx`, else Helvetica's `marker + gap`. 0 without one."""
    if not row.get("marker"):
        return 0.0
    body_dx = row.get("body_dx")
    if isinstance(body_dx, (int, float)) and not isinstance(body_dx, bool):
        return float(body_dx)
    gap = row.get("gap")
    face = {(False, False): "helv", (True, False): "hebo",
            (False, True): "heit", (True, True): "hebi"}[
        (bool(row.get("bold")), bool(row.get("italic")))]
    return pymupdf.Font(face).text_length(row["marker"] + (" " if gap is None else gap),
                                          fontsize=float(row["size"]))


def _merge_box(rows) -> dict:
    box = [min(r["bbox"][0] for r in rows), min(r["bbox"][1] for r in rows),
           max(r["bbox"][2] for r in rows), max(r["bbox"][3] for r in rows)]
    return {"bbox": box, "origin": [box[0], box[3]], "core": None, "text": ""}


def _room_meter(doc, rows_by_page: dict[int, list[dict]], merge_boxes: dict[int, list[dict]],
                right_cores):
    """SPEC §2.2 `room` for a line row, before its marker: the library's own limits."""
    frames, widgets, obstacles = {}, {}, {}
    for pno, rows in rows_by_page.items():
        page = doc[pno]
        frames[pno] = _rt.unrotated_frame(page)
        widgets[pno] = [w.rect for w in page.widgets()]
        obstacles[pno] = _rt._legacy_form_obstacles(page, rows + merge_boxes.get(pno, []))

    def slots(row: dict):
        """[(words, room)] of a line the library draws as pieces around its fixed points
        (retypeset, piece_rooms path): one slot before, between and after them, empty ones
        too, or None. That path comes before the library's right-anchored and centred
        draws, so it is read first here too: "Y ___ N" on the Texas DL-14A is
        right-anchored, kept the whole-line limit of 11 and was answered "Sí ___ No" where
        one letter fits after the blank (2026-12-10)."""
        gaps = _rt._field_gaps(row)
        core = row.get("field_core")
        if not (gaps and isinstance(core, str) and core.count(FIELD_MARK) == len(gaps)):
            return None
        pno = row["page"]
        segs = rows_by_page[pno] + merge_boxes.get(pno, [])
        right = _rt._right_limit(frames[pno], row, segs, widgets[pno])
        ox = row["origin"][0]
        if row.get("dots"):
            # A line that ends in a leader: the last piece ends where the leader starts
            # (mirrors leader_geometry() in retypeset's drawing loop).
            end = row["bbox"][2]
            if row.get("tail"):
                tail_w = pymupdf.Font("helv").text_length(row["tail"], fontsize=float(row["size"]))
                end -= tail_w + 2
            label_max = end - ox - 8
            core_x1 = row.get("core_x1")
            if core_x1 is not None:
                y0, y1 = row["bbox"][1], row["bbox"][3]
                for rect in widgets[pno]:
                    if (core_x1 - 3 <= rect.x0 < end
                            and not (rect.y1 < y0 + 1 or rect.y0 > y1 - 1)):
                        label_max = min(label_max, rect.x0 - 1.5 - ox)
            right = min(right, ox + label_max)
        rooms = _rt.piece_rooms(row, ox + marker_dx(row), right)
        found = [(piece.strip(), room_) for piece, (_, room_)
                 in zip(core.split(FIELD_MARK), rooms, strict=False)]
        # A piece with no room at all gives no limit to state (a limit of 0 is sent as none,
        # and one printing would take it from every printing of the line): the whole-line
        # limit stays there.
        kept = [room_ for piece, room_ in found if piece]
        if not kept or min(kept) <= 0:
            return None
        return found

    def pieces(row: dict):
        """(words, rooms) of the slots that hold words, or None (see `slots`)."""
        found = slots(row)
        if found is None:
            return None
        return [w for w, _ in found if w], [r for w, r in found if w]

    def whole(row: dict) -> float:
        """The line's room as one piece, the blank not counted."""
        pno = row["page"]
        segs = rows_by_page[pno] + merge_boxes.get(pno, [])
        if row.get("core") in right_cores:
            lim = 32.0
            for _, box in _rt._row_obstacles(row, segs, None, left=True):
                lim = max(lim, box[2])
            return row["bbox"][2] - (lim + 1.5)
        ox = row["origin"][0]
        right = _rt._right_limit(frames[pno], row, segs, widgets[pno])
        limit = min(right - ox, _rt._legacy_field_limit(row, obstacles[pno]) - ox)
        # A label before its blank ("Borrower Name: ____") ends where the field over
        # the blank starts, as retypeset draws it (89.0.10). Measured to the line's end
        # instead, the model got no [max N] and wrote "Nombre del prestatario:" where
        # only "Prestatario:" fits (HUD-92900-A, 2026-10-25).
        core_x1 = row.get("core_x1")
        if row.get("dots") and isinstance(core_x1, (int, float)):
            y0, y1 = row["bbox"][1], row["bbox"][3]
            for rect in widgets[pno]:
                if (core_x1 - 1 <= rect.x0 < row["bbox"][2]
                        and not (rect.y1 < y0 + 1 or rect.y0 > y1 - 1)):
                    limit = min(limit, rect.x0 - 1.5 - ox)
        return limit

    def room(row: dict) -> float:
        limit = whole(row)
        # A blank inside the sentence ("Y ___ N") is drawn as two pieces, the words before
        # it and the words after it, each in its own room. Told the whole line's room, the
        # model got a limit no answer can use. Count each side: the whole-line room at which
        # a translation that grows evenly still fits its tighter side. Only characters and
        # geometry.
        split = pieces(row)
        if split is not None:
            words, rooms = split
            total = sum(len(w) for w in words)
            limit = min(limit, *(r * total / len(w) for w, r in zip(words, rooms, strict=True)))
        return limit

    room.whole = whole
    room.pieces = pieces
    room.slots = slots
    return room


def _row_budget(room, row: dict, *, adv: float, floor: float) -> int:
    """Characters a line row may hold. A line drawn as two pieces around a blank is counted
    side by side: each side may grow by the factor its tighter side allows, in whole
    characters, and the blank's mark and the spaces beside it take no room. Counted as one
    piece, "Y ___ N" (one letter of room on each side) was told 11 (2026-12-10)."""
    size = float(row["size"])
    split = room.pieces(row)
    if split is None:
        return line_budget(room=room(row) - floor * marker_dx(row), size=size, adv=adv, floor=floor)
    words, rooms = split
    tightest = min(r / len(w) for w, r in zip(words, rooms, strict=True))
    grow = SAFETY * tightest / (floor * size * adv)
    words_n = sum(math.floor(len(w) * grow) for w in words)
    beside = len(row["field_core"]) - sum(len(w) for w in words)
    whole = room.whole(row) - floor * marker_dx(row)
    return min(line_budget(room=whole, size=size, adv=adv, floor=floor), words_n + beside)


def has_geometry(row) -> bool:
    """A row the library can measure: a 4-number bbox and a 2-number origin. A row
    without them (a bare passthrough record) holds no room and is no obstacle."""
    bbox, origin = row.get("bbox"), row.get("origin")
    return (isinstance(bbox, (list, tuple)) and len(bbox) == 4
            and isinstance(origin, (list, tuple)) and len(origin) == 2)


def _rows_by_page(segments) -> dict[int, list[dict]]:
    rows_by_page: dict[int, list[dict]] = {}
    for row in segments:
        if isinstance(row, dict) and has_geometry(row):
            rows_by_page.setdefault(row["page"], []).append(row)
    return rows_by_page


def line_rooms(*, source_pdf: Path, segments, merge_rows, right_cores, rows) -> list[float] | None:
    """The room (marker included) of each of `rows`, measured as the budget measures it;
    `merge_rows` are the (page, rows) of the paragraph groups. None when the PDF does not open."""
    rows_by_page = _rows_by_page(segments)
    merge_boxes: dict[int, list[dict]] = {}
    for pno, group in merge_rows:
        merge_boxes.setdefault(pno, []).append(_merge_box(group))
    try:
        doc = pymupdf.open(str(source_pdf))
    except Exception:  # noqa: BLE001 -- not a PDF this reader opens: nothing to measure
        return None
    try:
        room = _room_meter(doc, rows_by_page, merge_boxes, right_cores)
        return [max(room(row), 0.0) for row in rows]
    finally:
        doc.close()


def field_slots(result) -> tuple[list[str], list[str]] | None:
    """(slots, field tokens) of a masked line: its text before, between and after the tokens
    that stand for form fields, spaces kept, so that slots and tokens in turn give the text
    back. None for a line without such a token."""
    tokens = [t for t in MASK_TOKEN_RE.findall(result.masked_text)
              if t in result.table and result.table[t].original_text == FIELD_MARK]
    if not tokens:
        return None
    slots, rest = [], result.masked_text
    for token in tokens:
        head, _, rest = rest.partition(token)
        slots.append(head)
    return [*slots, rest], tokens


def _has_letter(text: str) -> bool:
    return any(ch.isalpha() for ch in MASK_TOKEN_RE.sub("", text))


def _piece_items(room, rows, result, *, adv: dict[str, float], floor: float):
    """[(piece as sent, its limit)] of a line whose words stand around form fields, or None
    when it is sent whole. The library draws each piece in its own room; told only the sum of
    the rooms, the model put words where none fit and the line stayed in the source language
    (6 of the 9 such lines left on 22 forms, 2026-12-11). A piece with no letter is not sent.
    A piece is never told less than its own source length: that is printed there today."""
    parts = field_slots(result)
    if parts is None:
        return None
    measured = [room.slots(row) for row in rows]
    if any(m is None or len(m) != len(parts[0]) for m in measured):
        return None
    out = []
    for index, slot in enumerate(parts[0]):
        piece = slot.strip()
        if not _has_letter(piece):
            continue
        fits = min(line_budget(room=m[index][1], size=float(row["size"]),
                               adv=adv["bold" if row.get("bold") else "regular"], floor=floor)
                   for m, row in zip(measured, rows, strict=True))
        hidden = sum(len(result.table[t].original_text) - len(t)
                     for t in MASK_TOKEN_RE.findall(piece) if t in result.table)
        out.append((piece, min(max(fits - hidden, len(piece)), MAX_BUDGET)))
    return out or None


def sent_items(masked_texts, **measure) -> tuple[tuple[str, ...], tuple[int | None, ...]]:
    """(texts, budgets) as they go to the model: a line with form fields inside it goes as
    one item per piece (`_piece_items`), everything else as it is. Equal texts are one item,
    as answers are read back by text; it is told the smallest of their limits."""
    budgets, pieces = _measure_items(**measure)
    if not pieces:
        return tuple(masked_texts), budgets
    out: dict[str, int | None] = {}
    for index, whole in enumerate(masked_texts):
        for text, limit in pieces.get(index) or [(whole, budgets[index])]:
            told = [n for n in (out.get(text), limit) if n is not None]
            out[text] = min(told) if told else None
    return tuple(out), tuple(out.values())


def _split_lines(prepared):
    """(masked text, slots, field tokens) of every line that was sent in pieces: it holds
    field tokens and its own text is not among the items."""
    sent = set(prepared.masked_texts)
    for _core, result in prepared.masked:
        if result.masked_text not in sent:
            parts = field_slots(result)
            if parts is not None:
                yield result.masked_text, *parts


def joined_answers(prepared, replies) -> dict[str, str]:
    """`replies` plus, for every line sent in pieces, the answer the whole line would have
    had: each piece's answer in its place, the field tokens between them. A line with an
    unanswered piece gets none, like any line without a reply."""
    out = dict(replies or {})
    for whole, slots, tokens in _split_lines(prepared):
        if whole in out:
            continue
        answer = []
        for slot, token in zip(slots, [*tokens, ""], strict=True):
            piece = slot.strip()
            if _has_letter(piece):
                reply = (replies or {}).get(piece)
                if not reply or not reply.strip():
                    break
                slot = slot.replace(piece, reply.strip(), 1)
            answer += [slot, token]
        else:
            out[whole] = "".join(answer)
    return out


def joined_notes(prepared, notes, own_texts) -> dict[str, str]:
    """Notes on pieces, moved to the lines they were cut from: one note per line, a figures
    note before any other. `own_texts` are the texts that are also items of their own."""
    lines = [(whole, {slot.strip() for slot in slots})
             for whole, slots, _tokens in _split_lines(prepared)]
    cut = set().union(*(pieces for _whole, pieces in lines))
    out = {text: kind for text, kind in notes.items() if text not in cut or text in own_texts}
    for whole, pieces in lines:
        kinds = {notes[piece] for piece in pieces if piece in notes}
        if kinds:
            out[whole] = "figures_mismatch" if "figures_mismatch" in kinds else min(kinds)
    return out


def item_budgets(**measure) -> tuple[int | None, ...]:
    """One budget per item, each line taken whole (see `_measure_items`)."""
    return _measure_items(**measure)[0]


def _measure_items(*, source_pdf: Path, segments, item_sources, right_cores,
                   target_tag: str | None, floor: float,
                   ) -> tuple[tuple[int | None, ...], dict[int, list[tuple[str, int]]]]:
    """One budget per item, aligned with masked_texts, and the pieces of each line that is
    sent in pieces, by item index. `item_sources[i]` is ("paragraph", rows, group) |
    ("line", core, result) | None (widget-only text)."""
    adv = ADVANCE_EM.get(target_tag or "")
    if adv is None:
        return (), {}
    rows_by_page = _rows_by_page(segments)
    merge_boxes: dict[int, list[dict]] = {}
    for source in item_sources:
        if source and source[0] == "paragraph":
            rows, group = source[1], source[2]
            merge_boxes.setdefault(group.subset_page, []).append(_merge_box(rows))
    try:
        doc = pymupdf.open(str(source_pdf))
    except Exception:  # noqa: BLE001 -- not a PDF this reader opens: no budgets, as _layout_plan
        return (), {}
    try:
        room = _room_meter(doc, rows_by_page, merge_boxes, right_cores)

        out: list[int | None] = []
        pieces: dict[int, list[tuple[str, int]]] = {}
        for index, source in enumerate(item_sources):
            if source is None:
                out.append(None)
                continue
            if source[0] == "paragraph":
                rows, group = source[1], source[2]
                size = max(float(r["size"]) for r in rows)
                w = max(r["bbox"][2] for r in rows) - min(r["bbox"][0] for r in rows) + MERGE_SLOP_W
                h = max(r["bbox"][3] for r in rows) - min(r["bbox"][1] for r in rows) + MERGE_SLOP_H
                ys = sorted(r["origin"][1] for r in rows)
                gaps = [b - a for a, b in zip(ys, ys[1:], strict=False) if b - a > 0.5]
                lead = sum(gaps) / len(gaps) if gaps else 1.18 * size
                budget = paragraph_budget(w=w, h=h, size=size, lead=lead,
                                          adv=adv["bold" if group.bold else "regular"], floor=floor)
                result = group.masked
                source_len = _unmasked_len(result)
            else:
                core, result = source[1], source[2]
                occ = [r for rows in rows_by_page.values() for r in rows
                       if r.get("core") == core and not r.get("passthrough")]
                if not occ:
                    out.append(None)  # metadata text: no page room
                    continue
                # The library scales a list marker with its line (GATE Z amendment 2):
                # at the floor it takes floor * marker_dx of the row's room.
                budget = min(_row_budget(room, r, adv=adv["bold" if r.get("bold") else "regular"],
                                         floor=floor) for r in occ)
                source_len = len(core)
                cut = _piece_items(room, occ, result, adv=adv, floor=floor)
                if cut:
                    pieces[index] = cut
            out.append(marker(budget=budget, source_len=source_len,
                              token_originals=_token_originals(result)))
        return tuple(out), pieces
    finally:
        doc.close()
