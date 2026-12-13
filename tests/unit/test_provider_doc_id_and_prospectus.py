"""Unit and contract tests for provider_document_id filtering and prospectus discovery."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest

from src.stockinfo_dl.adapters import cninfo_api as cninfo_api_mod
from src.stockinfo_dl.adapters.cninfo_api import CninfoAnnouncementClient
from src.stockinfo_dl.adapters.company_wiki_adapter import StockInfoCompanyWikiAdapter
from src.stockinfo_dl.cli import company_wiki_adapter_cli as adapter_cli
from src.stockinfo_dl.cli.adapter_input import decode_candidate, decode_discovery
from src.stockinfo_dl.domain import constants as C
from src.stockinfo_dl.domain.cninfo_records import (
    filter_latest_page,
    filter_page,
    parse_announcement,
)
from src.stockinfo_dl.domain.disclosure_contract import (
    AdapterDiscoveryRequest,
    DisclosureCandidate,
)
from src.stockinfo_dl.domain.report_metadata import report_metadata, resolve_report_metadata
from src.stockinfo_dl.domain.transport_states import LoadState
from tests.unit.conftest import ReplayTransport, replay_row


def _cninfo_ms(year: int, month: int, day: int, hour: int = 9) -> int:
    moment = datetime(year, month, day, hour, tzinfo=timezone(timedelta(hours=8)))
    return int(moment.timestamp() * 1000)


class _FakePdfResponse:
    def __init__(self, body: bytes, *, content_type: str = "application/pdf") -> None:
        self._body = body
        self._offset = 0
        self.status = 200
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

    def __enter__(self) -> _FakePdfResponse:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


def _cli_env(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setenv("RESEARCH_FEEDBACK_STATE_ROOT", str(root / "state"))
    monkeypatch.delenv("SID_ENABLE_FEEDBACK", raising=False)
    monkeypatch.setattr(
        "src.stockinfo_dl.cli.company_wiki_adapter_cli.load_config",
        lambda *_a, **_k: {
            "save_dir": str(root / "downloads"),
            "download": {
                "max_pages": 5,
                "discovery_max_pages": None,
                "download_delay": 0.0,
            },
            "logging": {"level": "INFO", "log_to_file": False},
        },
    )


def _cli_invoke(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], payload: dict[str, Any]
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(
        adapter_cli.sys,
        "stdin",
        io.StringIO(json.dumps(payload, ensure_ascii=False)),
    )
    monkeypatch.setattr(adapter_cli.sys, "stdout", stdout)
    monkeypatch.setattr(adapter_cli.sys, "stderr", stderr)
    code = adapter_cli.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


# ---------------------------------------------------------------------------
# 1. provider_document_id filtering
# ---------------------------------------------------------------------------


def test_adapter_discovery_request_provider_document_id_and_positional_compat() -> None:
    legacy = AdapterDiscoveryRequest("600000", "示例公司", "annual_report", 2024)
    assert legacy.mode == "exact"
    assert legacy.fiscal_year == 2024
    assert legacy.provider_document_id is None

    pinned = AdapterDiscoveryRequest(
        stock_code="002594",
        stock_name="比亚迪",
        document_kind="annual_report",
        fiscal_year=2024,
        provider_document_id="1222881999",
    )
    assert pinned.provider_document_id == "1222881999"

    for bad in ("", "   ", " 1222881999", "1222881999 ", 1222881999):
        with pytest.raises(ValueError, match="provider_document_id"):
            AdapterDiscoveryRequest(
                stock_code="002594",
                stock_name="比亚迪",
                document_kind="annual_report",
                fiscal_year=2024,
                provider_document_id=bad,  # type: ignore[arg-type]
            )


def test_decode_discovery_provider_document_id_and_prospectus_exact_null_year() -> None:
    periodic_pinned = decode_discovery(
        {
            "entity": "比亚迪",
            "security_id": "002594",
            "document_kind": "annual_report",
            "fiscal_year": 2024,
            "provider_document_id": "1222881999",
        }
    )
    assert periodic_pinned.mode == "exact"
    assert periodic_pinned.fiscal_year == 2024
    assert periodic_pinned.provider_document_id == "1222881999"

    prospectus_pinned = decode_discovery(
        {
            "entity": "中微公司",
            "security_id": "688012",
            "document_kind": "prospectus",
            "mode": "exact",
            "fiscal_year": None,
            "provider_document_id": "1206458732",
        }
    )
    assert prospectus_pinned.mode == "exact"
    assert prospectus_pinned.document_kind == "prospectus"
    assert prospectus_pinned.fiscal_year is None
    assert prospectus_pinned.provider_document_id == "1206458732"

    # Periodic exact discovery still strictly requires an integer fiscal_year
    # even when provider_document_id is supplied.
    for kind in ("annual_report", "semi_annual_report", "quarterly_report"):
        with pytest.raises(ValueError, match="fiscal_year is required"):
            decode_discovery(
                {
                    "entity": "示例公司",
                    "security_id": "600000",
                    "document_kind": kind,
                    "mode": "exact",
                    "fiscal_year": None,
                    "provider_document_id": "1222881999",
                }
            )

    with pytest.raises(ValueError, match="fiscal_year is required"):
        decode_discovery(
            {
                "entity": "中微公司",
                "security_id": "688012",
                "document_kind": "prospectus",
                "mode": "exact",
                "fiscal_year": True,
                "provider_document_id": "1206458732",
            }
        )


def test_discover_with_coverage_filters_pinned_accession_among_same_period_siblings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = replay_row(
        "1222881496",
        title="比亚迪股份有限公司2024年年度报告",
        sec_code="002594",
        org_id="gshk0001211",
        ms=_cninfo_ms(2025, 3, 25),
    )
    revised = replay_row(
        "1222881999",
        title="比亚迪股份有限公司2024年年度报告（修订版）",
        sec_code="002594",
        org_id="gshk0001211",
        ms=_cninfo_ms(2025, 4, 26),
    )
    page = {
        "totalRecordNum": 2,
        "totalpages": 1,
        "hasMore": False,
        "announcements": [original, revised],
    }

    transport = ReplayTransport(pages={"1": page})
    monkeypatch.setattr("urllib.request.urlopen", transport)
    adapter = StockInfoCompanyWikiAdapter(None, cninfo_client=CninfoAnnouncementClient())

    unpinned, _report = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            document_kind="annual_report",
            fiscal_year=2024,
            org_id="gshk0001211",
        )
    )
    assert [c.provider_document_id for c in unpinned] == ["1222881496", "1222881999"]

    pinned_revised, report_revised = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            document_kind="annual_report",
            fiscal_year=2024,
            org_id="gshk0001211",
            provider_document_id="1222881999",
        )
    )
    assert [c.provider_document_id for c in pinned_revised] == ["1222881999"]
    assert pinned_revised[0].amended is True
    assert report_revised.complete is True

    pinned_missing, report_missing = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="002594",
            stock_name="比亚迪",
            document_kind="annual_report",
            fiscal_year=2024,
            org_id="gshk0001211",
            provider_document_id="9999999999",
        )
    )
    assert pinned_missing == ()
    assert report_missing.complete is True


def test_cli_discover_honors_provider_document_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _cli_env(monkeypatch, tmp_path)
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 2,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [
                    replay_row(
                        "1222881496",
                        title="示例公司2024年年度报告",
                        sec_code="600000",
                        org_id="gshk0001211",
                        ms=_cninfo_ms(2025, 3, 25),
                    ),
                    replay_row(
                        "1222881999",
                        title="示例公司2024年年度报告（修订版）",
                        sec_code="600000",
                        org_id="gshk0001211",
                        ms=_cninfo_ms(2025, 4, 26),
                    ),
                ],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    code, stdout, stderr = _cli_invoke(
        monkeypatch,
        ["discover"],
        {
            "entity": "示例公司",
            "security_id": "600000",
            "document_kind": "annual_report",
            "fiscal_year": 2024,
            "org_id": "gshk0001211",
            "provider_document_id": "1222881496",
        },
    )
    assert code == 0, stderr
    response = json.loads(stdout)
    assert [c["provider_document_id"] for c in response["candidates"]] == ["1222881496"]


# ---------------------------------------------------------------------------
# 2. Native prospectus discovery, classification, contract & fetch roundtrip
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected_amended"),
    [
        ("中微半导体设备（上海）股份有限公司首次公开发行股票并在科创板上市招股说明书", False),
        ("宁德时代新能源科技股份有限公司首次公开发行股票并在创业板上市招股说明书", False),
        ("杭州海康威视数字技术股份有限公司首次公开发行股票招股说明书", False),
        ("贵州茅台酒股份有限公司首次公开发行股票招股说明书", False),
        ("首次公开发行股票并在科创板上市 招股说明书（注册稿）", False),
        ("首次公开发行股票招股说明书暨上市公告书", False),
        ("首次公开发行股票招股说明书（修订版）", True),
        ("2019年首次公开发行股票招股说明书", False),
        ("首次公开发行股票并在科创板上市招股说明书（2020年半年报财务数据更新版）", False),
        ("首次公开发行股票招股说明书（2021年年报更新版）", False),
        ("首次公开发行股票招股说明书（2020年一季报更新版）", False),
        ("首次公开发行股票并在科创板上市<em>招股</em><em>说明书</em>", False),
        ("首次公开发行股票并在科创板上市<EM>招股说明书</EM>", False),
    ],
)
def test_report_metadata_classifies_official_ipo_prospectus_titles(
    title: str, expected_amended: bool
) -> None:
    assert report_metadata(
        title, category="category_sf_szsh", filing_date="2019-07-08"
    ) == ("prospectus", None, "prospectus", "UNKNOWN", expected_amended)

    resolved = resolve_report_metadata(
        title, category="prospectus", filing_date="2019-07-08"
    )
    assert resolved.document_kind == "prospectus"
    assert resolved.form_type == "prospectus"
    assert resolved.fiscal_period == "UNKNOWN"
    assert resolved.fiscal_year is None
    assert resolved.year_basis == "unknown"
    assert resolved.amended is expected_amended


@pytest.mark.parametrize(
    "title",
    [
        "董事、监事、高级管理人员对首次公开发行股票招股说明书的确认意见",
        "关于刊发H股招股说明书的公告",
        "关于刊登H股招股说明书的公告",
        "中微公司：关于刊登H股招股说明书的公告",
        "关于<em>招股</em><em>说明书</em>的确认意见",
        "招股说明书修订公告",
        "招股说明书修订公告（更新后）",
        "招股说明书差异对照表",
        "招股说明书签署页",
        "招股说明书签字盖章页",
        "关于招股说明书的专项报告",
        "首次公开发行股票招股说明书附件",
        "首次公开发行股票招股说明书附表",
        "招股说明书财务数据复核报告",
        "招股说明书审阅报告",
        "首次公开发行股票招股说明书保荐工作报告",
        "关于招股说明书的保荐报告",
        "首次公开发行股票并在科创板上市招股说明书摘要",
        "首次公开发行股票并在创业板上市招股说明书附录",
        "首次公开发行股票招股说明书提示性公告",
        "刊登首次公开发行股票招股说明书提示公告",
        "关于首次公开发行股票招股说明书的法律意见书",
        "关于首次公开发行股票招股说明书的发行保荐书",
        "关于招股说明书反馈意见的回复",
        "关于首轮审核问询函的回复（招股说明书修订）",
        "关于招股说明书（申报稿）与（注册稿）差异情况的说明",
        "首次公开发行股票招股说明书更正公告",
        "首次公开发行股票招股说明书补充公告",
        "保荐机构关于招股说明书的核查意见",
        "关于招股说明书不存在虚假记载的承诺",
        "发行人关于招股说明书的声明",
        "招股说明书财务数据鉴证报告",
        "招股说明书相关审计报告",
        "首次公开发行股票招股说明书备查文件",
    ],
)
def test_report_metadata_filters_out_prospectus_satellite_notices(title: str) -> None:
    kind, year, form_type, period, _amended = report_metadata(
        title, category="category_sf_szsh", filing_date="2019-07-08"
    )
    assert (kind, form_type, period) == ("other", "other", "UNKNOWN")
    assert year is None


def test_cninfo_request_body_for_prospectus_uses_category_sf_and_searchkey() -> None:
    client = CninfoAnnouncementClient()
    prospectus_body = client._build_request_body(
        stock_code="688012",
        org_id="9900038991",
        document_kind="prospectus",
        fiscal_year=None,
        page_num=1,
        page_size=30,
        se_date="1990-01-01~2026-06-01",
    )
    params = parse_qs(prospectus_body.decode("utf-8"), keep_blank_values=True)
    assert params["category"] == ["category_sf_szsh"]
    assert params["searchkey"] == ["招股说明书"]
    assert params["isHLtitle"] == ["false"]
    assert params["column"] == ["sse"]
    assert params["stock"] == ["688012,9900038991"]
    assert params["seDate"] == ["1990-01-01~2026-06-01"]

    # Periodic requests remain unchanged (no searchkey injected, isHLtitle=true).
    annual_body = client._build_request_body(
        stock_code="688012",
        org_id="9900038991",
        document_kind="annual_report",
        fiscal_year=2024,
        page_num=1,
        page_size=30,
    )
    annual_params = parse_qs(annual_body.decode("utf-8"), keep_blank_values=True)
    assert annual_params["category"] == ["category_ndbg_szsh"]
    assert annual_params["isHLtitle"] == ["true"]
    assert "searchkey" not in annual_params


def test_prospectus_latest_window_defaults_to_1990_and_honors_since_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ipo_2001 = replay_row(
        "5890123",
        title="贵州茅台酒股份有限公司首次公开发行股票招股说明书",
        sec_code="600519",
        org_id="gssh0600519",
        ms=_cninfo_ms(2001, 7, 25),
    )
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [ipo_2001],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    client = CninfoAnnouncementClient()
    full_report = client.discover_announcements_report(
        stock_code="600519",
        org_id="gssh0600519",
        document_kind="prospectus",
        as_of_date="2026-06-01",
    )
    assert transport.requests[0]["seDate"] == ["1990-01-01~2026-06-01"]
    assert transport.requests[0]["category"] == ["category_sf_szsh"]
    assert transport.requests[0]["searchkey"] == ["招股说明书"]
    assert full_report.window == "1990-01-01~2026-06-01"
    assert [r.announcement_id for r in full_report.records] == ["5890123"]

    # Watermarked daily refresh honors discovery_since_date instead of 1990-01-01.
    empty_transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 0,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", empty_transport)
    incremental_report = client.discover_announcements_report(
        stock_code="600519",
        org_id="gssh0600519",
        document_kind="prospectus",
        as_of_date="2026-06-01",
        discovery_since_date="2026-05-25",
    )
    assert empty_transport.requests[0]["seDate"] == ["2026-05-25~2026-06-01"]
    assert incremental_report.window == "2026-05-25~2026-06-01"
    assert incremental_report.records == ()
    assert incremental_report.state == LoadState.CONFIRMED_EMPTY


def test_prospectus_exact_without_fiscal_year_uses_1990_to_today_and_since_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ipo_2019 = replay_row(
        "1206458732",
        title="首次公开发行股票并在科创板上市招股说明书",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 1,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [ipo_2019],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)
    china_day = date(2026, 12, 14)
    monkeypatch.setattr(cninfo_api_mod, "_china_today", lambda: china_day)

    client = CninfoAnnouncementClient()
    report = client.discover_announcements_report(
        stock_code="688012",
        org_id="9900038991",
        document_kind="prospectus",
        fiscal_year=None,
    )
    assert transport.requests[0]["seDate"] == ["1990-01-01~2026-12-14"]
    assert [r.announcement_id for r in report.records] == ["1206458732"]

    report_since = client.discover_announcements_report(
        stock_code="688012",
        org_id="9900038991",
        document_kind="prospectus",
        fiscal_year=None,
        discovery_since_date="2019-07-01",
    )
    assert transport.requests[1]["seDate"] == ["2019-07-01~2026-12-14"]
    assert [r.announcement_id for r in report_since.records] == ["1206458732"]


def test_exact_prospectus_honors_as_of_date_cutoff_and_caps_se_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft_before = replay_row(
        "1206400001",
        title="首次公开发行股票并在科创板上市招股说明书（注册稿）",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 6, 28),
    )
    final_after = replay_row(
        "1206458732",
        title="首次公开发行股票并在科创板上市招股说明书",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 2,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [draft_before, final_after],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    adapter = StockInfoCompanyWikiAdapter(None, cninfo_client=CninfoAnnouncementClient())
    # Exact prospectus with fiscal_year=None and as_of_date="2019-07-01"
    candidates, report = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="688012",
            stock_name="中微公司",
            document_kind="prospectus",
            fiscal_year=None,
            org_id="9900038991",
            mode="exact",
            as_of_date="2019-07-01",
        )
    )
    assert transport.requests[0]["seDate"] == ["1990-01-01~2019-07-01"]
    assert report.window == "1990-01-01~2019-07-01"
    assert [c.provider_document_id for c in candidates] == ["1206400001"]

    # Exact prospectus with integer fiscal_year=2019 and as_of_date="2019-07-01"
    candidates_fy, report_fy = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="688012",
            stock_name="中微公司",
            document_kind="prospectus",
            fiscal_year=2019,
            org_id="9900038991",
            mode="exact",
            as_of_date="2019-07-01",
        )
    )
    assert transport.requests[1]["seDate"] == ["2019-01-01~2019-07-01"]
    assert report_fy.window == "2019-01-01~2019-07-01"
    assert [c.provider_document_id for c in candidates_fy] == ["1206400001"]

    # Exact prospectus with as_of_date before fiscal_year window -> empty, no HTTP
    calls_before = len(transport.requests)
    empty_cands, empty_report = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="688012",
            stock_name="中微公司",
            document_kind="prospectus",
            fiscal_year=2019,
            org_id="9900038991",
            mode="exact",
            as_of_date="2018-12-31",
        )
    )
    assert empty_cands == ()
    assert empty_report.state == LoadState.CONFIRMED_EMPTY
    assert empty_report.pages_read == 0
    assert len(transport.requests) == calls_before


def test_em_highlighted_cninfo_prospectus_titles_strip_html_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _cli_env(monkeypatch, tmp_path)
    split_em = replay_row(
        "1206458732",
        title="首次公开发行股票并在科创板上市<em>招股</em><em>说明书</em>",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    whole_em = replay_row(
        "1206458733",
        title="首次公开发行股票并在科创板上市<em>招股说明书</em>（注册稿）",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 6, 28),
    )
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 2,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [split_em, whole_em],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    adapter = StockInfoCompanyWikiAdapter(None, cninfo_client=CninfoAnnouncementClient())
    candidates, _report = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="688012",
            stock_name="中微公司",
            document_kind="prospectus",
            fiscal_year=None,
            org_id="9900038991",
            mode="latest_as_of",
            as_of_date="2026-06-01",
        )
    )
    assert transport.requests[0]["isHLtitle"] == ["false"]
    assert [c.provider_document_id for c in candidates] == ["1206458732", "1206458733"]
    assert candidates[0].title == "首次公开发行股票并在科创板上市招股说明书"
    assert candidates[1].title == "首次公开发行股票并在科创板上市招股说明书（注册稿）"
    assert all("<em>" not in c.title.lower() and "</em>" not in c.title.lower() for c in candidates)

    pdf_bytes = b"%PDF-1.7\n" + b"H" * (C.MIN_FILE_SIZE + 512)
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_kw: _FakePdfResponse(pdf_bytes),
    )
    receipt = adapter.fetch(candidates[0], tmp_path / "staging")
    staged_name = Path(receipt.staged_path).name
    assert "em" not in staged_name.lower()
    assert "招股说明书" in staged_name


def test_prospectus_fiscal_period_filtering_stays_consistent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ipo = replay_row(
        "1206458732",
        title="首次公开发行股票并在科创板上市招股说明书",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    page = {
        "totalRecordNum": 1,
        "totalpages": 1,
        "hasMore": False,
        "announcements": [ipo],
    }

    for requested_period in ("IPO", "FY", "UNKNOWN"):
        latest_records, _meta = filter_latest_page(
            page,
            stock_code="688012",
            document_kind="prospectus",
            cutoff="2026-06-01",
            fiscal_period=requested_period,
            form_type=None,
        )
        assert latest_records == []

        exact_records, _state, _meta2 = filter_page(
            page,
            stock_code="688012",
            document_kind="prospectus",
            fiscal_year=None,
            fiscal_period=requested_period,
        )
        assert exact_records == []

    transport = ReplayTransport(pages={"1": page})
    monkeypatch.setattr("urllib.request.urlopen", transport)
    adapter = StockInfoCompanyWikiAdapter(None, cninfo_client=CninfoAnnouncementClient())
    assert (
        adapter.discover(
            AdapterDiscoveryRequest(
                stock_code="688012",
                stock_name="中微公司",
                document_kind="prospectus",
                fiscal_year=None,
                org_id="9900038991",
                mode="latest_as_of",
                as_of_date="2026-06-01",
                fiscal_period="IPO",
            )
        )
        == ()
    )


def test_parse_row_guards_whitespace_adjunct_type_and_null_adjunct_url() -> None:
    ws_adjunct = dict(
        replay_row(
            "1206458732",
            title="首次公开发行股票并在科创板上市招股说明书",
            sec_code="688012",
            org_id="9900038991",
            ms=_cninfo_ms(2019, 7, 8),
        ),
        adjunctType="   ",
    )
    null_url = dict(
        replay_row(
            "1206458733",
            title="首次公开发行股票并在科创板上市招股说明书",
            sec_code="688012",
            org_id="9900038991",
            ms=_cninfo_ms(2019, 7, 8),
        ),
        adjunctUrl=None,
    )
    null_title = dict(
        replay_row(
            "1206458734",
            title="首次公开发行股票并在科创板上市招股说明书",
            sec_code="688012",
            org_id="9900038991",
            ms=_cninfo_ms(2019, 7, 8),
        ),
        announcementTitle=None,
    )

    parsed_ws = parse_announcement(ws_adjunct, stock_code="688012")
    assert parsed_ws is not None
    assert parsed_ws.adjunct_type == "PDF"
    assert parse_announcement(null_url, stock_code="688012") is None
    assert parse_announcement(null_title, stock_code="688012") is None

    payload = {
        "totalRecordNum": 3,
        "totalpages": 1,
        "hasMore": False,
        "announcements": [ws_adjunct, null_url, null_title],
    }
    latest_records, latest_meta = filter_latest_page(
        payload,
        stock_code="688012",
        document_kind="prospectus",
        cutoff="2026-06-01",
        fiscal_period=None,
        form_type=None,
    )
    assert [r.announcement_id for r in latest_records] == ["1206458732"]
    assert latest_meta.skipped_records == 2

    exact_records, _state, exact_meta = filter_page(
        payload,
        stock_code="688012",
        document_kind="prospectus",
        fiscal_year=None,
    )
    assert [r.announcement_id for r in exact_records] == ["1206458732"]
    assert exact_meta.skipped_records == 2


def test_filter_page_and_filter_latest_page_prospectus_guards() -> None:
    good = replay_row(
        "1206458732",
        title="首次公开发行股票并在科创板上市招股说明书",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    satellite_confirm = replay_row(
        "1206458733",
        title="关于首次公开发行股票并在科创板上市招股说明书的确认意见",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    satellite_h_share = replay_row(
        "1206458734",
        title="关于刊发H股招股说明书的公告",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    wrong_stock = replay_row(
        "1206458735",
        title="首次公开发行股票并在科创板上市招股说明书",
        sec_code="300750",
        org_id="9900035000",
        ms=_cninfo_ms(2019, 7, 8),
    )
    post_cutoff = replay_row(
        "1206458736",
        title="首次公开发行股票并在科创板上市招股说明书",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 15),
    )
    non_pdf = dict(
        replay_row(
            "1206458737",
            title="首次公开发行股票并在科创板上市招股说明书",
            sec_code="688012",
            org_id="9900038991",
            ms=_cninfo_ms(2019, 7, 8),
        ),
        adjunctType="HTML",
    )
    empty_url = dict(
        replay_row(
            "1206458738",
            title="首次公开发行股票并在科创板上市招股说明书",
            sec_code="688012",
            org_id="9900038991",
            ms=_cninfo_ms(2019, 7, 8),
        ),
        adjunctUrl="",
    )
    payload = {
        "totalRecordNum": 7,
        "totalpages": 1,
        "hasMore": False,
        "announcements": [
            good,
            satellite_confirm,
            satellite_h_share,
            wrong_stock,
            post_cutoff,
            non_pdf,
            empty_url,
        ],
    }

    latest_records, _meta = filter_latest_page(
        payload,
        stock_code="688012",
        document_kind="prospectus",
        cutoff="2019-07-10",
        fiscal_period=None,
        form_type=None,
    )
    assert [r.announcement_id for r in latest_records] == ["1206458732"]

    exact_records, state, _meta2 = filter_page(
        payload,
        stock_code="688012",
        document_kind="prospectus",
        fiscal_year=None,
    )
    assert state == LoadState.READY
    assert [r.announcement_id for r in exact_records] == ["1206458732", "1206458736"]


def test_disclosure_candidate_allows_null_year_period_only_for_non_periodic() -> None:
    prospectus = DisclosureCandidate(
        candidate_id="cninfo:1206458732",
        provider="cninfo",
        provider_document_id="1206458732",
        identity_method="announcement_id",
        market="CN",
        entity="688012",
        title="首次公开发行股票并在科创板上市招股说明书",
        source_url="https://www.cninfo.com.cn/new/disclosure/detail?stockCode=688012&announcementId=1206458732",
        document_kind="prospectus",
        form_type="prospectus",
        filing_date="2019-07-08",
        fiscal_year=None,
        fiscal_period=None,
        language="zh-CN",
        amended=False,
        transport_url="https://static.cninfo.com.cn/finalpage/2019-07-08/1206458732.PDF",
        security_id="688012",
    )
    serialized = prospectus.to_dict()
    assert serialized["fiscal_year"] is None
    assert serialized["fiscal_period"] is None
    assert decode_candidate(serialized) == prospectus

    omitted = dict(serialized)
    omitted.pop("fiscal_year")
    omitted.pop("fiscal_period")
    assert decode_candidate(omitted) == prospectus

    for periodic_kind in ("annual_report", "semi_annual_report", "quarterly_report"):
        with pytest.raises(ValueError, match="fiscal_year must be an integer"):
            DisclosureCandidate(
                candidate_id="cninfo:1",
                provider="cninfo",
                provider_document_id="1",
                identity_method="announcement_id",
                market="CN",
                entity="600000",
                title="示例公司年度报告",
                source_url="https://www.cninfo.com.cn/new/disclosure/detail?announcementId=1",
                document_kind=periodic_kind,
                form_type=periodic_kind,
                filing_date="2025-03-25",
                fiscal_year=None,
                fiscal_period="FY",
                language="zh-CN",
                amended=False,
            )


def test_prospectus_adapter_filters_and_cli_discover_fetch_roundtrip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _cli_env(monkeypatch, tmp_path)
    ipo_final = replay_row(
        "1206458732",
        title="中微半导体设备（上海）股份有限公司首次公开发行股票并在科创板上市招股说明书",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    ipo_draft = replay_row(
        "1206400001",
        title="中微半导体设备（上海）股份有限公司首次公开发行股票并在科创板上市招股说明书（注册稿）",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 6, 20),
    )
    satellite = replay_row(
        "1206458799",
        title="首次公开发行股票并在科创板上市招股说明书摘要",
        sec_code="688012",
        org_id="9900038991",
        ms=_cninfo_ms(2019, 7, 8),
    )
    transport = ReplayTransport(
        pages={
            "1": {
                "totalRecordNum": 3,
                "totalpages": 1,
                "hasMore": False,
                "announcements": [ipo_final, ipo_draft, satellite],
            }
        }
    )
    monkeypatch.setattr("urllib.request.urlopen", transport)

    # Adapter-level keyword + exclusion + provider_document_id filtering
    adapter = StockInfoCompanyWikiAdapter(None, cninfo_client=CninfoAnnouncementClient())
    filtered, _report = adapter.discover_with_coverage(
        AdapterDiscoveryRequest(
            stock_code="688012",
            stock_name="中微公司",
            document_kind="prospectus",
            fiscal_year=None,
            org_id="9900038991",
            mode="latest_as_of",
            as_of_date="2026-06-01",
            allowed_keywords=("科创板",),
            excluded_keywords=("注册稿",),
        )
    )
    assert len(filtered) == 1
    assert filtered[0].provider_document_id == "1206458732"
    assert filtered[0].document_kind == "prospectus"
    assert filtered[0].form_type == "prospectus"
    assert filtered[0].fiscal_year is None
    assert filtered[0].fiscal_period is None

    # CLI discover in exact mode with provider_document_id and fiscal_year=None
    code, stdout, stderr = _cli_invoke(
        monkeypatch,
        ["discover"],
        {
            "entity": "中微公司",
            "security_id": "688012",
            "document_kind": "prospectus",
            "mode": "exact",
            "fiscal_year": None,
            "org_id": "9900038991",
            "provider_document_id": "1206458732",
        },
    )
    assert code == 0, stderr
    discovered = json.loads(stdout)
    assert discovered["status"] == "ok"
    assert len(discovered["candidates"]) == 1
    candidate_dict = discovered["candidates"][0]
    assert candidate_dict["provider_document_id"] == "1206458732"
    assert candidate_dict["document_kind"] == "prospectus"
    assert candidate_dict["form_type"] == "prospectus"
    assert candidate_dict["fiscal_year"] is None
    assert candidate_dict["fiscal_period"] is None
    assert candidate_dict["security_id"] == "688012"

    # CLI fetch roundtrip staging the prospectus PDF
    pdf_bytes = b"%PDF-1.7\n" + b"P" * (C.MIN_FILE_SIZE + 512)
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_kw: _FakePdfResponse(pdf_bytes),
    )
    staging_dir = tmp_path / "staging"
    fetch_code, fetch_stdout, fetch_stderr = _cli_invoke(
        monkeypatch,
        ["fetch", "--staging-dir", str(staging_dir)],
        {
            **candidate_dict,
            "adapter_payload_json": json.dumps(candidate_dict, ensure_ascii=False),
        },
    )
    assert fetch_code == 0, fetch_stderr
    fetched = json.loads(fetch_stdout)
    assert fetched["status"] == "ok"
    receipt = fetched["receipt"]
    staged_path = Path(receipt["staged_path"])
    assert staged_path.is_file()
    assert staged_path.resolve().is_relative_to(staging_dir.resolve())
    assert staged_path.read_bytes() == pdf_bytes
    assert receipt["provider_document_id"] == "1206458732"
    assert receipt["content_sha256"] == hashlib.sha256(pdf_bytes).hexdigest()
    assert receipt["byte_size"] == len(pdf_bytes)
    assert receipt["mime_type"] == "application/pdf"
