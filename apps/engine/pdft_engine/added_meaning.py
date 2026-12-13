"""The added-meaning strip step (translation-call-quality E2; SPEC 2.5, AC 58).

The request text asks the model to write every added meaning as ``(= meaning)``. This step
removes the mark before placement, so no matched mark reaches a delivered PDF:

- a span whose meaning holds a digit run is always dropped (an unchecked figure must not print);
- otherwise, where the line fits its room, the ``= `` goes and the meaning stays in plain
  parentheses; where it does not fit, the whole span goes (never the name);
- an ``(=`` the shared pattern does not match is not an added meaning: it prints as written
  and is counted as ``mark_form`` (record only).

A text with no ``(=`` span comes back as the same object: the step is a strict no-op there.
Nothing here logs or returns line text; the log carries counts only.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from pdft_engine_contract.grammar import ADDED_MEANING_RE, MASK_TOKEN_RE

logger = logging.getLogger("pdft_engine.added_meaning")

_DIGIT_RUN = re.compile(r"\d+")
# A dropped span takes the space before it, so the name closes up ("IRS (= x), y" -> "IRS, y").
_SPAN_WITH_LEAD = re.compile(r"\s*" + ADDED_MEANING_RE.pattern)
# A removed foreign token takes the space before it, as a dropped span does.
_TOKEN_WITH_LEAD = re.compile(r"[ \t]*" + MASK_TOKEN_RE.pattern)


@dataclass(frozen=True)
class Stripped:
    text: str
    spans: int          # matched `(= ...)` spans in the input
    kept: bool          # the surviving spans stay as plain parentheses
    mark_form: int      # unmatched "(=" left in the text, printed as written


@dataclass
class MeaningFallback:
    """E-1: the text each kept meaning falls back to when the library refuses its line.

    `lines`: {core: its text with every span removed} for each line whose meanings were kept.
    `groups`: {paragraph index: (stripped text, stripped tagged text or None)} likewise.
    Each entry is popped at most once and never restored, so it can cost at most one round."""

    lines: dict[str, str]
    groups: dict[int, tuple[str, str | None]]

    def __len__(self) -> int:
        return len(self.lines) + len(self.groups)


def has_mark(text: str) -> bool:
    return "(=" in text


def mark_form_count(text: str) -> int:
    return ADDED_MEANING_RE.sub("", text).count("(=")


def _meaning(span: str) -> str:
    return span[2:-1].strip()


def render(text: str, *, keep: bool) -> str:
    """`text` with each matched span turned into plain parentheses (`keep`) or removed.
    A span with a digit run or an empty meaning is removed either way."""

    def swap(match: re.Match[str]) -> str:
        meaning = _meaning(match.group().lstrip())
        if not keep or not meaning or _DIGIT_RUN.search(meaning):
            return ""
        return f" ({meaning})" if match.group()[:1].isspace() else f"({meaning})"

    return _SPAN_WITH_LEAD.sub(swap, text)


_BOLD_TAG = re.compile(r"</?b>")

# AC 58 pin (BUILD-REVIEW-23 M-2): the request text that asks for `(= meaning)` marks. The note
# gate below is what makes those marks safe to ask for, so a test fails when the API's
# REQUEST_TEXT_VERSION moves without this constant moving with it.
GATE_PAIRED_REQUEST_TEXT = "tcq-rt-2"


def added_spans(text: str, source: str) -> list[str]:
    """The matched spans of `text` whose text `source` does not hold (Z-13)."""
    return [m.group() for m in ADDED_MEANING_RE.finditer(text) if m.group() not in source]


def _prints(span: str) -> bool:
    meaning = _meaning(span)
    return bool(meaning) and not _DIGIT_RUN.search(meaning)


def printable_kept_form(text: str, source: str) -> str | None:
    """The kept form of `text` when at least one span the reply added has a meaning that
    prints (not empty, no digit run); else None, and the line is noted (E3-M-2)."""
    if not any(_prints(span) for span in added_spans(text, source)):
        return None
    return render(text, keep=True)


def same_drawn_text(a: str, b: str) -> bool:
    """Equal after bold tags go and every white space folds (E3-M-1)."""
    return " ".join(_BOLD_TAG.sub("", a).split()) == " ".join(_BOLD_TAG.sub("", b).split())


def decide(text: str, fits: Callable[[str], bool] | None) -> bool:
    """True when the meanings may stay as plain parentheses. `fits(candidate)` measures the
    candidate in the line's room; None (room not measurable) drops, which cannot overflow."""
    kept = render(text, keep=True)
    if kept == render(text, keep=False):
        return False
    return fits is not None and fits(kept)


def strip(text: str, fits: Callable[[str], bool] | None) -> Stripped:
    if not has_mark(text):
        return Stripped(text, 0, False, 0)
    spans = len(ADDED_MEANING_RE.findall(text))
    unmatched = mark_form_count(text)
    if not spans:
        return Stripped(text, 0, False, unmatched)
    keep = decide(text, fits)
    return Stripped(render(text, keep=keep), spans, keep, unmatched)


def settle_tokens(masked: str, table: Mapping[str, object]) -> tuple[str, int, int]:
    """Rule T (PLAN-R3 E2-R; review E-2, E-3), on the MASKED reply, before the token
    check and unmask. Inside each matched span:

    - a mask token not in `table` (foreign) is removed: it could only ever print inside a
      meaning, so it never sends the line back to its source text;
    - a span that holds a token of `table` (protected) is replaced by those tokens alone,
      in order (review F-2). Its source figure always prints, and no word or digit of the
      meaning prints, since the API's digits and char_budget checks never read inside a
      span (SPEC 2.5); the line grows by the tokens only, which the API counts (Rule T).

    Returns (text, foreign_removed, protected_spans). A reply with no ``(=`` comes back as
    the same object. No text is logged."""
    if not has_mark(masked):
        return masked, 0, 0
    foreign = protected = 0

    def settle(match: re.Match[str]) -> str:
        nonlocal foreign, protected
        span = match.group()

        def drop(token: re.Match[str]) -> str:
            nonlocal foreign
            if token.group().lstrip() in table:
                return token.group()
            foreign += 1
            return ""

        span = _TOKEN_WITH_LEAD.sub(drop, span)
        own = [token for token in MASK_TOKEN_RE.findall(span) if token in table]
        if own:
            protected += 1
            lead = span[: len(span) - len(span.lstrip())] or (" " if match.start() else "")
            return lead + " ".join(own)
        return span

    return _SPAN_WITH_LEAD.sub(settle, masked), foreign, protected


def line_fit(*, face, room: float, size: float, marker: float = 0.0) -> Callable[[str], bool]:
    """A fit test for one line: its width at full size, marker included, within `room`.
    `face` is a ``fitz.Font`` (``text_length``), as ``rebalance`` measures a heading."""
    return lambda text: marker + face.text_length(text, fontsize=size) <= room


def log_counts(
    *, lines: int, kept: int, dropped: int, mark_form: int,
    foreign_removed: int = 0, protected: int = 0,
) -> None:
    """Counts only (PLAN binding rule 6): never the text of a line or a span."""
    logger.info(
        "added_meaning lines=%d kept=%d dropped=%d mark_form=%d foreign_removed=%d protected=%d",
        lines, kept, dropped, mark_form, foreign_removed, protected,
    )


def log_retried(count: int) -> None:
    """E-1: how many kept meanings the library refused, so the line was placed again
    without its meaning (BX item 5 reads this count). Counts only."""
    logger.info("added_meaning retried=%d", count)
