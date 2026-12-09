"""D4 — P5-09 upstream truncation, corruption and malformed responses.

The loopback peer reproduces the real failure shapes: a ``Content-Length`` that
the body never reaches, a 200 header immediately followed by a disconnect, an
HTML challenge page, a non-PDF body served as ``application/pdf``, a 500, and an
unparseable announcement page.  Each case asserts the typed refusal, that no
partial document is published, and that a previously stored original survives
byte-for-byte.

Two local-damage cases are covered too: a corrupted read-only org-id cache (the
provider must degrade to the official query, not fail or trust the cache) and a
torn JSONL tail in the durable channel (earlier bytes preserved, next record
still lands).
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from tests.e2e.p5_harness import (
    PDF_BYTES,
    Loopback,
    cli_env,
    discovery_payload,
    error_json,
    fetch_payload,
    identity_payload,
    one_json,
    page_payload,
    run_cli,
    write_config,
)
from tests.native_process_fixture import native_run


@pytest.fixture
def loopback():
    server = Loopback().start()
    try:
        yield server
    finally:
        server.stop()


def _fetch(tmp_path: Path, loopback: Loopback, config: Path, staging: Path):
    return run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )


def _store_one_original(tmp_path: Path, loopback: Loopback, config: Path, staging: Path) -> Path:
    loopback.pdf_mode = "ok"
    loopback.pdf_body = PDF_BYTES
    proc = _fetch(tmp_path, loopback, config, staging)
    assert proc.returncode == 0, proc.stderr
    staged = Path(one_json(proc.stdout)["receipt"]["staged_path"])
    assert staged.read_bytes() == PDF_BYTES
    return staged


# ---------------------------------------------------------------------------
# document transport faults
# ---------------------------------------------------------------------------


def test_declared_length_truncation_is_rejected_and_the_original_survives(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    staging = tmp_path / "staging"
    original = _store_one_original(tmp_path, loopback, config, staging)
    original_bytes = original.read_bytes()
    original_mtime = original.stat().st_mtime_ns

    loopback.pdf_mode = "truncated_declared"
    proc = _fetch(tmp_path, loopback, config, staging)

    assert proc.returncode != 0
    assert proc.stdout == ""
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "upstream_unavailable"
    assert error["retryable"] is True
    # Only the bytes that really arrived were charged to the budget.
    assert 0 < error["acquisition_usage"]["response_bytes"] <= 500
    assert original.read_bytes() == original_bytes
    assert original.stat().st_mtime_ns == original_mtime
    assert list(staging.glob("*.part")) == []
    assert sorted(path.name for path in staging.iterdir()) == [original.name]


def test_disconnect_after_headers_is_rejected(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    staging = tmp_path / "staging"

    loopback.pdf_mode = "headers_then_drop"
    proc = _fetch(tmp_path, loopback, config, staging)

    assert proc.returncode != 0
    assert proc.stdout == ""
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "upstream_unavailable"
    assert error["retryable"] is True
    assert len(loopback.pdf_gets) == 1
    assert list(staging.glob("*.pdf")) == []
    assert list(staging.glob("*.part")) == []


def test_html_challenge_page_is_rejected(tmp_path: Path, loopback: Loopback) -> None:
    config = write_config(tmp_path)
    staging = tmp_path / "staging"

    loopback.pdf_mode = "html_challenge"
    proc = _fetch(tmp_path, loopback, config, staging)

    assert proc.returncode != 0
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "upstream_unavailable"
    assert "HTML" in error["message"]
    assert list(staging.iterdir()) == []


def test_non_pdf_body_is_rejected_by_the_magic_check(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    staging = tmp_path / "staging"

    loopback.pdf_mode = "non_pdf"
    proc = _fetch(tmp_path, loopback, config, staging)

    assert proc.returncode != 0
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "pdf_magic_invalid"
    assert error["retryable"] is False
    assert "PDF magic" in error["message"]
    assert list(staging.glob("*.pdf")) == []
    assert list(staging.glob("*.part")) == []


def test_upstream_500_is_rejected_as_a_transient_failure(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    staging = tmp_path / "staging"

    loopback.pdf_mode = "http_500"
    proc = _fetch(tmp_path, loopback, config, staging)

    assert proc.returncode != 0
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "upstream_unavailable"
    assert error["retryable"] is True
    assert "500" in error["message"]
    assert list(staging.glob("*.pdf")) == []


# ---------------------------------------------------------------------------
# malformed announcement JSON
# ---------------------------------------------------------------------------


def test_malformed_announcement_json_fails_before_any_document_transfer(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    loopback.page_body = b'{"totalRecordNum": 1, "announcements": ['

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode != 0
    assert proc.stdout == ""
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "schema_drift"
    assert error["retryable"] is False
    assert len(loopback.announcement_posts) == 1
    assert loopback.pdf_gets == []


def test_announcement_json_without_the_declared_total_is_refused(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    loopback.page_body = json.dumps({"announcements": [], "totalpages": 1}).encode("utf-8")

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode != 0
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "schema_drift"
    assert error["retryable"] is False
    assert loopback.pdf_gets == []


# ---------------------------------------------------------------------------
# corrupted local state
# ---------------------------------------------------------------------------


def test_corrupted_org_id_cache_degrades_to_the_official_query(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.identity = identity_payload()
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    cache = tmp_path / "stock_orgid_mapping.json"
    cache.write_text('{"600000": {"orgId": "gshk0001211"', encoding="utf-8", newline="\n")
    payload = discovery_payload()
    payload.pop("org_id")

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=payload)

    assert proc.returncode == 0, proc.stderr
    assert one_json(proc.stdout)["status"] == "ok"
    # The corrupt cache is not trusted and not fatal: the official query ran.
    assert len(loopback.identity_posts) == 1
    assert len(loopback.announcement_posts) == 1
    assert cache.read_text(encoding="utf-8").startswith('{"600000": {"orgId"')
    # Once the configuration loads, the config-declared sink takes over from the
    # entry diagnostic log, so the degradation warning lands there.
    config_log = tmp_path / "logs" / "adapter.log"
    assert "Failed to read org-id cache" in config_log.read_text(
        encoding="utf-8", errors="replace"
    )


def test_torn_jsonl_tail_is_preserved_and_the_next_record_lands(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    diag_dir = tmp_path / "diagnostics"
    diag_dir.mkdir()
    torn = b'{"event":"entry","stage":"arguments","entry":"torn"'
    diagnostics = diag_dir / "diagnostics.jsonl"
    diagnostics.write_bytes(b'{"event":"entry","entry":"first"}\n' + torn)

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode == 0, proc.stderr
    raw = diagnostics.read_bytes()
    # Earlier bytes are untouched; the torn fragment is kept verbatim on its
    # own line and is not swallowed by the record appended after it.
    first_line_end = raw.index(b"\n") + 1
    assert raw[:first_line_end] == b'{"event":"entry","entry":"first"}\n'
    assert raw[first_line_end:].startswith(torn + b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert json.loads(lines[0]) == {"event": "entry", "entry": "first"}
    assert lines[1] == torn.decode("utf-8")
    appended = [json.loads(line) for line in lines[2:] if line.strip()]
    assert appended, "the next durable record must still land"
    assert all(isinstance(item, dict) for item in appended)


def test_corrupted_progress_ledger_starts_fresh_and_reuses_no_ghost(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(
        tmp_path,
        extra={"pages": [{"name": "定期报告", "suffix": "periodicReports", "max_pages": 5}]},
    )
    companies = tmp_path / "companies.txt"
    companies.write_text("600000 示例公司\n", encoding="utf-8", newline="\n")
    progress = tmp_path / "logs" / "progress.json"
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text('{"completed": ["600000"], "failed": ', encoding="utf-8", newline="\n")

    proc = native_run(
        [
            sys.executable, "-B", "-m", "src.stockinfo_dl.cli.batch_cli",
            "--config", str(config), "--companies", str(companies),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(tmp_path),
        env=cli_env(tmp_path, loopback.base),
        timeout=120,
        check=False,
    )

    # The unreadable ledger is discarded, so the company is dispatched (and the
    # offline guard refuses the browser runtime) instead of being skipped.
    assert proc.returncode != 0
    assert "Cannot read progress file" in proc.stderr
    assert "No tasks to run" not in proc.stderr
    assert "Starting download for 600000" in proc.stderr
    rewritten = json.loads(progress.read_text(encoding="utf-8"))
    assert rewritten["completed"] == []
    assert rewritten["failed"] == ["600000"]
    assert loopback.total_requests == 0
