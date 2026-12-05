"""Bind SID's production redactor to the shared 32-vector compliance suite.

The suite lives in the synced ``tools/anti_trick_gate_spec`` copy, so the
production function is the only thing this repository supplies.
"""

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
