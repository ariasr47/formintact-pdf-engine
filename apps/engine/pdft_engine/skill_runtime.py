"""Bind the attested placement adapter to one native owner without changing it.

The public site authenticates the adapter's exact source hash and line ranges.
Load its native imports on the owner, then bind its phase entry points before
the service imports them. Provider I/O stays outside the placement phase.
"""
import importlib
from functools import wraps

from pdft_engine import timing
from pdft_engine.native_owner import after_translation, on_native_thread

implementation = on_native_thread(importlib.import_module)("pdft_engine.skill_placement")
observation_scope = on_native_thread(importlib.import_module)(
    "pdf_translate.source_retention"
).observation_scope
implementation.prepare_document_translation = on_native_thread(
    implementation.prepare_document_translation
)
_place_prepared_document = after_translation(implementation.place_prepared_document)


@wraps(_place_prepared_document)
def _place_with_observations(*args, **kwargs):
    # One memory of source observations for every pass of this placement: each pass
    # reads the same source again. `native_owner` copies this context onto the native
    # thread, so the passes there find it; leaving the block frees it, and the next
    # placement starts empty.
    with observation_scope():
        return _place_prepared_document(*args, **kwargs)


implementation.place_prepared_document = _place_with_observations
implementation._run_retypeset_native = on_native_thread(
    timing.timed_pass(implementation._run_retypeset_native)
)


def __getattr__(name):
    return getattr(implementation, name)
