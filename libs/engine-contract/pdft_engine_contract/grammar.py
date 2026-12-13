"""The mask-token grammar, ONE definition for both processes (moved from masking.py:160-161,193)."""
import re

MARKER_OPEN = "«"
MARKER_CLOSE = "»"
# 2026-12-13 (tcq AC 67): a token name is two lowercase letters (`aa`..`zz`, as before), or three
# or four letters of LONG_ID_LETTERS, so a document never runs out of names (masking.py
# `_slot_id`). A long name holds no vowel, and none of l, r, w, y, which stand as vowels in some
# languages: a quoted word of the source («otro», «con», «oui», «krk») never has a token's shape.
LONG_ID_LETTERS = "bcdfghjkmnpqstvxz"
MASK_TOKEN_RE = re.compile(
    f"{MARKER_OPEN}(?:[a-z]{{2}}|[{LONG_ID_LETTERS}]{{3,4}}){MARKER_CLOSE}")
# translation-call-quality INTERFACE §2.13: the names-and-style paragraph's mark, "(= meaning)", with or
# without a space after "=", and no parenthesis inside. Read by the API request-text builder, the API line
# checks and the engine strip step.
ADDED_MEANING_RE = re.compile(r"\(=\s*[^()]*\)")
