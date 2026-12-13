"""INTERFACE §2.13 / tcq N9: `prepare` reports help_text_chars as the sum of len() over the
distinct help texts sent as items (the library's `widget_only_texts`), and 0 for a form with none.
No PDF is placed and nothing is rasterised: `pipeline.prepare_document_state` and the on-disk codec
are replaced by stand-ins, so only the engine's own counting in `service.prepare` runs. The
de-duplication itself (a repeated help text, or one equal to a line core) is in
skill_placement's `extra_widget_texts`; a real-PDF check of that belongs to the closer."""
from __future__ import annotations

from types import SimpleNamespace

from pdft_engine_contract.wire import PrepareRequest

from pdft_engine import pipeline, prepared_state
from pdft_engine import service as engine_service

JID = "a9" * 16


def _prepare_with(monkeypatch, isolated_job_env, widget_only_texts):
    job_dir = isolated_job_env / f"job-{JID}"
    job_dir.mkdir(parents=True)
    (job_dir / "original.pdf").write_bytes(b"%PDF-1.4\n")
    state = SimpleNamespace(
        requests=[],
        library=SimpleNamespace(
            prepared_document=SimpleNamespace(widget_only_texts=tuple(widget_only_texts))
        ),
    )
    monkeypatch.setattr(pipeline, "prepare_document_state", lambda **_kw: state)
    monkeypatch.setattr(prepared_state, "write", lambda *_a, **_kw: "d" * 64)
    return engine_service.prepare(
        PrepareRequest(
            job_id=JID, pages=[1], target_lang="Spanish", dnt_terms=[], route=pipeline.NATIVE_ROUTE
        )
    )


def test_help_text_chars_is_the_sum_of_distinct_raw_lengths(monkeypatch, isolated_job_env) -> None:
    texts = ["Enter the full legal name.", "  Leave blank if none  "]  # raw: 26 + 23, spaces kept
    resp = _prepare_with(monkeypatch, isolated_job_env, texts)
    assert resp.help_text_chars == 49


def test_a_form_with_no_help_text_is_zero(monkeypatch, isolated_job_env) -> None:
    resp = _prepare_with(monkeypatch, isolated_job_env, [])
    assert resp.help_text_chars == 0
