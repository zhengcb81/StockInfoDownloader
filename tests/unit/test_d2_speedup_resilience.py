"""Wave D2 targeted unit tests: CN downloader speedup and transient resilience."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import urllib.error
import urllib.parse

import pytest

from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError
from src.stockinfo_dl.adapters.cninfo_http import CninfoHttpTransport
from src.stockinfo_dl.adapters.cninfo_identity import (
    ENV_ORGID_CACHE_FILE,
    LocalOrgIdCache,
    OrgIdIdentityResolver,
    RuntimeOrgIdCache,
)
from src.stockinfo_dl.adapters.company_wiki_adapter import StockInfoCompanyWikiAdapter
from src.stockinfo_dl.cli import company_wiki_adapter_cli as adapter_cli
from src.stockinfo_dl.cli.adapter_input import decode_discovery
from src.stockinfo_dl.domain import constants as C
from src.stockinfo_dl.domain.disclosure_contract import ADAPTER_VERSION
from src.stockinfo_dl.observability.logger import setup_logger
from src.stockinfo_dl.observability.runtime_steps import implementation_version
from src.stockinfo_dl.ports.acquisition_budget import ProviderAcquisitionBudget
from tests.unit.conftest import ReplayTransport, replay_row


class _FakeHttpResponse:
    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        content_type: str = "application/json",
    ) -> None:
        self._body = body
        self._offset = 0
        self.status = status
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self._body[self._offset :]
        else:
            chunk = self._body[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


# ---------------------------------------------------------------------------
# (a) discovery_since_date narrowing seDate
# ---------------------------------------------------------------------------


def test_discovery_since_date_narrows_latest_se_date(monkeypatch):
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row(
                        "930001001",
                        title="示例公司2025年年度报告",
                        sec_code="600000",
                        org_id="gshk0001211",
                        ms=1774396800000,  # 2026-03-25
                    )
                ],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    request = decode_discovery(
        {
            "entity": "示例公司",
            "security_id": "600000",
            "document_kind": "annual_report",
            "mode": "latest_as_of",
            "as_of_date": "2026-06-01",
            "discovery_since_date": "20260502",
            "org_id": "gshk0001211",
        }
    )
    assert request.discovery_since_date == "2026-05-02"

    adapter = StockInfoCompanyWikiAdapter(None, cninfo_client=CninfoAnnouncementClient())
    _candidates, report = adapter.discover_with_coverage(request)

    assert len(transport.requests) == 1
    assert transport.requests[0]["seDate"] == ["2026-05-02~2026-06-01"]
    assert report.window == "2026-05-02~2026-06-01"


def test_discovery_since_date_rejects_date_after_as_of_date():
    with pytest.raises(ValueError, match="discovery_since_date"):
        decode_discovery(
            {
                "entity": "示例公司",
                "security_id": "600000",
                "document_kind": "annual_report",
                "mode": "latest_as_of",
                "as_of_date": "2026-06-01",
                "discovery_since_date": "2026-06-05",
            }
        )


def test_discovery_since_date_narrows_exact_window(monkeypatch):
    transport = ReplayTransport(
        pages={"1": {"totalRecordNum": 0, "totalpages": 1, "hasMore": False, "announcements": []}}
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2025,
        discovery_since_date="2026-03-01",
    )

    assert len(transport.requests) == 1
    assert transport.requests[0]["seDate"] == ["2026-03-01~2026-12-31"]
    assert report.window == "2026-03-01~2026-12-31"


# ---------------------------------------------------------------------------
# (b) cninfo_http transient retries inside remaining budget
# ---------------------------------------------------------------------------


def test_cninfo_http_post_json_retries_on_503_then_200(monkeypatch):
    calls: list[int] = []
    sleeps: list[float] = []
    ok_body = b'{"totalRecordNum": 0, "announcements": [], "hasMore": false}'

    def fake_urlopen(request, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                url=request.full_url,
                code=503,
                msg="Service Unavailable",
                hdrs=None,
                fp=None,
            )
        return _FakeHttpResponse(ok_body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("src.stockinfo_dl.adapters.cninfo_http.time.sleep", sleeps.append)

    budget = ProviderAcquisitionBudget(max_response_bytes=4096, timeout_seconds=10.0, max_cost_usd="0")
    transport = CninfoHttpTransport(retry_delays=(0.5, 1.5))
    payload = transport.post_json(b"pageNum=1", budget=budget)

    assert payload["totalRecordNum"] == 0
    assert len(calls) == 2
    assert sleeps == [0.5]
    assert budget.response_bytes_used == len(ok_body)


def test_cninfo_http_post_json_retries_transient_waf_html_then_200(monkeypatch):
    calls: list[int] = []
    sleeps: list[float] = []
    waf_html = b"<html><body>Please wait...</body></html>"
    ok_body = b'{"totalRecordNum": 1, "announcements": []}'

    def fake_urlopen(request, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            return _FakeHttpResponse(waf_html, content_type="text/html; charset=utf-8")
        return _FakeHttpResponse(ok_body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("src.stockinfo_dl.adapters.cninfo_http.time.sleep", sleeps.append)

    transport = CninfoHttpTransport(retry_delays=(0.5, 1.5))
    payload = transport.post_json(b"pageNum=1")

    assert payload["totalRecordNum"] == 1
    assert len(calls) == 2
    assert sleeps == [0.5]


def test_cninfo_http_fetch_pdf_retries_503_and_preserves_single_pass_integrity(
    monkeypatch, tmp_path: Path
):
    pdf = b"%PDF-1.7\n" + b"a" * (C.MIN_FILE_SIZE + 64)
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_urlopen(request, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                url=request.full_url,
                code=503,
                msg="Service Unavailable",
                hdrs=None,
                fp=None,
            )
        return _FakeHttpResponse(pdf, content_type="application/pdf")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("src.stockinfo_dl.adapters.cninfo_http.time.sleep", sleeps.append)

    fetched = CninfoHttpTransport(retry_delays=(0.5, 1.5)).fetch_pdf(
        "https://static.cninfo.com.cn/finalpage/2026-03-25/12345.PDF",
        tmp_path,
        expected_filename="report.pdf",
    )

    assert len(calls) == 2
    assert sleeps == [0.5]
    assert fetched.path == tmp_path / "report.pdf"
    assert fetched.byte_size == len(pdf)
    assert fetched.sha256 == hashlib.sha256(pdf).hexdigest()
    assert list(tmp_path.glob("*.part")) == []


def test_cninfo_http_does_not_sleep_or_retry_past_tight_budget(monkeypatch):
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_urlopen(request, timeout=None):
        calls.append(1)
        raise urllib.error.HTTPError(
            url=request.full_url,
            code=503,
            msg="Service Unavailable",
            hdrs=None,
            fp=None,
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("src.stockinfo_dl.adapters.cninfo_http.time.sleep", sleeps.append)

    budget = ProviderAcquisitionBudget(max_response_bytes=4096, timeout_seconds=0.2, max_cost_usd="0")
    transport = CninfoHttpTransport(retry_delays=(0.5, 1.5))

    with pytest.raises(CninfoApiError) as exc_info:
        transport.post_json(b"pageNum=1", budget=budget)

    assert exc_info.value.http_status == 503
    assert len(calls) == 1
    assert sleeps == []


# ---------------------------------------------------------------------------
# (c) orgId runtime cache hit avoiding duplicate lookup
# ---------------------------------------------------------------------------


def test_orgid_runtime_cache_hit_avoids_duplicate_official_lookup(monkeypatch, tmp_path: Path):
    cache_file = tmp_path / "runtime" / "orgid_cache.json"
    monkeypatch.setenv(ENV_ORGID_CACHE_FILE, str(cache_file))
    identity_calls = 0

    def fake_urlopen(request, timeout=None):
        nonlocal identity_calls
        params = urllib.parse.parse_qs((request.data or b"").decode("utf-8"), keep_blank_values=True)
        assert "searchkey" in params
        identity_calls += 1
        body = json.dumps(
            {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row("940001001", sec_code="600519", org_id="gshk0000519")
                ],
            }
        ).encode("utf-8")
        return _FakeHttpResponse(body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    empty_local = LocalOrgIdCache(mapping_file=tmp_path / "missing_legacy.json")

    # First resolver misses cache, queries CNINFO once, and persists to runtime cache.
    first = OrgIdIdentityResolver(
        client=CninfoAnnouncementClient(),
        cache=empty_local,
        runtime_cache=RuntimeOrgIdCache(),
    )
    assert first.resolve_org_id("600519") == "gshk0000519"
    assert identity_calls == 1
    assert cache_file.is_file()
    assert json.loads(cache_file.read_text(encoding="utf-8")) == {
        "600519": {"orgId": "gshk0000519"}
    }

    # Second fresh resolver (simulating subsequent semi-annual/quarterly CLI call)
    # hits the runtime cache with zero HTTP identity queries.
    second = OrgIdIdentityResolver(
        client=CninfoAnnouncementClient(),
        cache=empty_local,
        runtime_cache=RuntimeOrgIdCache(),
    )
    assert second.resolve_org_id("600519") == "gshk0000519"
    assert identity_calls == 1


def test_orgid_runtime_cache_unwritable_path_degrades_gracefully(monkeypatch, tmp_path: Path):
    blocker = tmp_path / "blocked"
    blocker.write_text("file-not-dir", encoding="utf-8")
    monkeypatch.setenv(ENV_ORGID_CACHE_FILE, str(blocker / "cache.json"))

    def fake_urlopen(request, timeout=None):
        body = json.dumps(
            {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row("940001002", sec_code="600519", org_id="gshk0000519")
                ],
            }
        ).encode("utf-8")
        return _FakeHttpResponse(body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    resolver = OrgIdIdentityResolver(
        client=CninfoAnnouncementClient(),
        cache=LocalOrgIdCache(mapping_file=tmp_path / "missing_legacy.json"),
    )
    assert resolver.resolve_org_id("600519") == "gshk0000519"


# ---------------------------------------------------------------------------
# (d) static code_version without walking repo files
# ---------------------------------------------------------------------------


def test_static_implementation_version_does_not_walk_repo(monkeypatch):
    implementation_version.cache_clear()

    def forbid_rglob(self, pattern):
        raise AssertionError(f"implementation_version must not walk repo files: {pattern}")

    monkeypatch.setattr(Path, "rglob", forbid_rglob)
    version = implementation_version()

    assert version == f"src-{ADAPTER_VERSION}"
    assert version.startswith("src-")


# ---------------------------------------------------------------------------
# (e) logger skips per-line iterdir() unless size rollover is triggered
# ---------------------------------------------------------------------------


def test_file_logger_skips_iterdir_when_below_rollover_threshold(monkeypatch, tmp_path: Path):
    target = tmp_path / "hot.log"
    logger = setup_logger(
        name="sid-d2-no-iterdir",
        console=False,
        log_file=str(target),
        max_bytes=1024 * 1024,
        backup_count=3,
    )
    iterdir_calls = 0
    real_iterdir = Path.iterdir

    def spy_iterdir(self):
        nonlocal iterdir_calls
        if self == tmp_path:
            iterdir_calls += 1
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", spy_iterdir)
    try:
        for index in range(10):
            logger.info("fast log record %d", index)
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    assert iterdir_calls == 0
    assert "fast log record 9" in target.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# (f) healthy adapter CLI skips receipt/feedback fsync ceremony by default
# ---------------------------------------------------------------------------


def test_healthy_adapter_cli_skips_feedback_ceremony_and_emits_on_failure(
    monkeypatch, tmp_path: Path
):
    state = tmp_path / "state"
    monkeypatch.setenv("RESEARCH_FEEDBACK_STATE_ROOT", str(state))
    monkeypatch.delenv("SID_ENABLE_FEEDBACK", raising=False)
    monkeypatch.setattr(
        "src.stockinfo_dl.cli.company_wiki_adapter_cli.load_config",
        lambda *_a, **_k: {
            "save_dir": str(tmp_path / "downloads"),
            "download": {"max_pages": 5, "discovery_max_pages": None, "download_delay": 0.0},
            "logging": {"level": "INFO", "log_to_file": False},
        },
    )
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row("950001001", sec_code="600000", org_id="gshk0001211")
                ],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    stdout, stderr = io.StringIO(), io.StringIO()
    payload = {
        "entity": "示例公司",
        "security_id": "600000",
        "document_kind": "annual_report",
        "fiscal_year": 2024,
        "org_id": "gshk0001211",
    }
    monkeypatch.setattr(adapter_cli.sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(adapter_cli.sys, "stdout", stdout)
    monkeypatch.setattr(adapter_cli.sys, "stderr", stderr)
    code = adapter_cli.main(["discover"])

    assert code == 0, stderr.getvalue()
    assert json.loads(stdout.getvalue())["status"] == "ok"
    assert not (state / "runs").exists()
    assert not (state / "observations").exists()

    # On a real error, failure receipt and observation ARE emitted.
    err_out, err_err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(adapter_cli.sys, "stdin", io.StringIO('{"entity":"示例公司"}'))
    monkeypatch.setattr(adapter_cli.sys, "stdout", err_out)
    monkeypatch.setattr(adapter_cli.sys, "stderr", err_err)
    fail_code = adapter_cli.main(["discover"])

    assert fail_code == 1
    assert list((state / "runs").glob("*.json"))
    assert list((state / "observations").glob("*.ready"))


def test_empty_window_probe_skipped_by_default_and_enabled_by_env(monkeypatch):
    transport = ReplayTransport(
        pages={"1": {"totalRecordNum": 0, "totalpages": 1, "hasMore": False, "announcements": []}},
        probe_page={"totalRecordNum": 0, "totalpages": 1, "hasMore": False, "announcements": []},
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)
    monkeypatch.delenv("SID_PROBE_EMPTY_WINDOW", raising=False)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2025,
    )
    assert report.window_state is None
    assert len(transport.requests) == 1

    monkeypatch.setenv("SID_PROBE_EMPTY_WINDOW", "1")
    opt_in_report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2025,
    )
    assert opt_in_report.window_state == "no_announcements"
    assert len(transport.requests) == 3  # 1 prior + 1 main + 1 opt-in probe
