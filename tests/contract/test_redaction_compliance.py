"""Bind SID's production redactor to the shared 32-vector compliance suite.

The suite lives in the synced ``tools/anti_trick_gate_spec`` copy, so the
production function is the only thing this repository supplies.
"""

from __future__ import annotations

import json
import time

import pytest

from src.stockinfo_dl.observability.logger import redact
from tools.anti_trick_gate_spec.compliance_redaction import (
    BENIGN_CASES,
    REDACTION_VECTORS,
    assert_redaction_compliance,
    evaluate_redaction_compliance,
)


def test_production_redactor_passes_32_vectors_and_4_benign_controls():
    report = assert_redaction_compliance(redact)
    assert (report.passed_vectors, report.total_vectors) == (32, 32)
    assert (report.passed_benign, report.total_benign) == (4, 4)
    assert len(REDACTION_VECTORS) == 32
    assert [case.case_id for case in BENIGN_CASES] == ["B01", "B02", "B03", "B04"]


def test_the_suite_still_detects_a_noop_redactor():
    # Proves the binding is live: an unchanged echo leaks every vector.
    report = evaluate_redaction_compliance(lambda text: text)
    assert not report.passed
    assert len(report.leaked_vectors) == 32


def test_redaction_is_idempotent_across_all_32_vectors_and_v32_stays_valid_json():
    for vec in REDACTION_VECTORS:
        once = redact(vec.sample)
        twice = redact(once)
        assert twice == once, f"{vec.vector_id} was not idempotent: {once!r} -> {twice!r}"

    v32 = next(vec.sample for vec in REDACTION_VECTORS if vec.vector_id == "V32")
    redacted_v32 = redact(v32)
    parsed = json.loads(redacted_v32)
    assert parsed == {"err": "Authorization: <redacted>", "cookie": "<redacted>"}


@pytest.mark.parametrize(
    ("sample", "forbidden"),
    [
        ("Cookie: session_id=synth_c1\r\n  csrftoken=synth_c2", ("synth_c1", "synth_c2")),
        ("Cookie: a=synth_c1\n\tb=synth_c2", ("synth_c1", "synth_c2")),
        ("Cookie:\r\n  session_id=synth_c1", ("synth_c1",)),
        ("Set-Cookie: sid=synth_sc1\r\n  extra=synth_sc2", ("synth_sc1", "synth_sc2")),
        ('Cookie: "first"=synth_c1; second=synth_c2', ("synth_c1", "synth_c2")),
        ('Cookie: "a=1"; session=synth_c2', ("a=1", "synth_c2")),
        ('Set-Cookie: "tok"=synth_sc1; Secure', ("synth_sc1",)),
    ],
)
def test_folded_and_quoted_cookie_headers_never_leak(sample: str, forbidden: tuple[str, ...]):
    redacted = redact(sample)
    for secret in forbidden:
        assert secret not in redacted
    assert redact(redacted) == redacted


def test_folded_cookie_preserves_trailing_unindented_line():
    sample = "Cookie: a=synth_c1\n\tb=synth_c2\nnext independent diagnostic"
    redacted = redact(sample)
    assert "synth_c1" not in redacted and "synth_c2" not in redacted
    assert "next independent diagnostic" in redacted
    assert redact(redacted) == redacted


@pytest.mark.parametrize(
    "sample",
    [
        '{"msg": "Cookie: sid=synth_emb_1", "safe": "keep_me"}',
        '{"msg": "prefix Cookie: sid=synth_emb_1", "safe": "keep_me"}',
    ],
)
def test_embedded_json_cookie_preserves_sibling_fields_and_valid_json(sample: str):
    redacted = redact(sample)
    assert "synth_emb_1" not in redacted
    parsed = json.loads(redacted)
    assert parsed["safe"] == "keep_me"
    assert "<redacted>" in parsed["msg"]
    assert redact(redacted) == redacted


@pytest.mark.parametrize(
    "prose",
    [
        "Basic Understanding",
        "Bearer shares",
        "bearer bond",
        "Basic EPS_2026",
    ],
)
def test_financial_prose_is_not_over_redacted(prose: str):
    assert redact(prose) == prose


@pytest.mark.parametrize(
    ("sample", "secret", "preserved"),
    [
        (
            r"token=secret123\nnormal_field=hello_world",
            "secret123",
            "normal_field=hello_world",
        ),
        (
            r"Authorization: Bearer abc1234567890\nX-Request-Id: req-42",
            "abc1234567890",
            "X-Request-Id: req-42",
        ),
        (
            r"token=secret123\\nnormal_field=hello_world",
            "secret123",
            "normal_field=hello_world",
        ),
        (
            r"token=secret123\n\tmore_secret\nnormal_field=hello_world",
            "more_secret",
            "normal_field=hello_world",
        ),
    ],
)
def test_unindented_escaped_newline_preserves_following_field(
    sample: str, secret: str, preserved: str
):
    redacted = redact(sample)
    assert secret not in redacted
    assert "secret123" not in redacted
    assert preserved in redacted
    assert redact(redacted) == redacted


@pytest.mark.parametrize(
    ("sample", "secret"),
    [
        ("Bearer\n\tsynth_fold_phys_12345", "synth_fold_phys_12345"),
        (r"Bearer\n\tsynth_fold_esc1_12345", "synth_fold_esc1_12345"),
        (r"Bearer\\n\\tsynth_fold_esc2_12345", "synth_fold_esc2_12345"),
        (r"Authorization: Bearer\r\n\tsynth_fold_hdr1_12345", "synth_fold_hdr1_12345"),
        (r"Authorization: Bearer\\r\\n\\tsynth_fold_hdr2_12345", "synth_fold_hdr2_12345"),
    ],
)
def test_folded_bearer_redacted_across_physical_and_escaped_layers(sample: str, secret: str):
    redacted = redact(sample)
    assert secret not in redacted
    assert "<redacted>" in redacted
    assert redact(redacted) == redacted


@pytest.mark.parametrize(
    "payload",
    [
        "a-" * 8000 + "x",
        "Bearer " + "a" * 8000,
        '"' + "a-" * 8000 + 'x"',
        'Cookie: "' + "a" * 8000,
        "Cookie: " + "a=1\r\n  " * 2000,
        '"Cookie:' + " " * 8000,
        "'Cookie:" + " " * 8000,
        '"Set-Cookie:' + " " * 8000,
        "Authorization:" + " " * 8000,
        "token=" + "\\" * 8000 + "n",
    ],
)
def test_redaction_runs_in_linear_time_without_redos(payload: str):
    started = time.perf_counter()
    redact(payload)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    assert elapsed_ms < 100.0, f"redaction took {elapsed_ms:.1f} ms"
