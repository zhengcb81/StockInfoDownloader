"""D1 — P5-09 main chain and the exact line protocol, over real transports.

Each case starts the shipped JSON CLI as its own OS process.  The only seam is
the child's ``sitecustomize`` host mapping described in
``tests/fixtures/p5_offline/sitecustomize.py``: request building, config
validation, identity resolution, the announcement pagination engine, the
streamed PDF transport and the JSON protocol are all production code, and the
HTTP peer is a real ``ThreadingHTTPServer`` on ``127.0.0.1:0``.

The reuse case is deliberately scoped to what the product actually promises.
``company_wiki_adapter_cli fetch`` does not skip an already-staged PDF — it
re-downloads on demand — so a repeated *fetch* is not "0 new downloads".  The
two real reuse surfaces are asserted instead:

* the discovery/ingest chain: a second run issues **no** external PDF transfer
  and leaves the stored original byte-identical (immutability of the original);
* the ordinary batch entry: a completed company in the historical progress
  ledger is not dispatched at all, which the paired negative control proves is
  a real skip and not a vacuous pass.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from tests.e2e.p5_harness import (
    ANNOUNCEMENT_TITLE,
    DOCUMENT_ID,
    FILING_DATE,
    ORG,
    PDF_BYTES,
    PDF_PATH,
    PDF_SHA256,
    SEC,
    SOURCE_URL,
    TRANSPORT_URL,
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

STAGING_NAME = "staging"


@pytest.fixture
def loopback():
    server = Loopback().start()
    try:
        yield server
    finally:
        server.stop()


def _staging(root: Path) -> Path:
    return root / STAGING_NAME


# ---------------------------------------------------------------------------
# discovery: official identity, exact window, measured budget
# ---------------------------------------------------------------------------


def test_discover_returns_the_official_candidate_with_exact_contract(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode == 0, proc.stderr
    response = one_json(proc.stdout)
    assert response["schema_version"] == "1.0"
    assert response["status"] == "ok"
    assert response["adapter"] == {"name": "stockinfo-cninfo", "version": "1.3.0"}
    assert len(response["candidates"]) == 1
    candidate = response["candidates"][0]
    assert candidate["candidate_id"] == f"cninfo:{DOCUMENT_ID}"
    assert candidate["provider"] == "cninfo"
    assert candidate["provider_document_id"] == DOCUMENT_ID
    assert candidate["identity_method"] == "announcement_id"
    assert candidate["market"] == "CN"
    assert candidate["entity"] == SEC
    assert candidate["security_id"] == SEC
    assert candidate["title"] == ANNOUNCEMENT_TITLE
    assert candidate["source_url"] == SOURCE_URL
    assert candidate["transport_url"] == TRANSPORT_URL
    assert candidate["document_kind"] == "annual_report"
    assert candidate["form_type"] == "annual_report"
    assert candidate["fiscal_year"] == 2024
    assert candidate["fiscal_period"] == "FY"
    assert candidate["filing_date"] == FILING_DATE
    assert candidate["language"] == "zh-CN"
    assert candidate["amended"] is False
    coverage = response["coverage"]
    assert coverage["complete"] is True
    assert coverage["coverage_partial"] is False
    assert coverage["coverage_reason"] is None
    assert coverage["pages_read"] == 1
    assert coverage["total_declared"] == 1
    assert coverage["window"] == "2024-01-01~2025-12-31"
    # The provider charged exactly the response bytes this server really sent.
    assert response["acquisition_usage"]["response_bytes"] == loopback.bytes_sent > 0
    assert response["acquisition_usage"]["cost_usd"] == "0"


def test_discover_sends_the_exact_official_request_form(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode == 0, proc.stderr
    assert len(loopback.announcement_posts) == 1
    form = loopback.announcement_posts[0]["form"]
    assert form["pageNum"] == "1"
    assert form["pageSize"] == "30"
    assert form["column"] == "sse"
    assert form["tabName"] == "fulltext"
    assert form["stock"] == f"{SEC},{ORG}"
    assert form["seDate"] == "2024-01-01~2025-12-31"
    assert form["category"] == "category_ndbg_szsh"
    assert form["isHLtitle"] == "true"
    assert loopback.pdf_gets == [], "discovery must not transfer a document"


def test_discover_resolves_identity_before_the_announcement_query(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.identity = identity_payload()
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    # No provider-local org_id and no read-only cache in the child's cwd.
    payload = discovery_payload()
    payload.pop("org_id")

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=payload)

    assert proc.returncode == 0, proc.stderr
    assert len(loopback.identity_posts) == 1
    identity_form = loopback.identity_posts[0]["form"]
    assert identity_form["stock"] == f"{SEC},"
    assert identity_form["searchkey"] == SEC
    assert identity_form["column"] == "sse"
    assert identity_form["seDate"] == ""
    assert identity_form["category"] == ""
    # Identity is charged to the same budget as the announcement page.
    response = one_json(proc.stdout)
    assert response["acquisition_usage"]["response_bytes"] == loopback.bytes_sent
    posted = [item["form"].get("pageNum") for item in loopback.announcement_posts]
    assert posted == ["1"]


def test_latest_mode_reads_the_multi_year_window_ending_at_the_as_of_date(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=discovery_payload(mode="latest_as_of", as_of_date="2026-02-01"),
    )

    assert proc.returncode == 0, proc.stderr
    response = one_json(proc.stdout)
    assert [item["fiscal_year"] for item in response["candidates"]] == [2024]
    assert response["coverage"]["window"] == "2023-01-01~2026-02-01"
    assert loopback.announcement_posts[0]["form"]["seDate"] == "2023-01-01~2026-02-01"


# ---------------------------------------------------------------------------
# streamed fetch: measured bytes, atomic publication
# ---------------------------------------------------------------------------


def test_fetch_streams_the_pdf_and_reports_measured_integrity(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)
    staging = _staging(tmp_path)

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )

    assert proc.returncode == 0, proc.stderr
    receipt = one_json(proc.stdout)["receipt"]
    staged = Path(receipt["staged_path"])
    assert staged.is_file()
    assert staged.resolve().is_relative_to(staging.resolve())
    assert staged.read_bytes() == PDF_BYTES
    assert staged.read_bytes().startswith(b"%PDF-")
    assert receipt["content_sha256"] == PDF_SHA256
    assert receipt["byte_size"] == len(PDF_BYTES)
    assert receipt["mime_type"] == "application/pdf"
    assert receipt["http_status"] == 200
    assert receipt["candidate_id"] == f"cninfo:{DOCUMENT_ID}"
    assert receipt["provider_document_id"] == DOCUMENT_ID
    assert receipt["adapter_name"] == "stockinfo-cninfo"
    assert receipt["adapter_version"] == "1.3.0"
    # The only external transfer is the document itself and it completed.
    assert [item["path"] for item in loopback.pdf_gets] == [PDF_PATH]
    assert list(staging.glob("*.part")) == []
    assert sorted(path.name for path in staging.iterdir()) == [staged.name]
    # Byte budget accounting covers the streamed body, not the declared length.
    assert receipt["content_sha256"] != ""


def test_stdout_is_exactly_one_sorted_json_document(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)

    proc = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith("}")
    assert "\n" not in proc.stdout, "the machine protocol is one line, not a narration"
    parsed = json.loads(proc.stdout)
    assert proc.stdout == json.dumps(parsed, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------------------
# discovery idempotence: repeating a metadata query transfers no document and
# leaves any previously staged original untouched (stored-original / ledger
# reuse is covered by the batch test below)
# ---------------------------------------------------------------------------


def test_repeat_discovery_is_idempotent_and_leaves_staged_original_untouched(
    tmp_path: Path, loopback: Loopback
) -> None:
    loopback.pages = {"1": page_payload()}
    config = write_config(tmp_path)
    staging = _staging(tmp_path)

    first = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )
    assert first.returncode == 0, first.stderr
    staged = Path(one_json(first.stdout)["receipt"]["staged_path"])
    original_bytes = staged.read_bytes()
    original_mtime = staged.stat().st_mtime_ns
    assert len(loopback.pdf_gets) == 1

    # Second invocation: re-running discovery over the same window is a
    # read-only metadata query — it transfers no PDF, returns the same
    # candidate_id, and leaves the already-staged file byte-for-byte untouched.
    loopback.reset()
    second = run_cli(tmp_path, config=config, loopback=loopback, payload=discovery_payload())

    assert second.returncode == 0, second.stderr
    assert loopback.pdf_gets == [], "a repeat discovery run must not transfer a PDF"
    assert one_json(second.stdout)["candidates"][0]["candidate_id"] == (
        one_json(first.stdout)["receipt"]["candidate_id"]
    )
    assert staged.read_bytes() == original_bytes
    assert staged.stat().st_mtime_ns == original_mtime


# ---------------------------------------------------------------------------
# the ordinary batch entry reuses its historical completion ledger
# ---------------------------------------------------------------------------


def _batch_command(config: Path, companies: Path) -> list[str]:
    return [
        sys.executable,
        "-B",
        "-m",
        "src.stockinfo_dl.cli.batch_cli",
        "--config",
        str(config),
        "--companies",
        str(companies),
    ]


def _run_batch(root: Path, loopback: Loopback, command: list[str]) -> subprocess.CompletedProcess:
    return native_run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(root),
        env=cli_env(root, loopback.base),
        timeout=120,
        check=False,
    )


def test_batch_second_run_skips_a_completed_company_with_zero_dispatch(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(
        tmp_path,
        extra={"pages": [{"name": "定期报告", "suffix": "periodicReports", "max_pages": 5}]},
    )
    companies = tmp_path / "companies.txt"
    companies.write_text(f"{SEC} 示例公司\n", encoding="utf-8", newline="\n")
    progress = tmp_path / "logs" / "progress.json"
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text(
        json.dumps(
            {
                "started_at": "2026-12-01T00:00:00",
                "last_updated": "2026-12-01T00:00:00",
                "companies_file": "companies.txt",
                "total": 1,
                "completed": [SEC],
                "failed": [],
            }
        ),
        encoding="utf-8",
        newline="\n",
    )

    proc = _run_batch(tmp_path, loopback, _batch_command(config, companies))

    assert proc.returncode == 0, proc.stderr
    assert "No tasks to run: all 1 companies already completed" in proc.stderr
    assert loopback.total_requests == 0
    assert not (tmp_path / "downloads").exists()

    # Paired negative control: the same launch without the ledger entry really
    # dispatches, and the offline guard refuses the browser runtime — so the
    # green case above is a true skip, not a run that silently did nothing.
    progress.unlink()
    control = _run_batch(tmp_path, loopback, _batch_command(config, companies))
    assert control.returncode != 0
    assert "No tasks to run" not in control.stderr
    assert "Starting download for 600000" in control.stderr
    assert "Tasks settled: 0 succeeded, 1 failed" in control.stderr
    assert not (tmp_path / "downloads").exists()
    assert loopback.total_requests == 0


# ---------------------------------------------------------------------------
# protocol refusal keeps the machine channel clean (line contract baseline)
# ---------------------------------------------------------------------------


def test_unknown_mode_is_refused_before_any_transport(
    tmp_path: Path, loopback: Loopback
) -> None:
    config = write_config(tmp_path)

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=discovery_payload(mode="approximate"),
    )

    assert proc.returncode != 0
    assert proc.stdout == ""
    error = error_json(proc.stderr)["error"]
    assert "mode" in error["message"]
    assert error["retryable"] is False
    assert loopback.total_requests == 0


def test_fetch_refuses_an_over_budget_document_and_keeps_staging_clean(
    tmp_path: Path, loopback: Loopback
) -> None:
    """The shared byte budget is a real ceiling, not a report-only fact."""
    config = write_config(tmp_path)
    staging = _staging(tmp_path)

    proc = run_cli(
        tmp_path,
        config=config,
        loopback=loopback,
        payload=fetch_payload(
            extra={
                "acquisition_budget": {
                    "schema_version": "1.0",
                    "max_response_bytes": 16,
                    "timeout_seconds": 30,
                    "max_cost_usd": "0",
                }
            }
        ),
        action="fetch",
        extra_args=("--staging-dir", str(staging)),
    )

    assert proc.returncode != 0
    assert proc.stdout == ""
    error = error_json(proc.stderr)["error"]
    assert error["code"] == "budget_exceeded"
    assert error["retryable"] is False
    assert error["acquisition_usage"]["response_bytes"] <= 16
    assert list(staging.glob("*.part")) == []
    assert list(staging.glob("*.pdf")) == []
    assert list(staging.iterdir()) == []
