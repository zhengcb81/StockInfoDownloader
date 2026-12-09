"""D2 — P5-09 startup/configuration refusals land before the first request.

Every case starts the real CLI as its own process with this server bound to
``127.0.0.1:0`` and asserts the refusal is real: a nonzero exit, an empty
machine stdout, the structured failure JSON on stderr, and **zero** HTTP
requests observed by the peer.  The refusal must also be on record: the
rotating text sink under the owner state root and the durable JSONL channel.

The card also asks for "illegal environment variables" as a startup gate.  SID
has none: the only environment-provided values are the owner state root and the
diagnostic log dirs, both read lazily and both treated as diagnostics-only.  The
case below therefore asserts the real contract — an unusable state root cannot
turn into a request, and it never falls back to writing in the real user home —
instead of inventing a gate the product does not have.
"""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from tests.e2e.p5_harness import (
    Loopback,
    discovery_payload,
    error_json,
    home_entries,
    one_json,
    page_payload,
    read_jsonl,
    run_cli,
    write_config,
    write_raw_config,
)


@pytest.fixture
def loopback():
    server = Loopback().start()
    try:
        yield server
    finally:
        server.stop()


def _assert_refused_before_transport(
    proc, loopback: Loopback, *, error_type: str | None = None
) -> dict:
    assert proc.returncode != 0
    assert proc.stdout == "", "a refusal must not emit a success document"
    error = error_json(proc.stderr)["error"]
    if error_type is not None:
        assert error["type"] == error_type
    assert loopback.total_requests == 0, "a startup refusal must not reach the network"
    return error


def test_missing_required_config_is_refused_and_recorded(
    tmp_path: Path, loopback: Loopback
) -> None:
    missing = tmp_path / "absent-config.json"

    proc = run_cli(
        tmp_path,
        config=missing,
        loopback=loopback,
        payload=discovery_payload(),
    )

    error = _assert_refused_before_transport(proc, loopback, error_type="ConfigError")
    assert "not found" in error["message"]
    assert error["retryable"] is False

    # The refusal is on record in both owned sinks.
    text_log = tmp_path / "feedback-state" / "logs" / "adapter.log"
    assert text_log.is_file()
    log_text = text_log.read_text(encoding="utf-8", errors="replace")
    assert "adapter_config_rejected" in log_text
    assert "ConfigError" in log_text
    events = read_jsonl(tmp_path / "diagnostics" / "diagnostics.jsonl")
    assert any(event.get("event") == "entry" for event in events)


def test_unparseable_config_is_refused_before_transport(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_raw_config(tmp_path, '{"save_dir": "downloads",')

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    error = _assert_refused_before_transport(proc, loopback, error_type="ConfigError")
    assert "Cannot parse config file" in error["message"]


@pytest.mark.parametrize(
    ("patch", "fragment"),
    [
        ({"max_retries": -1}, "max_retries"),
        ({"save_dir": ""}, "save_dir"),
        ({"headless": "yes"}, "headless"),
        ({"endpoints": {"base_url": 123}}, "endpoints.base_url"),
        ({"endpoints": {"transport_hosts": []}}, "transport_hosts"),
        ({"download": {"discovery_max_pages": 0}}, "discovery_max_pages"),
    ],
)
def test_invalid_configuration_values_are_refused_with_their_field(
    tmp_path: Path, loopback: Loopback, patch: dict, fragment: str
) -> None:
    config = write_config(tmp_path, extra=patch)

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    error = _assert_refused_before_transport(proc, loopback, error_type="ConfigError")
    assert fragment in error["message"]


def test_unparseable_payload_is_refused_before_transport(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        stdin_text="{not a json payload",
    )

    _assert_refused_before_transport(proc, loopback, error_type="JSONDecodeError")


def test_empty_payload_is_refused_before_transport(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)

    proc = run_cli(tmp_path, config=config, loopback=loopback, stdin_text="")

    _assert_refused_before_transport(proc, loopback, error_type="JSONDecodeError")


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"fiscal_year": None}, "fiscal_year is required"),
        ({"security_id": " "}, "security_id is required"),
        ({"mode": "latest_as_of", "as_of_date": None}, "as_of_date is required"),
        ({"mode": "latest_as_of", "as_of_date": "2026-02-30"}, "as_of_date must be an ISO"),
        ({"fiscal_year": True}, "fiscal_year is required"),
    ],
)
def test_invalid_request_parameters_are_refused_before_transport(
    tmp_path: Path, loopback: Loopback, overrides: dict, fragment: str
) -> None:
    config = write_config(tmp_path)

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=discovery_payload(**overrides),
    )

    error = _assert_refused_before_transport(proc, loopback, error_type="ValueError")
    assert fragment in error["message"]


def test_fetch_without_a_staging_directory_is_refused(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    payload = {
        "adapter_payload_json": json.dumps({"candidate_id": "cninfo:1"}),
        "acquisition_budget": {
            "schema_version": "1.0",
            "max_response_bytes": 1024,
            "timeout_seconds": 30,
            "max_cost_usd": "0",
        },
    }

    proc = run_cli(
        tmp_path, config=config, loopback=loopback, payload=payload, action="fetch"
    )

    error = _assert_refused_before_transport(proc, loopback, error_type="ValueError")
    assert "--staging-dir is required" in error["message"]


def test_unusable_staging_path_is_refused_before_transport(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    blocker = tmp_path / "staging-is-a-file"
    blocker.write_text("not a directory", encoding="utf-8", newline="\n")
    payload = {
        "adapter_payload_json": json.dumps(
            {
                "candidate_id": "cninfo:900001001",
                "provider": "cninfo",
                "provider_document_id": "900001001",
                "identity_method": "announcement_id",
                "market": "CN",
                "entity": "600000",
                "title": "600000 2024年年度报告",
                "source_url": "https://www.cninfo.com.cn/new/disclosure/detail?stockCode=600000",
                "document_kind": "annual_report",
                "form_type": "annual_report",
                "filing_date": "2025-03-20",
                "fiscal_year": 2024,
                "fiscal_period": "FY",
                "language": "zh-CN",
                "amended": False,
                "transport_url": "https://static.cninfo.com.cn/finalpage/x.PDF",
                "security_id": "600000",
            }
        ),
        "acquisition_budget": {
            "schema_version": "1.0",
            "max_response_bytes": 1024,
            "timeout_seconds": 30,
            "max_cost_usd": "0",
        },
    }

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=payload,
        action="fetch",
        extra_args=("--staging-dir", str(blocker)),
    )

    _assert_refused_before_transport(proc, loopback)
    assert blocker.read_text(encoding="utf-8") == "not a directory"


def test_unusable_state_root_environment_cannot_reach_the_network_or_the_home(
    tmp_path: Path, loopback: Loopback
) -> None:
    """The state-root env var is diagnostics-only; it is not a request gate.

    Its value is an unusable path, and the payload is invalid, so the launch is
    refused on the payload — before any HTTP — and the diagnostics path is
    unable to fall back to writing into the real user profile.
    """
    config = write_config(tmp_path)
    blocker = tmp_path / "state-root-blocker"
    blocker.write_text("not a directory", encoding="utf-8", newline="\n")
    before = home_entries()

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        stdin_text="{not a json payload",
        env_extra={"RESEARCH_FEEDBACK_STATE_ROOT": str(blocker / "nested")},
    )

    _assert_refused_before_transport(proc, loopback)
    assert home_entries() - before == set(), "the real user home gained no entry"


def test_a_successful_run_never_writes_into_the_real_user_home(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    before = home_entries()

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode == 0, proc.stderr
    assert one_json(proc.stdout)["status"] == "ok"
    assert home_entries() - before == set()
    # The run's own durable state really landed under the isolated root, which
    # is what keeps the real profile untouched.
    assert (tmp_path / "feedback-state").is_dir()


def test_refusal_log_carries_no_traceback_text_on_the_machine_channel(
    tmp_path: Path, loopback: Loopback
) -> None:
    """stderr is one JSON document; the stack stays in the owned file sink."""
    config = write_raw_config(tmp_path, "{broken")

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode != 0
    assert proc.stdout == ""
    assert not re.search(r"Traceback \(most recent call last\)", proc.stderr)
    assert len([line for line in proc.stderr.splitlines() if line.strip()]) == 1
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "upstream_unavailable"
    assert error["retryable"] is False
