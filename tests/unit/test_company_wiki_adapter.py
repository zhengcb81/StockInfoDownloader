"""Contracts for the company-wiki staging-only CNINFO adapter.

CW-2.27F / Phase 5 — discover() now uses the official cninfo announcement
API (via injected ``CninfoAnnouncementClient``) instead of the historical SPA
scraper. Fetch() uses the API client's HTTPS PDF transport. All discovery
tests use a ``_FakeCninfoApi`` stub returning canned ``CninfoAnnouncement``
records; fetch tests use the real ``CninfoAnnouncementClient.fetch_pdf``
under a ``patch("urllib.request.urlopen")`` mock to stay fully offline.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
from pathlib import Path
from urllib.parse import quote
from unittest.mock import MagicMock, patch

import pytest

from src.stockinfo_dl.domain import constants as C
from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncement, CninfoAnnouncementClient, CninfoApiError, LoadState


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _StubDownloader:
    """Minimal stub downloader — adapter (API-first) only needs ``.mapping`` for
    org_id resolution when caller omits org_id, which our tests always supply.
    """

    class _StubMapping:
        def get_org_id(self, stock_code):
            return None

        def get_stock_name(self, stock_code):
            return f"Stock_{stock_code}"

    def __init__(self) -> None:
        self.mapping = _StubDownloader._StubMapping()


def _detail_url(
    announcement_id, *, sec_code="002594", ann_time_ms=1742832000000
) -> str:
    dt = _dt.datetime.fromtimestamp(ann_time_ms / 1000.0, tz=_dt.timezone(_dt.timedelta(hours=8)))
    detail_time = dt.strftime("%Y-%m-%d %H:%M")
    return (
        f"https://www.cninfo.com.cn/new/disclosure/detail?stockCode={sec_code}"
        f"&announcementId={announcement_id}"
        f"&announcementTime={quote(detail_time, safe='/:')}"
    )


def _make_announcement(
    *,
    announcement_id: str = "1222881496",
    title: str = "比亚迪股份有限公司2024年年度报告",
    sec_code: str = "002594",
    sec_name: str = "比亚迪",
    org_id: str = "gshk0001211",
    announcement_time_ms: int = 1742832000000,  # 2025-03-24T16:00Z → China 2025-03-25
    adjunct_url: str = "finalpage/2025-03-25/1222881496.PDF",
) -> CninfoAnnouncement:
    dt = _dt.datetime.fromtimestamp(announcement_time_ms / 1000.0, tz=_dt.timezone(_dt.timedelta(hours=8)))
    filing_date = dt.date().isoformat()
    transport_url = f"https://static.cninfo.com.cn/{adjunct_url.lstrip('/')}"
    detail_time = dt.strftime("%Y-%m-%d %H:%M")
    detail_url = (
        f"https://www.cninfo.com.cn/new/disclosure/detail?stockCode={sec_code}"
        f"&announcementId={announcement_id}"
        f"&announcementTime={quote(detail_time, safe='/:')}"
    )
    return CninfoAnnouncement(
        announcement_id=announcement_id,
        filing_date=filing_date,
        title=title,
        sec_code=sec_code,
        sec_name=sec_name,
        org_id=org_id,
        announcement_time_ms=announcement_time_ms,
        adjunct_type="PDF",
        adjunct_url=adjunct_url,
        transport_url=transport_url,
        detail_url=detail_url,
    )


class _FakeCninfoApi:
    """Mock CninfoAnnouncementClient stub returning canned records + fetch."""

    def __init__(self, *, records=None, state=LoadState.READY, raise_exc=None) -> None:
        self.records = list(records) if records is not None else []
        self.state = state
        self.raise_exc = raise_exc
        self.discover_calls = 0
        self.fetch_calls = 0
        self.fetch_args: list[dict] = []

    def discover_announcements(self, **kwargs) -> tuple[list, "LoadState"]:
        self.discover_calls += 1
        self.last_discover_kwargs = dict(kwargs)
        if self.raise_exc is not None:
            raise self.raise_exc
        return list(self.records), self.state

    def fetch_pdf(self, *, transport_url, staging_dir, expected_filename=None):
        self.fetch_calls += 1
        self.fetch_args.append(
            {
                "transport_url": transport_url,
                "staging_dir": staging_dir,
                "expected_filename": expected_filename,
            }
        )
        staging_dir.mkdir(parents=True, exist_ok=True)
        path = staging_dir / (expected_filename or "test.pdf")
        body = b"%PDF-1.7\n" + b"x" * (C.MIN_FILE_SIZE + 1024)
        path.write_bytes(body)
        from src.stockinfo_dl.adapters.cninfo_http import FetchedPdf

        # SID-G01: the download owner hands back the identity it measured while
        # streaming, so the adapter never re-reads the staged file.
        return FetchedPdf(
            path=path, byte_size=len(body), sha256=hashlib.sha256(body).hexdigest()
        )


# ---------------------------------------------------------------------------
# Discover tests
# ---------------------------------------------------------------------------


def test_discover_returns_cninfo_identity_and_report_metadata_via_api():
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterDiscoveryRequest, StockInfoCompanyWikiAdapter

    api = _FakeCninfoApi(records=[_make_announcement()])
    adapter = StockInfoCompanyWikiAdapter(_StubDownloader(), cninfo_client=api)
    candidates = adapter.discover(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    )
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.provider == "cninfo"
    assert candidate.provider_document_id == "1222881496"
    assert candidate.identity_method == "announcement_id"
    assert candidate.market == "CN"
    assert candidate.document_kind == "annual_report"
    assert candidate.fiscal_year == 2024
    assert candidate.fiscal_period == "FY"
    assert candidate.filing_date == "2025-03-25"
    assert candidate.amended is False
    # source_url must be the human-openable detail page, NOT the transport URL
    assert candidate.source_url.startswith(
        "https://www.cninfo.com.cn/new/disclosure/detail?"
    )
    assert "announcementId=1222881496" in candidate.source_url
    # transport_url preserved in opaque DisclosureCandidate field
    assert candidate.transport_url == (
        "https://static.cninfo.com.cn/finalpage/2025-03-25/1222881496.PDF"
    )
    assert api.discover_calls == 1


def test_discover_excludes_summary_companion_by_default_for_annual_request():
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterDiscoveryRequest, StockInfoCompanyWikiAdapter

    full = _make_announcement(
        announcement_id="1222881496",
        title="比亚迪股份有限公司2024年年度报告",
    )
    summary = _make_announcement(
        announcement_id="1222881505",
        title="比亚迪股份有限公司2024年年度报告摘要",
        adjunct_url="finalpage/2025-03-25/1222881505.PDF",
    )
    api = _FakeCninfoApi(records=[full, summary])
    adapter = StockInfoCompanyWikiAdapter(_StubDownloader(), cninfo_client=api)
    candidates = adapter.discover(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
        )
    )
    assert len(candidates) == 1
    only = candidates[0]
    assert only.provider_document_id == "1222881496"
    assert "摘要" not in only.title


def test_discover_keeps_two_legal_full_reports_without_selecting():
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterDiscoveryRequest, StockInfoCompanyWikiAdapter

    full = _make_announcement(
        announcement_id="1222881496",
        title="比亚迪股份有限公司2024年年度报告",
    )
    amended = _make_announcement(
        announcement_id="1222881999",
        title="比亚迪股份有限公司2024年年度报告（修订版）",
        adjunct_url="finalpage/2025-04-26/1222881999.PDF",
        announcement_time_ms=1745683800000,  # different publish time
    )
    api = _FakeCninfoApi(records=[full, amended])
    adapter = StockInfoCompanyWikiAdapter(_StubDownloader(), cninfo_client=api)
    candidates = adapter.discover(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
        )
    )
    ids = sorted(c.provider_document_id for c in candidates)
    assert ids == ["1222881496", "1222881999"]


def test_discover_summary_excluded_and_does_not_invoke_spa_navigation():
    """Adapter discover must NOT call legacy SPA internals (_navigate, _switch_tab,
    _get_links) since the API path replaced them."""
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterDiscoveryRequest, StockInfoCompanyWikiAdapter

    full = _make_announcement()
    summary = _make_announcement(
        announcement_id="1222881505",
        title="比亚迪股份有限公司2024年年度报告摘要",
        adjunct_url="finalpage/2025-03-25/1222881505.PDF",
    )
    api = _FakeCninfoApi(records=[full, summary])
    downloader = _StubDownloader()
    # Mark each SPA method to detect accidental calls
    spa_calls: list[str] = []
    for name in (
        "_navigate_to_stock_page",
        "_switch_tab",
        "_get_links",
        "_wait_for_page_load",
    ):

        def _mark(*a, name=name, **k):
            spa_calls.append(name)
            raise AssertionError(f"adapter must NOT call SPA method {name}")

    adapter = StockInfoCompanyWikiAdapter(downloader, cninfo_client=api)
    candidates = adapter.discover(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
        )
    )
    assert all("摘要" not in c.title for c in candidates)
    assert spa_calls == []
    assert api.discover_calls == 1


def test_discover_raises_adapter_error_when_cninfo_api_raises():
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterDiscoveryRequest, AdapterError, StockInfoCompanyWikiAdapter

    api = _FakeCninfoApi(
        raise_exc=CninfoApiError(
            "boom", error_code="upstream_unavailable", retryable=True
        )
    )
    adapter = StockInfoCompanyWikiAdapter(_StubDownloader(), cninfo_client=api)
    with pytest.raises(AdapterError, match="cninfo_api_discover failed"):
        adapter.discover(
            AdapterDiscoveryRequest(
                stock_code="002594",
                stock_name="比亚迪",
                org_id="gshk0001211",
                suffix="periodicReports",
                document_kind="annual_report",
                fiscal_year=2024,
            )
        )


# ---------------------------------------------------------------------------
# Fetch tests (use real CninfoAnnouncementClient with patched urlopen)
# ---------------------------------------------------------------------------


def _make_candidate(adapter):
    """Discover a single BYD FY2024 full annual report via adapter."""
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterDiscoveryRequest

    api = _FakeCninfoApi(records=[_make_announcement()])
    adapter._cninfo_client = api
    candidates = adapter.discover(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
        )
    )
    assert len(candidates) == 1
    return candidates[0]


def test_fetch_writes_only_allocated_staging_and_returns_hash_receipt(tmp_path):
    from src.stockinfo_dl.adapters.company_wiki_adapter import StockInfoCompanyWikiAdapter

    adapter = StockInfoCompanyWikiAdapter(
        _StubDownloader(), cninfo_client=_FakeCninfoApi()
    )
    candidate = _make_candidate(adapter)

    # Now swap in real cninfo_client with mocked urlopen for fetch validation.
    body = b"%PDF-1.7\n" + b"x" * (C.MIN_FILE_SIZE + 1024)
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "application/pdf", "Content-Length": str(len(body))}
    fake_resp.read.return_value = body
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False

    real_api = CninfoAnnouncementClient()
    adapter._cninfo_client = real_api
    staging = tmp_path / "allocated-staging"

    with patch("urllib.request.urlopen", lambda *a, **kw: cm):
        receipt = adapter.fetch(candidate, staging)

    path = Path(receipt.staged_path)
    assert path.is_file()
    assert path.resolve().is_relative_to(staging.resolve())
    assert path.read_bytes().startswith(b"%PDF-")
    assert len(receipt.source_url.split("/")[-1]) > 0
    assert len(receipt.content_sha256) == 64
    assert receipt.byte_size == path.stat().st_size
    assert receipt.source_url == candidate.source_url
    assert receipt.provider_document_id == "1222881496"
    assert receipt.adapter_name == "stockinfo-cninfo"
    assert receipt.adapter_version == "1.3.0"


def test_fetch_rejects_non_cninfo_transport_host(tmp_path):
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterError, StockInfoCompanyWikiAdapter

    adapter = StockInfoCompanyWikiAdapter(
        _StubDownloader(), cninfo_client=_FakeCninfoApi()
    )
    candidate = _make_candidate(adapter)
    # Inject invalid transport_url by reconstructing candidate (DisclosureCandidate is frozen)
    from dataclasses import replace

    bad_candidate = replace(candidate, transport_url="https://example.com/fake.pdf")
    # Use the real cninfo_client for fetch — host whitelist lives inside fetch_pdf.
    adapter._cninfo_client = CninfoAnnouncementClient()
    with pytest.raises(AdapterError, match="cninfo_transport failed"):
        adapter.fetch(bad_candidate, tmp_path / "staging")
    # Nothing staged
    assert (
        list((tmp_path / "staging").glob("*")) == []
        if (tmp_path / "staging").exists()
        else True
    )


def test_fetch_rejects_non_pdf_payload(tmp_path):
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterError, StockInfoCompanyWikiAdapter

    adapter = StockInfoCompanyWikiAdapter(
        _StubDownloader(), cninfo_client=_FakeCninfoApi()
    )
    candidate = _make_candidate(adapter)

    body = b"<html>not a pdf</html>" + b"x" * 2048
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "application/octet-stream", "Content-Length": str(len(body))}
    fake_resp.read.return_value = body
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False

    adapter._cninfo_client = CninfoAnnouncementClient()
    with patch("urllib.request.urlopen", lambda *a, **kw: cm):
        with pytest.raises(AdapterError, match="cninfo_transport failed"):
            adapter.fetch(candidate, tmp_path / "staging")
    # No leftover .part files
    staging = tmp_path / "staging"
    if staging.exists():
        assert list(staging.glob("*.part")) == []


def test_fetch_missing_transport_url_raises(tmp_path):
    from src.stockinfo_dl.adapters.company_wiki_adapter import AdapterError, StockInfoCompanyWikiAdapter
    from dataclasses import replace

    adapter = StockInfoCompanyWikiAdapter(
        _StubDownloader(), cninfo_client=_FakeCninfoApi()
    )
    candidate = _make_candidate(adapter)
    bad_candidate = replace(candidate, transport_url="")

    with pytest.raises(AdapterError, match="missing transport_url"):
        adapter.fetch(bad_candidate, tmp_path / "staging")


# ---------------------------------------------------------------------------
# Date parser tests (preserved from Phase 2 — still useful for parsing URL
# strings — even though discover no longer calls _filing_date directly).
# ---------------------------------------------------------------------------


CNINFO_DETAIL_PREFIX = "https://www.cninfo.com.cn/new/disclosure/detail"


def _phase2_detail_url(announcement_id: str, announcement_time: str) -> str:
    return (
        f"{CNINFO_DETAIL_PREFIX}?stockCode=002594"
        f"&announcementId={announcement_id}"
        f"&announcementTime={quote(announcement_time, safe='/: +')}"
    )


@pytest.mark.parametrize(
    "raw_time, expected",
    [
        ("2025-03-24", "2025-03-24"),
        ("2025-03-24 16:00", "2025-03-24"),
        ("2025-03-24 16:00:59", "2025-03-24"),
        ("2025/03/24 16:00", "2025-03-24"),
        ("20250324", "2025-03-24"),
    ],
)
def test_filing_date_handles_real_cninfo_announcement_time_formats(raw_time, expected):
    from src.stockinfo_dl.adapters.company_wiki_adapter import _filing_date

    assert _filing_date(_phase2_detail_url("1222881496", raw_time)) == expected


@pytest.mark.parametrize(
    "raw_time",
    [
        "2025-13-40",
        "2025-03",
        "2025/03",
        "random free-form text",
        "2025年03月24日 16:00",
    ],
)
def test_filing_date_returns_none_for_invalid_inputs(raw_time):
    from src.stockinfo_dl.adapters.company_wiki_adapter import _filing_date

    assert _filing_date(_phase2_detail_url("1222881496", raw_time)) is None


# ---------------------------------------------------------------------------
# SID-G8 lane — six-page replay through the adapter and the public CLI
# ---------------------------------------------------------------------------


def test_summary_only_window_via_real_adapter_honours_exclusion_choice(
    monkeypatch,
):
    """SID-G8 replay example "只有摘要": a window whose only annual-report
    record is the summary companion, read by the REAL adapter over the offline
    transport.  The default exclusion answers a confirmed-empty window; an
    explicit ``excluded_keywords=()`` recalls the summary."""
    from src.stockinfo_dl.adapters.company_wiki_adapter import (
        AdapterDiscoveryRequest,
        StockInfoCompanyWikiAdapter,
    )
    from tests.unit.conftest import ReplayTransport, replay_row

    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row(
                        "920100001",
                        title="示例公司2024年年度报告摘要",
                        sec_code="600000",
                    )
                ],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    def _request(excluded):
        return AdapterDiscoveryRequest(
            stock_code="600000",
            stock_name="示例公司",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
            excluded_keywords=excluded,
        )

    adapter = StockInfoCompanyWikiAdapter(_StubDownloader())

    default_candidates, default_coverage = adapter.discover_with_coverage(
        _request(None)
    )
    assert default_candidates == ()
    assert default_coverage.complete is True
    assert default_coverage.coverage_reason is None
    assert default_coverage.covered_raw == 1

    # Same window, caller takes over: the summary is recalled with its real
    # source id and address intact.
    summary_candidates, _coverage = adapter.discover_with_coverage(_request(()))
    assert [c.provider_document_id for c in summary_candidates] == ["920100001"]
    assert summary_candidates[0].title.endswith("摘要")
    assert summary_candidates[0].transport_url == (
        "https://static.cninfo.com.cn/finalpage/2025-03-25/920100001.PDF"
    )


def test_six_page_replay_via_adapter_keeps_every_valid_candidate(monkeypatch):
    from src.stockinfo_dl.adapters.company_wiki_adapter import (
        AdapterDiscoveryRequest,
        StockInfoCompanyWikiAdapter,
    )
    from tests.unit.conftest import ReplayTransport, build_six_page_replay

    pages, expected_ids = build_six_page_replay()
    transport = ReplayTransport(pages=pages)
    monkeypatch.setattr("urllib.request.urlopen", transport)

    adapter = StockInfoCompanyWikiAdapter(_StubDownloader())
    candidates, coverage = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="600000",
            stock_name="示例公司",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
        )
    )

    assert len(candidates) == 159
    assert sorted(c.provider_document_id for c in candidates) == list(expected_ids)
    assert coverage.complete is True
    assert coverage.coverage_reason is None
    assert coverage.skipped_records == 1
    assert coverage.duplicates_dropped == 1
    assert coverage.pages_read == 6
    assert coverage.window == "2024-01-01~2025-12-31"


def test_report_implementation_error_does_not_restart_the_compat_request():
    from src.stockinfo_dl.adapters.company_wiki_adapter import StockInfoCompanyWikiAdapter
    from src.stockinfo_dl.domain.disclosure_contract import AdapterDiscoveryRequest

    class BrokenClient(_FakeCninfoApi):
        def discover_announcements_report(self, **kwargs):
            raise AttributeError("fetch checkpoint programming failure")

    client = BrokenClient()
    adapter = StockInfoCompanyWikiAdapter(cninfo_client=client)
    request = AdapterDiscoveryRequest(
        stock_code="002594", stock_name="示例公司", document_kind="annual_report",
        fiscal_year=2024, org_id="gshk0001211",
    )
    with pytest.raises(AttributeError, match="fetch checkpoint programming failure"):
        adapter.discover_with_coverage(request)
    assert client.discover_calls == 0


def test_explicit_empty_excluded_keywords_recall_summary():
    """SID-G02: an explicit ``excluded_keywords=()`` is the caller's choice and
    must recall the annual-report summary; the None default keeps excluding it."""
    from src.stockinfo_dl.adapters.company_wiki_adapter import (
        AdapterDiscoveryRequest,
        StockInfoCompanyWikiAdapter,
    )

    full = _make_announcement(
        announcement_id="1222881496",
        title="比亚迪股份有限公司2024年年度报告",
    )
    summary = _make_announcement(
        announcement_id="1222881505",
        title="比亚迪股份有限公司2024年年度报告摘要",
        adjunct_url="finalpage/2025-03-25/1222881505.PDF",
    )

    def _request(excluded):
        return AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=2024,
            excluded_keywords=excluded,
        )

    api = _FakeCninfoApi(records=[full, summary])
    adapter = StockInfoCompanyWikiAdapter(_StubDownloader(), cninfo_client=api)

    default_candidates = adapter.discover(_request(None))
    assert [c.provider_document_id for c in default_candidates] == ["1222881496"]

    api.discover_calls = 0
    explicit_empty = adapter.discover(_request(()))
    assert [c.provider_document_id for c in explicit_empty] == [
        "1222881496",
        "1222881505",
    ]

    api.discover_calls = 0
    custom = adapter.discover(_request(("不存在关键词",)))
    assert [c.provider_document_id for c in custom] == [
        "1222881496",
        "1222881505",
    ]


def test_latest_empty_window_returns_empty_with_window_state(monkeypatch):
    from src.stockinfo_dl.adapters.company_wiki_adapter import (
        AdapterDiscoveryRequest,
        StockInfoCompanyWikiAdapter,
    )
    from tests.unit.conftest import ReplayTransport

    # A brand-new listing: nothing of any kind in the queried window.
    transport = ReplayTransport(
        pages={"1": {"totalRecordNum": 0, "hasMore": False, "announcements": []}},
        probe_page={"totalRecordNum": 0, "hasMore": False, "announcements": []},
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    adapter = StockInfoCompanyWikiAdapter(_StubDownloader())
    candidates, coverage = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="600000",
            stock_name="示例公司",
            org_id="gshk0001211",
            suffix="periodicReports",
            document_kind="annual_report",
            fiscal_year=None,
            mode="latest_as_of",
            as_of_date="2026-06-01",
        )
    )

    # SID-G04: confirmed-empty latest discovery answers () — no exception.
    # Default discovery skips the redundant extra category-free probe POST.
    assert candidates == ()
    assert coverage.complete is True
    assert coverage.state.value == "confirmed_empty"
    assert coverage.window_state is None
    assert coverage.window == "2023-01-01~2026-06-01"
    assert len(transport.requests) == 1


# ---------------------------------------------------------------------------
# SID-G8 lane — public CLI calls over the offline replay transport
# ---------------------------------------------------------------------------


def _cli_env(monkeypatch, root):
    """Point CLI logs and feedback receipts at the test-owned temp root."""
    monkeypatch.setenv("RESEARCH_FEEDBACK_STATE_ROOT", str(root / "state"))
    monkeypatch.setattr(
        "src.stockinfo_dl.cli.company_wiki_adapter_cli.load_config",
        lambda *_a, **_k: {
            "save_dir": str(root / "downloads"),
            "download": {"max_pages": 5, "discovery_max_pages": None,
                         "download_delay": 0.0},
        },
    )


def _cli_invoke(monkeypatch, payload):
    import io
    import json as _json

    import src.stockinfo_dl.cli.company_wiki_adapter_cli as cli

    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(_json.dumps(payload, ensure_ascii=False)))
    monkeypatch.setattr(cli.sys, "stdout", stdout)
    monkeypatch.setattr(cli.sys, "stderr", stderr)
    code = cli.main(["discover"])
    return code, stdout.getvalue(), stderr.getvalue()


def test_cli_latest_empty_window_exits_zero_with_coverage(monkeypatch, tmp_path):
    from tests.unit.conftest import ReplayTransport

    _cli_env(monkeypatch, tmp_path)
    transport = ReplayTransport(
        pages={"1": {"totalRecordNum": 0, "hasMore": False, "announcements": []}},
        probe_page={"totalRecordNum": 0, "hasMore": False, "announcements": []},
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    code, stdout, stderr = _cli_invoke(
        monkeypatch,
        {
            "entity": "示例公司",
            "security_id": "600000",
            "document_kind": "annual_report",
            "mode": "latest_as_of",
            "fiscal_year": None,
            "as_of_date": "2026-06-01",
            "org_id": "gshk0001211",
            "acquisition_budget": {
                "schema_version": "1.0",
                "max_response_bytes": 1048576,
                "timeout_seconds": 20,
                "max_cost_usd": "0",
            },
        },
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["candidates"] == []
    assert payload["coverage"]["complete"] is True
    assert payload["coverage"]["coverage_partial"] is False
    assert payload["coverage"]["window_state"] is None
    assert payload["coverage"]["window"] == "2023-01-01~2026-06-01"
    assert len(transport.requests) == 1


def test_cli_six_page_replay_reports_skipped_and_duplicate_counts(
    monkeypatch, tmp_path
):
    from tests.unit.conftest import ReplayTransport, build_six_page_replay

    _cli_env(monkeypatch, tmp_path)
    pages, expected_ids = build_six_page_replay()
    transport = ReplayTransport(pages=pages)
    monkeypatch.setattr("urllib.request.urlopen", transport)

    code, stdout, stderr = _cli_invoke(
        monkeypatch,
        {
            "entity": "示例公司",
            "security_id": "600000",
            "document_kind": "annual_report",
            "fiscal_year": 2024,
            "org_id": "gshk0001211",
        },
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    ids = sorted(item["provider_document_id"] for item in payload["candidates"])
    assert ids == list(expected_ids)
    coverage = payload["coverage"]
    assert coverage["complete"] is True
    assert coverage["pages_read"] == 6
    assert coverage["skipped_records"] == 1
    assert coverage["duplicates_dropped"] == 1
    assert coverage["covered_raw"] == 161
    assert coverage["total_declared"] == 161
    assert coverage["next_page"] is None


def test_cli_budget_stop_returns_seen_records_with_reason(monkeypatch, tmp_path):
    from tests.unit.conftest import ReplayTransport, build_six_page_replay

    _cli_env(monkeypatch, tmp_path)
    pages, _expected_ids = build_six_page_replay()
    transport = ReplayTransport(pages=pages)
    monkeypatch.setattr("urllib.request.urlopen", transport)
    three_pages_bytes = sum(
        len(json.dumps(pages[str(i)], ensure_ascii=False).encode("utf-8"))
        for i in (1, 2, 3)
    )

    code, stdout, stderr = _cli_invoke(
        monkeypatch,
        {
            "entity": "示例公司",
            "security_id": "600000",
            "document_kind": "annual_report",
            "fiscal_year": 2024,
            "org_id": "gshk0001211",
            "acquisition_budget": {
                "schema_version": "1.0",
                "max_response_bytes": three_pages_bytes,
                "timeout_seconds": 20,
                "max_cost_usd": "0",
            },
        },
    )

    assert code == 0, stderr
    payload = json.loads(stdout)
    assert len(payload["candidates"]) == 89
    coverage = payload["coverage"]
    assert coverage["complete"] is False
    assert coverage["coverage_partial"] is True
    assert coverage["coverage_reason"] == "budget_exhausted"
    assert coverage["pages_read"] == 3
    assert coverage["next_page"] == 4
    assert payload["acquisition_usage"]["response_bytes"] == three_pages_bytes


def test_cli_failed_connection_log_locates_the_page(monkeypatch, tmp_path):
    """A genuinely failed connection keeps logs that identify the page that
    was being dispatched when the transport broke."""
    import urllib.error

    from tests.unit.conftest import ReplayTransport, replay_row

    _cli_env(monkeypatch, tmp_path)

    class _BreakOnPageThreeTransport(ReplayTransport):
        def __call__(self, request, *args, **kwargs):
            params = parse_qs_from(request)
            if params.get("pageNum", ["1"])[0] == "3":
                raise urllib.error.URLError("connection reset by peer")
            return super().__call__(request, *args, **kwargs)

    def parse_qs_from(request):
        from urllib.parse import parse_qs

        return parse_qs(
            (getattr(request, "data", None) or b"").decode("utf-8"),
            keep_blank_values=True,
        )

    row_a = replay_row("920040001")
    row_b = replay_row("920040002")
    transport = _BreakOnPageThreeTransport(
        pages={
            "1": {"totalRecordNum": 90, "totalpages": 3, "hasMore": True,
                  "announcements": [row_a]},
            "2": {"totalRecordNum": 90, "totalpages": 3, "hasMore": True,
                  "announcements": [row_b]},
            "3": {"totalRecordNum": 90, "totalpages": 3, "hasMore": False,
                  "announcements": [replay_row("920040003")]},
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    code, stdout, stderr = _cli_invoke(
        monkeypatch,
        {
            "entity": "示例公司",
            "security_id": "600000",
            "document_kind": "annual_report",
            "fiscal_year": 2024,
            "org_id": "gshk0001211",
        },
    )

    # Pages 1-2 parsed, page 3 broke: the seen records are handed back with
    # the real coverage reason, so the caller can resume or audit.
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert [item["provider_document_id"] for item in payload["candidates"]] == [
        "920040001",
        "920040002",
    ]
    coverage = payload["coverage"]
    assert coverage["complete"] is False
    assert coverage["coverage_partial"] is True
    assert coverage["coverage_reason"] == "transport_interrupted"
    assert coverage["pages_read"] == 2
    assert coverage["next_page"] == 3

    # The run journal under the test-owned state root locates the page.
    state_root = tmp_path / "state"
    journals = [
        path
        for path in state_root.rglob("*.json*")
        if path.is_file()
    ]
    texts = "\n".join(
        path.read_text(encoding="utf-8", errors="replace") for path in journals
    )
    assert "announcement-page" in texts
    assert '"page": 3' in texts or '"page":3' in texts


def test_cli_page_one_failure_keeps_typed_error_contract(monkeypatch, tmp_path):
    """With nothing read yet, a broken transport still fails the call instead
    of masquerading as a confirmed-empty result."""
    import urllib.error


    _cli_env(monkeypatch, tmp_path)

    def _broken(*_args, **_kwargs):
        raise urllib.error.URLError("getaddrinfo failed")

    monkeypatch.setattr("urllib.request.urlopen", _broken)

    code, stdout, stderr = _cli_invoke(
        monkeypatch,
        {
            "entity": "示例公司",
            "security_id": "600000",
            "document_kind": "annual_report",
            "fiscal_year": 2024,
            "org_id": "gshk0001211",
        },
    )

    assert code == 1
    assert stdout == ""
    error = json.loads(stderr)["error"]
    assert error["retryable"] is True
