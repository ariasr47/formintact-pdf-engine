"""The third-party court form fixtures (`fl150_print.pdf`, `fl150_fillable.pdf`).

They are kept out of the public engine tree (export manifest, P15-2), so a test that needs one
skips there. In this repository a missing form is an error, never a skip: a silent skip here
would hide a lost fixture.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
# The public engine tree has no `apps/api` (the proprietary package is not exported).
_PUBLIC_TREE = not (Path(__file__).resolve().parents[4] / "apps" / "api").is_dir()


def court_form(name: str) -> Path:
    path = _FIXTURES / name
    if _PUBLIC_TREE and not path.exists():
        pytest.skip(f"{name} is a third-party court form, not part of the public engine tree")
    return path
