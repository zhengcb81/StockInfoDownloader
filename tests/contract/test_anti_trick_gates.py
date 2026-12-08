"""Enforce the full v2 production scan against the SID owner baseline."""

import json
from pathlib import Path
import sys

from tests.native_process_fixture import native_run


ROOT = Path(__file__).resolve().parents[2]


def test_actual_sid_source_cannot_add_unreviewed_bypasses():
    result = native_run(
        [
            sys.executable, "-B", "-m", "tools.anti_trick_gate_spec",
            "scan", "--root", ".", "--pyproject", "pyproject.toml",
            "--source", "src", "--source", "main.py",
            "--storage", "src/stockinfo_dl/feedback/feedback_action_ledger.py",
            "--machine-entry", "src/stockinfo_dl/cli/company_wiki_adapter_cli.py",
            "--machine-entry", "src/stockinfo_dl/cli/feedback_owner.py",
            "--machine-entry", "src/stockinfo_dl/feedback/feedback_publish.py",
            "--machine-entry", "src/stockinfo_dl/observability/log_probe.py",
            "--root-logger", "stockinfo_dl",
            "--bootstrap-fn", "bootstrap",
            "--log-writer-bool", "emit_durable_event",
            "--log-writer-bool", "emit",
            "--baseline", "tools/s6_source_baseline.json",
            "--strict", "--no-slack",
            "--zero-rule", "AT-11", "--zero-rule", "AT-13", "--zero-rule", "AT-14",
        ],
        cwd=ROOT, capture_output=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["zero_rule_violations"] == []
    assert report["slack_findings"] == []
    assert report["cycle_metrics"] == {
        "cycle_edge_count": 0,
        "cycle_node_count": 0,
        "scc_count": 0,
    }
    assert [
        issue for issue in report["issues"]
        if issue["rule"] in {"AT-11", "AT-13", "AT-14"}
    ] == []


def test_ci_contract_remains_valid():
    result = native_run(
        [
            sys.executable, "-B", "-m", "tools.anti_trick_gate_spec",
            "ci-contract", "--root", ".", "--config", "ci_contract.json",
        ],
        cwd=ROOT, capture_output=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["valid"] is True
    assert report["errors"] == []
