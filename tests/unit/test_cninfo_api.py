"""CW-2.27F / Phase 5 — cninfo official announcement API + transport RED contract.

RED tests for the new ``src/cninfo_api.py`` module. All offline: live HTTP is
mocked via ``patch("urllib.request.urlopen")`` or fixture-only parsing seam
``_parse_announcement`` / ``_filter_announcements_from_response`` /
``_build_request_body`` (added in production code deliberately so tests can
verify parsing logic independently of network).

Covers all 7 sub-requirements per cw-2.27 Phase 5 spec.

Run:
    python -m pytest tests/unit/test_cninfo_api.py -q
"""

from __future__ import annotations

from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError
from src.stockinfo_dl.domain.cninfo_records import filter_latest_page
from src.stockinfo_dl.domain.cninfo_records import filter_announcements, parse_announcement
from src.stockinfo_dl.domain.transport_states import LoadState
from tests.unit.conftest import replay_row
import json
import hashlib
from pathlib import Path
from unittest.mock import MagicMock
import urllib.error
import urllib.parse
import urllib.request

import pytest

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "cninfo"
_REAL_FIXTURE = _FIXTURES / "byd_fy2024_announcement.json"
_SYNTHETIC_FIXTURE = _FIXTURES / "synthetic_empty_from_real_schema.json"


def _load_real_payload() -> dict:
    return json.loads(_REAL_FIXTURE.read_text(encoding="utf-8"))


def _load_synthetic_payload() -> dict:
    return json.loads(_SYNTHETIC_FIXTURE.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Requirement 1 — request params/encoding identical to fixture capture
# ---------------------------------------------------------------------------


def test_build_request_body_matches_capture_params_bit_for_bit():
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient

    fixture = _load_real_payload()
    expected = fixture["__provenance__"]["request_params"]

    client = CninfoAnnouncementClient()
    body = client._build_request_body(
        stock_code="002594",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
        page_num=1,
        page_size=30,
    )
    assert isinstance(body, (bytes, bytearray))
    # Body is form-urlencoded bytes; decode then parse for str-key comparison.
    import urllib.parse

    parsed = urllib.parse.parse_qs(body.decode("utf-8"), keep_blank_values=True)
    decoded = {k: v[0] for k, v in parsed.items()}
    for key, expected_val in expected.items():
        assert decoded.get(key) == expected_val, (
            f"param {key!r}: capture={expected_val!r}, built={decoded.get(key)!r}"
        )


# ---------------------------------------------------------------------------
# Requirement 2 — parse record identity/transport fields
# ---------------------------------------------------------------------------


def test_parse_announcement_record_preserves_fy2024_full_identity():
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient

    client = CninfoAnnouncementClient()
    raw = _load_real_payload()["announcements"][1]  # FY2024 full
    parsed = parse_announcement(raw, stock_code="002594")

    assert parsed is not None
    assert parsed.announcement_id == "1222881496"
    # Official China disclosure date from the captured epoch milliseconds
    assert parsed.filing_date == "2025-03-25"
    assert parsed.title == "2024年年度报告"
    assert parsed.sec_code == "002594"
    assert parsed.sec_name == "比亚迪"
    assert parsed.org_id == "gshk0001211"
    assert parsed.announcement_time_ms == 1742832000000
    assert parsed.adjunct_type == "PDF"
    assert parsed.adjunct_url == "finalpage/2025-03-25/1222881496.PDF"
    assert parsed.transport_url == (
        "https://static.cninfo.com.cn/finalpage/2025-03-25/1222881496.PDF"
    )
    # detail_url must be human-openable official detail page on www.cninfo.com.cn
    assert parsed.detail_url.startswith(
        "https://www.cninfo.com.cn/new/disclosure/detail?"
    )
    assert "stockCode=002594" in parsed.detail_url
    assert "announcementId=1222881496" in parsed.detail_url


# ---------------------------------------------------------------------------
# Requirement 3 — filter full+summary; legitimate multiple full preserved
# ---------------------------------------------------------------------------


def test_filter_announcements_returns_all_fy2024_records_summary_filter_at_adapter():
    """API client returns every record matching fiscal_year+document_kind (via
    ``_report_metadata``). Summary exclusion is the adapter's safety layer, NOT
    the API client's responsibility, so both full + summary are returned."""
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
    from src.stockinfo_dl.domain.transport_states import LoadState

    client = CninfoAnnouncementClient()
    payload = _load_real_payload()
    records, state = filter_announcements(
        payload, stock_code="002594", document_kind="annual_report", fiscal_year=2024
    )
    assert state == LoadState.READY
    ids = sorted(r.announcement_id for r in records)
    # FY2024 only: full annual report + its summary companion.
    assert ids == ["1222881496", "1222881505"]
    # FY2023 announcements must be filtered out by fiscal_year=2024.
    titles = [r.title for r in records]
    assert "2023年年度报告" not in titles
    assert "2023年年度报告摘要" not in titles


def test_filter_announcements_synthetic_total_zero_returns_confirmed_empty():
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
    from src.stockinfo_dl.domain.transport_states import LoadState

    client = CninfoAnnouncementClient()
    payload = _load_synthetic_payload()
    records, state = filter_announcements(
        payload, stock_code="002594", document_kind="annual_report", fiscal_year=2024
    )
    assert records == []
    assert state == LoadState.CONFIRMED_EMPTY


def test_filter_announcements_keeps_full_amended_and_summary_at_api_level():
    """Adapter chooses among 1+ full after summary exclusion. API client returns
    all matching records (full + amended + summary); summary exclusion later at
    adapter is what makes ``legitimate multiple full`` valid (1 full + 1 amended)."""
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
    from src.stockinfo_dl.domain.transport_states import LoadState

    client = CninfoAnnouncementClient()
    payload = _load_real_payload()
    amended = dict(payload["announcements"][1])
    amended["announcementId"] = "1222882000"
    amended["announcementTitle"] = "2024年年度报告（修订版）"
    payload["announcements"] = list(payload["announcements"]) + [amended]
    payload["totalRecordNum"] = 5
    records, state = filter_announcements(
        payload, stock_code="002594", document_kind="annual_report", fiscal_year=2024
    )
    assert state == LoadState.READY
    ids = sorted(r.announcement_id for r in records)
    # API client returns all 3 FY2024 records: full, summary, amended full.
    assert ids == ["1222881496", "1222881505", "1222882000"]


# ---------------------------------------------------------------------------
# Requirement 4 — API 2xx + total 0 → confirmed empty (already covered above)
# Add: discover_announcements propagates CONFIRMED_EMPTY into LoadState
# ---------------------------------------------------------------------------


def test_discover_with_mocked_total_zero_response_returns_confirmed_empty(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
    from src.stockinfo_dl.domain.transport_states import LoadState

    client = CninfoAnnouncementClient()
    payload = _load_synthetic_payload()
    fake_response_bytes = json.dumps(payload).encode("utf-8")

    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "application/json;charset=UTF-8"}
    fake_resp.read.return_value = fake_response_bytes
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: cm)

    records, state = client.discover_announcements(
        stock_code="002594",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
        max_pages=1,
    )
    assert records == []
    assert state == LoadState.CONFIRMED_EMPTY


# ---------------------------------------------------------------------------
# Requirement 5 — DNS/timeout/TLS/429/5xx/non-JSON/schema drift → typed error
# never return empty candidates.
# ---------------------------------------------------------------------------


def test_dns_failure_raises_upstream_unavailable_retryable_typed(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient(timeout_seconds=2.0)
    err = urllib.error.URLError("getaddrinfo failed")
    monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=err))
    with pytest.raises(CninfoApiError) as exc_info:
        client.discover_announcements(
            stock_code="002594",
            org_id="gshk0001211",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    assert exc_info.value.error_code == "upstream_unavailable"
    assert exc_info.value.retryable is True


def test_timeout_raises_upstream_timeout_retryable_typed(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient(timeout_seconds=1.0)
    monkeypatch.setattr(
        "urllib.request.urlopen", MagicMock(side_effect=TimeoutError("timed out"))
    )
    with pytest.raises(CninfoApiError) as exc_info:
        client.discover_announcements(
            stock_code="002594",
            org_id="gshk0001211",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    assert exc_info.value.error_code == "upstream_timeout"
    assert exc_info.value.retryable is True


def test_http_429_raises_rate_limited_retryable_typed(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    err = urllib.error.HTTPError(
        url="https://www.cninfo.com.cn",
        code=429,
        msg="Too Many",
        hdrs=None,
        fp=None,
    )
    monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=err))
    with pytest.raises(CninfoApiError) as exc_info:
        client.discover_announcements(
            stock_code="002594",
            org_id="gshk0001211",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    assert exc_info.value.error_code == "rate_limited"
    assert exc_info.value.retryable is True
    assert exc_info.value.http_status == 429


def test_http_500_raises_upstream_unavailable_retryable_typed(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    err = urllib.error.HTTPError(
        url="https://www.cninfo.com.cn",
        code=500,
        msg="ISE",
        hdrs=None,
        fp=None,
    )
    monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=err))
    with pytest.raises(CninfoApiError) as exc_info:
        client.discover_announcements(
            stock_code="002594",
            org_id="gshk0001211",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    assert exc_info.value.error_code == "upstream_unavailable"
    assert exc_info.value.retryable is True
    assert exc_info.value.http_status == 500


def test_http_400_raises_client_error_non_retryable_typed(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    err = urllib.error.HTTPError(
        url="https://www.cninfo.com.cn",
        code=400,
        msg="Bad Req",
        hdrs=None,
        fp=None,
    )
    monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=err))
    with pytest.raises(CninfoApiError) as exc_info:
        client.discover_announcements(
            stock_code="002594",
            org_id="gshk0001211",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    assert exc_info.value.error_code == "client_error"
    assert exc_info.value.retryable is False
    assert exc_info.value.http_status == 400


def test_non_json_response_raises_schema_drift_non_retryable(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "text/html"}
    fake_resp.read.return_value = b"<html>not json</html>"
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: cm)
    with pytest.raises(CninfoApiError) as exc_info:
        client.discover_announcements(
            stock_code="002594",
            org_id="gshk0001211",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    assert exc_info.value.error_code == "schema_drift"
    assert exc_info.value.retryable is False


def test_schema_drift_missing_total_record_num_raises_non_retryable(monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    broken_payload = {"announcements": []}  # missing totalRecordNum
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "application/json"}
    fake_resp.read.return_value = json.dumps(broken_payload).encode("utf-8")
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: cm)
    with pytest.raises(CninfoApiError) as exc_info:
        client.discover_announcements(
            stock_code="002594",
            org_id="gshk0001211",
            document_kind="annual_report",
            fiscal_year=2024,
            max_pages=1,
        )
    assert exc_info.value.error_code == "schema_drift"
    assert exc_info.value.retryable is False


# ---------------------------------------------------------------------------
# Requirement 6 — PDF transport
# ---------------------------------------------------------------------------


def test_fetch_pdf_rejects_non_cninfo_transport_host(tmp_path):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    with pytest.raises(CninfoApiError) as exc_info:
        client.fetch_pdf(
            transport_url="https://example.com/fake.pdf",
            staging_dir=tmp_path,
            expected_filename="fake.pdf",
        )
    assert exc_info.value.error_code == "transport_url_host_not_allowed"
    assert exc_info.value.retryable is False
    # No staging files written
    assert list(tmp_path.iterdir()) == []


def test_fetch_pdf_writes_part_then_atomic_rename_on_success(tmp_path, monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
    from src.stockinfo_dl.domain import constants as C

    client = CninfoAnnouncementClient()
    body = b"%PDF-1.7\n" + b"x" * (C.MIN_FILE_SIZE + 1000)
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "application/pdf", "Content-Length": str(len(body))}
    fake_resp.read.return_value = body
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: cm)

    staged = client.fetch_pdf(
        transport_url="https://static.cninfo.com.cn/finalpage/2025-03-25/1222881496.PDF",
        staging_dir=tmp_path,
        expected_filename="byd_fy2024_full.pdf",
    )
    assert staged.path.is_file()
    assert staged.path.name == "byd_fy2024_full.pdf"
    assert staged.path.read_bytes() == body
    assert staged.byte_size == len(body)
    assert staged.sha256 == hashlib.sha256(body).hexdigest()
    # .part file cleaned
    parts = list(tmp_path.glob("*.part"))
    assert parts == []


def test_fetch_pdf_non_2xx_removes_part_and_raises(tmp_path, monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    err = urllib.error.HTTPError(
        url="https://static.cninfo.com.cn/fake.pdf",
        code=404,
        msg="Not Found",
        hdrs=None,
        fp=None,
    )
    monkeypatch.setattr("urllib.request.urlopen", MagicMock(side_effect=err))
    with pytest.raises(CninfoApiError) as exc_info:
        client.fetch_pdf(
            transport_url="https://static.cninfo.com.cn/finalpage/2025-03-25/1222881496.PDF",
            staging_dir=tmp_path,
            expected_filename="404.pdf",
        )
    assert exc_info.value.error_code == "upstream_unavailable"
    assert exc_info.value.http_status == 404
    parts = list(tmp_path.glob("*.part"))
    assert parts == []


def test_fetch_pdf_bad_magic_removes_part_and_raises(tmp_path, monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    body = b"<html>fake pdf</html>" + b"x" * 2048  # enough size but bad magic
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "application/pdf", "Content-Length": str(len(body))}
    fake_resp.read.return_value = body
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: cm)
    with pytest.raises(CninfoApiError) as exc_info:
        client.fetch_pdf(
            transport_url="https://static.cninfo.com.cn/finalpage/2025-03-25/1222881496.PDF",
            staging_dir=tmp_path,
            expected_filename="byd.pdf",
        )
    assert exc_info.value.error_code == "pdf_magic_invalid"
    parts = list(tmp_path.glob("*.part"))
    assert parts == []


def test_fetch_pdf_small_file_removes_part_and_raises(tmp_path, monkeypatch):
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError

    client = CninfoAnnouncementClient()
    body = b"%PDF-1.7\nshort"  # < MIN_FILE_SIZE
    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.headers = {"Content-Type": "application/pdf", "Content-Length": str(len(body))}
    fake_resp.read.return_value = body
    cm = MagicMock()
    cm.__enter__.return_value = fake_resp
    cm.__exit__.return_value = False
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: cm)
    with pytest.raises(CninfoApiError) as exc_info:
        client.fetch_pdf(
            transport_url="https://static.cninfo.com.cn/finalpage/2025-03-25/1222881496.PDF",
            staging_dir=tmp_path,
            expected_filename="small.pdf",
        )
    assert exc_info.value.error_code == "content_too_small"
    parts = list(tmp_path.glob("*.part"))
    assert parts == []


# ---------------------------------------------------------------------------
# Requirement 7 — source_url = detail page; transport_url only in opaque payload
# ---------------------------------------------------------------------------


def test_candidate_construction_exposes_detail_url_as_source_url():
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient

    client = CninfoAnnouncementClient()
    raw = _load_real_payload()["announcements"][1]
    parsed = parse_announcement(raw, stock_code="002594")
    assert parsed is not None
    # source_url field (when wired into DisclosureCandidate) must be the detail URL;
    # transport_url is only carried in opaque adapter_payload_json at adapter stage.
    assert parsed.detail_url == parsed.detail_url  # self-consistent
    assert parsed.transport_url.endswith("PDF")
    assert parsed.detail_url != parsed.transport_url
    assert parsed.transport_url.startswith("https://static.cninfo.com.cn/")
    assert parsed.detail_url.startswith(
        "https://www.cninfo.com.cn/new/disclosure/detail"
    )


# Real 688012 official category queries captured 2026-10-08 proved these
# categories differ. A broad/invalid category can silently return all notices.
@pytest.mark.parametrize(("kind", "expected"), [
    ("annual_report", "category_ndbg_szsh"),
    ("semi_annual_report", "category_bndbg_szsh"),
    ("quarterly_report", "category_yjdbg_szsh;category_sjdbg_szsh"),
])
def test_official_periodic_request_uses_its_own_categories(kind, expected):
    from urllib.parse import parse_qs
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient

    body = CninfoAnnouncementClient()._build_request_body(
        stock_code="688012", org_id="9900038991", document_kind=kind,
        fiscal_year=2026, page_num=1, page_size=30,
    )
    params = parse_qs(body.decode("utf-8"))
    assert params["category"] == [expected]
    assert params["stock"] == ["688012,9900038991"]
    assert params["seDate"] == ["2026-01-01~2027-12-31"]


def test_official_china_disclosure_date_uses_exchange_timezone():
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
    raw = dict(_load_real_payload()["announcements"][1])
    raw.update(announcementId="1225482884", secCode="688012",
               announcementTitle="2026年半年度报告",
               announcementTime=1787155200000,
               adjunctUrl="finalpage/2026-08-20/1225482884.PDF")
    parsed = parse_announcement(raw, stock_code="688012")
    assert parsed is not None
    assert parsed.filing_date == "2026-08-20"
    assert parsed.announcement_time_ms == 1787155200000
    assert "announcementTime=2026-08-20" in parsed.detail_url


def test_latest_cannot_include_tomorrow_china_report_via_utc_date():
    from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
    raw = dict(_load_real_payload()["announcements"][1])
    raw.update(announcementId="1225482884", secCode="688012",
               announcementTitle="2026年半年度报告",
               announcementTime=1787155200000,
               adjunctUrl="finalpage/2026-08-20/1225482884.PDF")
    payload = {"totalRecordNum": 1, "totalpages": 1, "hasMore": False,
               "announcements": [raw]}
    records, _meta = filter_latest_page(
        payload, stock_code="688012", document_kind="semi_annual_report",
        cutoff="2026-08-19", fiscal_period="H1", form_type=None,
    )
    assert records == []


# ---------------------------------------------------------------------------
# SID-G8 lane — six-page replay: dedup, invalid rows, honest coverage
# ---------------------------------------------------------------------------


def test_six_page_replay_returns_all_valid_announcements_with_honest_coverage(
    monkeypatch,
):
    from tests.unit.conftest import ReplayTransport, build_six_page_replay

    pages, expected_ids = build_six_page_replay()
    transport = ReplayTransport(pages=pages)
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
    )

    assert report.complete is True
    assert report.coverage_partial is False
    assert report.coverage_reason is None
    assert report.state == LoadState.READY
    assert report.pages_read == 6
    assert report.page_cap is None
    assert report.next_page is None
    assert report.total_declared == 161
    assert report.covered_raw == 161
    assert report.skipped_records == 1
    assert report.duplicates_dropped == 1
    assert report.window == "2024-01-01~2025-12-31"
    assert tuple(sorted(r.announcement_id for r in report.records)) == expected_ids
    joined = "\n".join(report.diagnostics)
    # totals drift 160 → 161 is a diagnostic, never an abort
    assert "totalRecordNum changed from 160 to 161" in joined
    # the bad row on the last page is counted, not fatal
    assert "skipped 1 invalid record" in joined
    # the cross-page overlap is deduplicated with a diagnostic
    assert "920000003" in joined
    # kept record preserves the real source id and address
    kept = {r.announcement_id: r for r in report.records}
    assert kept["920000003"].sec_name == "示例股份"
    assert kept["920000003"].transport_url.endswith("920000003.PDF")
    assert len(transport.requests) == 6


def test_six_page_replay_compat_list_entry_matches_report_records(monkeypatch):
    from tests.unit.conftest import ReplayTransport, build_six_page_replay

    pages, expected_ids = build_six_page_replay()
    transport = ReplayTransport(pages=pages)
    monkeypatch.setattr("urllib.request.urlopen", transport)

    records, state = CninfoAnnouncementClient().discover_announcements(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
    )

    assert state == LoadState.READY
    assert tuple(sorted(r.announcement_id for r in records)) == expected_ids


def test_six_page_replay_page_cap_stops_with_partial_coverage(monkeypatch):
    from tests.unit.conftest import ReplayTransport, build_six_page_replay

    pages, _expected_ids = build_six_page_replay()
    transport = ReplayTransport(pages=pages)
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
        max_pages=2,
    )

    assert report.complete is False
    assert report.coverage_reason == "page_cap_reached"
    assert report.coverage_partial is True
    assert report.pages_read == 2
    assert report.page_cap == 2
    assert report.next_page == 3
    assert len(transport.requests) == 2
    # every record parsed from the first two pages is returned
    page_one_two_ids = {
        row["announcementId"]
        for page in (pages["1"], pages["2"])
        for row in page["announcements"]
    }
    assert {r.announcement_id for r in report.records} == page_one_two_ids


def test_six_page_replay_budget_exhaustion_returns_seen_records(monkeypatch):
    from tests.unit.conftest import ReplayTransport, build_six_page_replay
    from src.stockinfo_dl.ports.acquisition_budget import ProviderAcquisitionBudget

    pages, _expected_ids = build_six_page_replay()
    transport = ReplayTransport(pages=pages)
    monkeypatch.setattr("urllib.request.urlopen", transport)
    three_pages_bytes = sum(
        len(json.dumps(pages[str(i)], ensure_ascii=False).encode("utf-8"))
        for i in (1, 2, 3)
    )
    budget = ProviderAcquisitionBudget(
        max_response_bytes=three_pages_bytes,
        timeout_seconds=30,
        max_cost_usd="0",
    )

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
        budget=budget,
    )

    assert report.complete is False
    assert report.coverage_reason == "budget_exhausted"
    assert report.pages_read == 3
    assert report.next_page == 4
    assert report.covered_raw == 90
    assert report.duplicates_dropped == 1
    assert report.state == LoadState.READY
    assert len(report.records) == 89
    assert budget.response_bytes_used == three_pages_bytes
    assert len(transport.requests) == 3



@pytest.mark.parametrize("query", [{"fiscal_year": 2024}, {"as_of_date": "2026-02-01"}])
@pytest.mark.parametrize("zero_page", [1, 2])
def test_zero_claim_keeps_valid_rows_from_the_contradictory_page(monkeypatch, query, zero_page):
    from tests.unit.conftest import ReplayTransport

    rows = [replay_row(str(920050000 + page)) for page in range(1, zero_page + 1)]
    transport = ReplayTransport(pages={
        str(page): {
            "totalRecordNum": 2 if page < zero_page else 0,
            "hasMore": page < zero_page,
            "announcements": [row],
        }
        for page, row in enumerate(rows, start=1)
    })
    monkeypatch.setattr("urllib.request.urlopen", transport)

    result = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000", org_id="gshk0001211", document_kind="annual_report", **query,
    )

    assert result.coverage_reason == "conflicting_page_header"
    assert result.complete is False
    assert result.covered_raw == zero_page
    assert [row.announcement_id for row in result.records] == [
        row["announcementId"] for row in rows
    ]
    assert len(transport.requests) == zero_page


@pytest.mark.parametrize("more", [{"hasMore": True}, {"hasMore": False, "totalpages": 2}])
def test_zero_total_with_rows_and_a_continuation_reads_the_next_page(monkeypatch, more):
    from tests.unit.conftest import ReplayTransport

    transport = ReplayTransport(pages={
        "1": {"totalRecordNum": 0, "announcements": [replay_row("920050001")], **more},
        "2": {"totalRecordNum": 2, "hasMore": False, "announcements": [replay_row("920050002")]},
    })
    monkeypatch.setattr("urllib.request.urlopen", transport)

    result = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000", org_id="gshk0001211", document_kind="annual_report",
        as_of_date="2026-02-01",
    )

    assert result.complete is True
    assert result.coverage_reason is None
    assert [record.announcement_id for record in result.records] == ["920050001", "920050002"]
    assert [query["pageNum"] for query in transport.requests] == [["1"], ["2"]]
    assert any("declared zero records" in line for line in result.diagnostics)


@pytest.mark.parametrize("has_more", [True, False])
@pytest.mark.parametrize("advertised_total", [0, 1, 2])
def test_empty_page_in_a_finite_window_does_not_hide_later_rows(
    monkeypatch, has_more, advertised_total,
):
    from tests.unit.conftest import ReplayTransport

    transport = ReplayTransport(pages={
        "1": {"totalRecordNum": 2, "totalpages": 3, "hasMore": True,
              "announcements": [replay_row("920050001")]},
        "2": {"totalRecordNum": advertised_total, "totalpages": 3,
              "hasMore": has_more, "announcements": []},
        "3": {"totalRecordNum": 2, "totalpages": 3, "hasMore": False,
              "announcements": [replay_row("920050002")]},
    })
    monkeypatch.setattr("urllib.request.urlopen", transport)

    result = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000", org_id="gshk0001211", document_kind="annual_report", fiscal_year=2024,
    )

    assert result.complete is True
    assert [record.announcement_id for record in result.records] == ["920050001", "920050002"]
    assert [query["pageNum"] for query in transport.requests] == [["1"], ["2"], ["3"]]


@pytest.mark.parametrize("advertised_total", [0, 1])
def test_empty_page_with_provider_continuation_can_use_the_callers_finite_cap(
    monkeypatch, advertised_total,
):
    from tests.unit.conftest import ReplayTransport

    transport = ReplayTransport(pages={
        "1": {"totalRecordNum": advertised_total, "hasMore": True, "announcements": []},
        "2": {"totalRecordNum": 1, "hasMore": False, "announcements": [replay_row("920050001")]},
    })
    monkeypatch.setattr("urllib.request.urlopen", transport)

    result = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000", org_id="gshk0001211", document_kind="annual_report",
        fiscal_year=2024, max_pages=2,
    )

    assert result.complete is True
    assert [record.announcement_id for record in result.records] == ["920050001"]
    assert [query["pageNum"] for query in transport.requests] == [["1"], ["2"]]


def test_empty_continuation_stops_with_the_records_already_seen(monkeypatch):
    from tests.unit.conftest import ReplayTransport

    row = replay_row("920050001")
    transport = ReplayTransport(pages={
        "1": {"totalRecordNum": 2, "hasMore": True, "announcements": [row]},
        "2": {"totalRecordNum": 2, "hasMore": True, "announcements": []},
    })
    monkeypatch.setattr("urllib.request.urlopen", transport)

    result = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000", org_id="gshk0001211", document_kind="annual_report", fiscal_year=2024,
    )

    assert result.coverage_reason == "short_read"
    assert result.complete is False
    assert result.covered_raw == 1
    assert [record.announcement_id for record in result.records] == ["920050001"]
    assert [query["pageNum"] for query in transport.requests] == [["1"], ["2"]]


def test_repeated_page_stops_with_seen_records(monkeypatch):
    from tests.unit.conftest import ReplayTransport, replay_row

    row_a = replay_row("920010001")
    row_b = replay_row("920010002")
    transport = ReplayTransport(
        pages={
            "1": {"totalRecordNum": 5, "hasMore": True, "announcements": [row_a, row_b]},
            "2": {"totalRecordNum": 5, "hasMore": True, "announcements": [row_a, row_b]},
        },
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
    )

    assert report.complete is False
    assert report.coverage_reason == "repeated_page"
    # The repeated page is intercepted before it is parsed or counted.
    assert report.pages_read == 1
    assert report.next_page == 2
    assert report.covered_raw == 2
    assert report.duplicates_dropped == 0
    assert [r.announcement_id for r in report.records] == ["920010001", "920010002"]
    assert len(transport.requests) == 2


@pytest.mark.parametrize(
    ("probe_payload", "expected_state"),
    (
        (
            {"totalRecordNum": 3, "hasMore": False,
             "announcements": [replay_row("920020001", title="示例公司2024年临时决议")]},
            "window_empty",
        ),
        ({"totalRecordNum": 0, "hasMore": False, "announcements": []},
         "no_announcements"),
    ),
)
def test_confirmed_empty_window_is_classified_by_the_category_free_probe(
    monkeypatch, probe_payload, expected_state
):
    from tests.unit.conftest import ReplayTransport

    transport = ReplayTransport(
        pages={"1": {"totalRecordNum": 0, "hasMore": False, "announcements": []}},
        probe_page=probe_payload,
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
    )

    assert report.complete is True
    assert report.state == LoadState.CONFIRMED_EMPTY
    assert report.window_state == expected_state
    assert len(transport.requests) == 2  # main query + probe
    assert transport.requests[0]["seDate"] == ["2024-01-01~2025-12-31"]
    assert transport.requests[1]["seDate"] == [""]


def test_failed_probe_leaves_window_state_unverified_with_diagnostic(monkeypatch):
    from tests.unit.conftest import ReplayTransport
    import urllib.error

    class _ProbeFailureTransport(ReplayTransport):
        def __call__(self, request, *args, **kwargs):
            params = parse_qs_quiet(request)
            if params.get("category", [""])[0] == "":
                raise urllib.error.URLError("getaddrinfo failed")
            return super().__call__(request, *args, **kwargs)

    transport = _ProbeFailureTransport(
        pages={"1": {"totalRecordNum": 0, "hasMore": False, "announcements": []}},
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
    )

    assert report.complete is True
    assert report.state == LoadState.CONFIRMED_EMPTY
    assert report.window_state is None
    assert any("window probe failed" in line for line in report.diagnostics)


def parse_qs_quiet(request):
    from urllib.parse import parse_qs as _parse_qs

    return _parse_qs(
        (getattr(request, "data", None) or b"").decode("utf-8"),
        keep_blank_values=True,
    )


def test_summary_only_window_keeps_the_summary_at_client_level(monkeypatch):
    from tests.unit.conftest import ReplayTransport, replay_row

    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row(
                        "920030001",
                        title="示例公司2024年年度报告摘要",
                    )
                ],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="600000",
        org_id="gshk0001211",
        document_kind="annual_report",
        fiscal_year=2024,
    )

    # Summary exclusion is the adapter's safety layer, never the API client's.
    assert report.state == LoadState.READY
    assert [r.announcement_id for r in report.records] == ["920030001"]
    assert report.records[0].title.endswith("摘要")


# ---------------------------------------------------------------------------
# SID-G06 - Beijing exchange identity resolution (offline stubs)
#
# The stub models the real service: the full-text announcement query knows
# nothing about Beijing codes (it answers with an empty page), and the official
# stock directory is the only source that carries a BSE ``orgId``.
# ---------------------------------------------------------------------------


class _JsonStubResponse:
    def __init__(self, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.body = body
        self.offset = 0
        self.status = 200
        self.headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }

    def read(self, size: int = -1) -> bytes:
        chunk = self.body[self.offset :] if size < 0 else self.body[
            self.offset : self.offset + size
        ]
        self.offset += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> bool:
        return False


class _DirectoryTransport:
    """Serves the stock directory by GET and an empty page for every POST."""

    def __init__(self, rows) -> None:
        self.rows = rows
        self.requests: list[tuple[str, str, dict]] = []

    def __call__(self, request, *args, **kwargs):
        payload = getattr(request, "data", None)
        if payload is None:
            self.requests.append(("GET", request.full_url, {}))
            return _JsonStubResponse({"stockList": self.rows})
        params = urllib.parse.parse_qs(
            payload.decode("utf-8"), keep_blank_values=True
        )
        self.requests.append(("POST", request.full_url, params))
        # Reality: the full-text index has no BSE rows.
        return _JsonStubResponse(
            {"totalRecordNum": 0, "announcements": [], "totalpages": 0, "hasMore": False}
        )


def _directory_rows(*entries):
    return [
        {"code": code, "orgId": org_id, "zwjc": "示例", "pinyin": "", "category": "A股"}
        for code, org_id in entries
    ]


def _install_directory(monkeypatch, rows):
    transport = _DirectoryTransport(rows)
    monkeypatch.setattr("urllib.request.urlopen", transport)
    return transport


@pytest.mark.regression
@pytest.mark.parametrize(
    "stock_code,org_id",
    [
        ("920001", "9900037542"),
        ("920735", "gfbj0832735"),
        ("920808", "gfbj0872808"),
    ],
)
def test_bj_identity_resolves_from_the_official_directory(
    monkeypatch, stock_code, org_id
):
    """SID-G06: a BSE security resolves even though the search index has no row."""
    transport = _install_directory(
        monkeypatch, _directory_rows((stock_code, org_id))
    )

    assert CninfoAnnouncementClient().resolve_org_id(stock_code) == org_id
    # Identity must not depend on the announcement search that cannot see BSE.
    assert [method for method, _url, _p in transport.requests] == ["GET"]
    assert "szse_stock.json" in transport.requests[0][1]


@pytest.mark.regression
def test_identity_resolves_a_new_listing_that_only_published_a_q1_report(monkeypatch):
    """SID-G06: identity must not require an annual report to already exist.

    A Shenzhen listing whose only announcement so far is its first quarterly
    report: the restricted ``category_ndbg_szsh;`` query used to return nothing,
    so identity failed as ``org_id_unresolved``.  The category-free identity
    query finds the row and its ``orgId``.
    """
    from tests.unit.conftest import ReplayTransport, replay_row

    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row(
                        "301999001",
                        title="示例公司2026年第一季度报告",
                        sec_code="301999",
                        org_id="9900999999",
                    )
                ],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    assert CninfoAnnouncementClient().resolve_org_id("301999") == "9900999999"
    identity_request = transport.requests[0]
    # No annual-report category restriction, and the Shenzhen column.
    assert identity_request["category"] == [""]
    assert identity_request["column"] == ["szse"]


@pytest.mark.regression
def test_bj_identity_resolves_without_any_announcement_lookup(monkeypatch):
    """SID-G06: a BSE listing resolves from the directory alone."""
    transport = _install_directory(
        monkeypatch, _directory_rows(("920001", "9900123456"))
    )

    assert CninfoAnnouncementClient().resolve_org_id("920001") == "9900123456"
    assert [method for method, _url, _p in transport.requests] == ["GET"]


@pytest.mark.regression
def test_legacy_bj_code_is_refused_with_the_current_code(monkeypatch):
    """SID-G06: a pre-migration code must not read as a confirmed-empty company."""
    _install_directory(
        monkeypatch,
        _directory_rows(("832735", "gfbj0832735"), ("920735", "gfbj0832735")),
    )
    client = CninfoAnnouncementClient()

    with pytest.raises(CninfoApiError) as exc_info:
        client.resolve_org_id("832735")

    assert exc_info.value.error_code == "stock_code_migrated"
    assert exc_info.value.retryable is False
    assert "920735" in str(exc_info.value)


@pytest.mark.regression
def test_legacy_bj_code_with_explicit_org_id_is_refused_not_silently_empty(monkeypatch):
    """SID-G06: an injected orgId still cannot turn a migrated code into empty."""
    _install_directory(
        monkeypatch,
        _directory_rows(("872808", "gfbj0872808"), ("920808", "gfbj0872808")),
    )

    with pytest.raises(CninfoApiError) as exc_info:
        CninfoAnnouncementClient().discover_announcements_report(
            stock_code="872808",
            org_id="gfbj0872808",
            document_kind="annual_report",
            as_of_date="2026-06-01",
        )

    assert exc_info.value.error_code == "stock_code_migrated"
    assert "920808" in str(exc_info.value)


@pytest.mark.regression
def test_current_bj_code_never_costs_a_directory_fetch_for_discovery(monkeypatch):
    """SID-G06: an already-current BSE code needs no extra request."""
    from tests.unit.conftest import ReplayTransport, replay_row

    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row("920735001", sec_code="920735", org_id="gfbj0832735")
                ],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    report = CninfoAnnouncementClient().discover_announcements_report(
        stock_code="920735",
        org_id="gfbj0832735",
        document_kind="annual_report",
        as_of_date="2026-06-01",
    )

    assert [r.announcement_id for r in report.records] == ["920735001"]
    # Exactly one announcement page and no directory GET: a current 92xxxx code
    # is never re-resolved (a GET here would not even be parseable by the stub).
    assert len(transport.requests) == 1
    assert transport.requests[0]["column"] == ["bj"]


@pytest.mark.regression
def test_directory_is_fetched_once_per_client(monkeypatch):
    """SID-G06: the directory payload is read once, then reused."""
    transport = _install_directory(
        monkeypatch,
        _directory_rows(("920001", "9900037542"), ("920735", "gfbj0832735")),
    )
    client = CninfoAnnouncementClient()

    assert client.resolve_org_id("920001") == "9900037542"
    assert client.resolve_org_id("920735") == "gfbj0832735"
    assert [method for method, _url, _p in transport.requests] == ["GET"]


@pytest.mark.regression
def test_directory_bytes_are_charged_to_the_acquisition_budget(monkeypatch):
    """SID-G06: the directory read stays inside the caller's byte budget."""
    from src.stockinfo_dl.ports.acquisition_budget import ProviderAcquisitionBudget

    transport = _install_directory(
        monkeypatch, _directory_rows(("920001", "9900037542"))
    )
    budget = ProviderAcquisitionBudget(
        max_response_bytes=1024 * 1024, timeout_seconds=10.0, max_cost_usd="0"
    )

    assert (
        CninfoAnnouncementClient().resolve_org_id("920001", budget=budget)
        == "9900037542"
    )
    assert budget.response_bytes_used > 0
    assert transport.requests and transport.requests[0][0] == "GET"


@pytest.mark.regression
def test_directory_host_must_stay_on_the_cninfo_allowlist(monkeypatch):
    """KEEP SID-G09: the directory read uses the same host allowlist."""
    from src.stockinfo_dl.adapters import cninfo_api

    _install_directory(monkeypatch, _directory_rows(("920001", "9900037542")))
    monkeypatch.setattr(
        cninfo_api, "STOCK_DIRECTORY_URL", "https://example.com/szse_stock.json"
    )

    with pytest.raises(CninfoApiError) as exc_info:
        CninfoAnnouncementClient().resolve_org_id("920001")

    assert exc_info.value.error_code == "transport_url_host_not_allowed"


@pytest.mark.regression
@pytest.mark.parametrize(
    "stock_code,expected",
    [
        ("920001", "bj"),
        ("830799", "bj"),
        ("872808", "bj"),
        ("430047", "bj"),
        ("600000", "sse"),
        ("688981", "sse"),
        ("000651", "szse"),
        ("300750", "szse"),
    ],
)
def test_discovery_request_body_uses_the_bj_column(stock_code, expected):
    """SID-G06: discovery itself asks the right exchange, not just identity."""
    body = CninfoAnnouncementClient()._build_request_body(
        stock_code=stock_code,
        org_id="org",
        document_kind="annual_report",
        fiscal_year=2025,
        page_num=1,
        page_size=30,
    )
    params = urllib.parse.parse_qs(
        body.decode("utf-8"), keep_blank_values=True
    )
    assert params["column"] == [expected]
