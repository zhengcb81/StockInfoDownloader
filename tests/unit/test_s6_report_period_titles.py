"""SID-G07 — announcement titles must resolve to the real report period.

RED on ``f7b5493`` (published ``v2-clean-rewrite`` head before this lane):

* ``2024一季报`` loses its year because ``_YEAR_RE`` demanded ``年`` right
  after the four digits;
* ``2024年中报`` is not a semi-annual report at all (``中报`` / ``中期报告``
  were unknown tokens);
* ``2024Q3报告`` loses both the year and the quarter.

The public ``sid-cwp-adapter discover`` entry is exercised as a real CLI
subprocess.  Only the cninfo hosts are mapped onto a loopback server through
the existing offline provider bootstrap; request validation, pagination,
metadata filtering, adapter normalization and JSON serialization are the
production path.  No external network is touched.

The same file pins the conservative rule for a missing title year: an
authoritative category plus the announcement date may attribute the year only
inside that report kind's statutory disclosure window, and the basis must be
kept.  An unknown quarter, a category that disagrees with the title, or a date
outside the window must stay unknown — never guessed.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import parse_qs

import pytest

from tests.native_process_fixture import native_run
from stockinfo_dl.domain.report_metadata import report_metadata

_WORKTREE = Path(__file__).resolve().parents[2]
_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "cninfo"
_BOOTSTRAP = _WORKTREE / "tests" / "fixtures" / "g5_provider"

_SEC = "600000"
_ORG = "gshk0001211"
_NAME = "示例公司"
_AS_OF = "2026-04-01"

_ANNUAL = _FIXTURES / "s6_report_period_annual.json"
_SEMI = _FIXTURES / "s6_report_period_semi.json"
_QUARTERLY = _FIXTURES / "s6_report_period_quarterly.json"

# (provider_document_id, document_kind, fiscal_year, form_type, period, amended)
_EXPECTED = {
    "annual_report": [
        ("9100000001", "annual_report", 2024, "annual_report", "FY", True),
        ("9100000002", "annual_report", 2024, "annual_report", "FY", False),
        ("9100000003", "annual_report", 2025, "annual_report", "FY", False),
        ("9100000010", "annual_report", 2025, "annual_report", "FY", False),
    ],
    "semi_annual_report": [
        ("9100000004", "semi_annual_report", 2024, "interim_report", "H1", False),
        ("9100000005", "semi_annual_report", 2025, "interim_report", "H1", False),
    ],
    "quarterly_report": [
        ("9100000006", "quarterly_report", 2024, "quarterly_report", "Q1", False),
        ("9100000007", "quarterly_report", 2024, "quarterly_report", "Q3", False),
        ("9100000008", "quarterly_report", 2025, "quarterly_report", "Q1", False),
    ],
}


def _cninfo_ms(year: int, month: int, day: int) -> int:
    """China disclosure date (UTC+08:00) as CNINFO epoch milliseconds."""
    moment = datetime(year, month, day, 9, tzinfo=timezone(timedelta(hours=8)))
    return int(moment.timestamp() * 1000)


def _identity_page() -> bytes:
    payload = {
        "totalRecordNum": 1,
        "totalpages": 1,
        "hasMore": False,
        "announcements": [
            {
                "adjunctType": "PDF",
                "adjunctUrl": "finalpage/2025-03-25/9100000000.PDF",
                "announcementId": "9100000000",
                "announcementTime": 1742860800000,
                "announcementTitle": f"{_NAME}2024年年度报告",
                "orgId": _ORG,
                "secCode": _SEC,
                "secName": _NAME,
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _category_page(category: str) -> bytes:
    if "category_ndbg_szsh" in category:
        return _ANNUAL.read_bytes()
    if "category_bndbg_szsh" in category:
        return _SEMI.read_bytes()
    if "category_yjdbg_szsh" in category:
        return _QUARTERLY.read_bytes()
    raise AssertionError(f"unexpected category {category!r}")


class _CninfoLoopback:
    """Loopback stand-in for the cninfo identity and announcement endpoints."""

    def __init__(self) -> None:
        self.posts: list[dict[str, str]] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def _handler(self):
        state = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args, **kwargs) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802 - stdlib naming
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8")
                params = {
                    key: values[0] for key, values in parse_qs(raw).items()
                }
                state.posts.append(params)
                body = (
                    _identity_page()
                    if "searchkey" in params
                    else _category_page(params.get("category", ""))
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json;charset=UTF-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler

    @property
    def base(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def loopback():
    server = _CninfoLoopback()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _config(root: Path, document_kind: str) -> Path:
    path = root / f"config-{document_kind}.json"
    path.write_text(
        json.dumps(
            {
                "save_dir": str(root / "downloads"),
                "headless": True,
                "max_retries": 1,
                "timeout_seconds": 30,
                "browser": {"strategy": "playwright", "headless": True},
                "download": {"max_pages": 5, "download_delay": 0.0},
                "logging": {
                    "level": "WARNING",
                    "log_to_file": False,
                    "log_file": str(root / "logs" / "downloader.log"),
                },
                "pages": [],
                "companies": [],
                "test_cases": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _run_discover(
    root: Path, base_url: str, document_kind: str
) -> subprocess.CompletedProcess:
    payload = {
        "entity": _NAME,
        "security_id": _SEC,
        "document_kind": document_kind,
        "mode": "latest_as_of",
        "as_of_date": _AS_OF,
    }
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join((str(_BOOTSTRAP), str(_WORKTREE)))
    env["G5_LOOPBACK"] = base_url
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["RESEARCH_FEEDBACK_STATE_ROOT"] = str(root / "feedback-state")
    return native_run(
        [
            sys.executable,
            "-B",
            "-m",
            "src.company_wiki_adapter_cli",
            "discover",
            "--config",
            str(_config(root, document_kind)),
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(root),
        env=env,
        timeout=120,
        check=False,
    )


def _observed(candidate: dict) -> tuple:
    return (
        candidate["provider_document_id"],
        candidate["document_kind"],
        candidate["fiscal_year"],
        candidate["form_type"],
        candidate["fiscal_period"],
        candidate["amended"],
    )


def test_public_discover_normalizes_period_titles(tmp_path, loopback):
    observed = {}
    for kind in _EXPECTED:
        proc = _run_discover(tmp_path, loopback.base, kind)
        assert proc.returncode == 0, proc.stderr
        response = json.loads(proc.stdout)
        assert response["status"] == "ok"
        observed[kind] = [_observed(candidate) for candidate in response["candidates"]]
    assert observed == _EXPECTED


def test_public_discover_never_fabricates_the_unknown_period(tmp_path, loopback):
    proc = _run_discover(tmp_path, loopback.base, "quarterly_report")

    assert proc.returncode == 0, proc.stderr
    candidates = json.loads(proc.stdout)["candidates"]
    unknown = {"9100000009", "9100000011", "9100000012", "9100000013"}
    assert unknown.isdisjoint(item["provider_document_id"] for item in candidates)
    # Every emitted candidate carries a real quarter; the unknown one is absent
    # instead of being given an invented Q or year.
    assert {item["fiscal_period"] for item in candidates} == {"Q1", "Q3"}


@pytest.mark.parametrize(
    "title, expected",
    [
        (
            "示例公司2024一季报",
            ("quarterly_report", 2024, "quarterly_report", "Q1", False),
        ),
        (
            "示例公司2024年中报",
            ("semi_annual_report", 2024, "interim_report", "H1", False),
        ),
        (
            "示例公司2024Q3报告",
            ("quarterly_report", 2024, "quarterly_report", "Q3", False),
        ),
        (
            "示例公司2025中期报告",
            ("semi_annual_report", 2025, "interim_report", "H1", False),
        ),
        (
            "示例公司2024Q1报告",
            ("quarterly_report", 2024, "quarterly_report", "Q1", False),
        ),
        (
            "示例公司2024年第3季度报告",
            ("quarterly_report", 2024, "quarterly_report", "Q3", False),
        ),
        (
            "示例公司2024年一季度报告",
            ("quarterly_report", 2024, "quarterly_report", "Q1", False),
        ),
        (
            "示例公司2024年三季报",
            ("quarterly_report", 2024, "quarterly_report", "Q3", False),
        ),
        (
            "示例公司2024年第四季度报告",
            ("quarterly_report", 2024, "quarterly_report", "Q4", False),
        ),
        (
            "示例公司２０２４年年度报告",
            ("annual_report", 2024, "annual_report", "FY", False),
        ),
        (
            "示例公司２０２４Ｑ３报告",
            ("quarterly_report", 2024, "quarterly_report", "Q3", False),
        ),
        (
            "2024-2025年年度报告",
            ("annual_report", None, "annual_report", "FY", False),
        ),
        (
            "示例公司关于投资者关系活动记录表中报告的公告",
            ("other", None, "other", "UNKNOWN", False),
        ),
        (
            "示例公司2024年报",
            ("annual_report", 2024, "annual_report", "FY", False),
        ),
        (
            "示例公司2024中报",
            ("semi_annual_report", 2024, "interim_report", "H1", False),
        ),
        (
            "示例公司2024年半年度报告",
            ("semi_annual_report", 2024, "interim_report", "H1", False),
        ),
        (
            "示例公司2024\u3000年年度报告",
            ("annual_report", 2024, "annual_report", "FY", False),
        ),
        (
            "1998 年年度报告",
            ("annual_report", 1998, "annual_report", "FY", False),
        ),
        (
            "示例公司2024年年度报告摘要",
            ("annual_report", 2024, "annual_report", "FY", False),
        ),
        (
            "示例公司2024年年度报告（修订版）",
            ("annual_report", 2024, "annual_report", "FY", True),
        ),
        (
            "示例公司2024年年度报告（更正）",
            ("annual_report", 2024, "annual_report", "FY", True),
        ),
        (
            "示例公司2024年年度报告（更新后）",
            ("annual_report", 2024, "annual_report", "FY", True),
        ),
        (
            "示例公司2024年年度报告（修正版）",
            ("annual_report", 2024, "annual_report", "FY", True),
        ),
        (
            "示例公司2024年第一季度报告（更新后）",
            ("quarterly_report", 2024, "quarterly_report", "Q1", True),
        ),
        (
            "关于第20241234号年度报告的公告",
            ("annual_report", None, "annual_report", "FY", False),
        ),
    ],
)
def test_title_only_classification(title, expected):
    assert report_metadata(title) == expected


def test_single_argument_signature_and_five_tuple_are_unchanged():
    value = report_metadata("示例公司2024年年度报告")

    assert isinstance(value, tuple)
    assert len(value) == 5
    assert value == ("annual_report", 2024, "annual_report", "FY", False)


def test_explicit_title_year_wins_over_the_publication_date():
    from stockinfo_dl.domain.report_metadata import resolve_report_metadata

    resolved = resolve_report_metadata(
        "示例公司2024年年度报告（更正版）",
        category="annual_report",
        filing_date="2025-06-10",
    )

    assert resolved.fiscal_year == 2024
    assert resolved.year_basis == "title"
    assert resolved.year_evidence is None
    assert resolved.amended is True


@pytest.mark.parametrize(
    "title, category, filing_date, year, period",
    [
        ("年度报告", "annual_report", "2026-04-30", 2025, "FY"),
        ("年度报告", "category_ndbg_szsh", "2026-01-05", 2025, "FY"),
        ("半年度报告", "semi_annual_report", "2025-08-31", 2025, "H1"),
        ("中期报告", "category_bndbg_szsh", "2025-07-01", 2025, "H1"),
        ("第一季度报告", "quarterly_report", "2025-04-01", 2025, "Q1"),
        ("第一季度报告", "category_yjdbg_szsh", "2025-04-28", 2025, "Q1"),
        ("第一季度报告", "quarterly_report", "20250428", 2025, "Q1"),
        ("第一季度报告", "quarterly_report", "2025/04/28", 2025, "Q1"),
        ("第三季度报告", "quarterly_report", "2025-10-31", 2025, "Q3"),
    ],
)
def test_category_and_date_fallback_keeps_its_basis(
    title, category, filing_date, year, period
):
    from stockinfo_dl.domain.report_metadata import resolve_report_metadata

    resolved = resolve_report_metadata(
        title, category=category, filing_date=filing_date
    )

    assert (resolved.fiscal_year, resolved.fiscal_period) == (year, period)
    assert resolved.year_basis == "category_and_filing_date"
    assert resolved.year_evidence is not None
    expected_date = "2025-04-28" if filing_date in {"20250428", "2025/04/28"} else filing_date
    assert f"filing_date={expected_date};" in resolved.year_evidence
    assert "window=" in resolved.year_evidence


@pytest.mark.parametrize(
    "title, category, filing_date",
    [
        # outside the statutory window: a late/amended filing cannot be told
        # apart from the adjacent fiscal year.
        ("年度报告", "annual_report", "2025-05-06"),
        ("年度报告", "annual_report", "2025-12-31"),
        ("半年度报告", "semi_annual_report", "2025-09-01"),
        ("第三季度报告", "quarterly_report", "2025-11-03"),
        # the quarter itself is unknown, so no unique attribution exists.
        ("季度报告", "quarterly_report", "2025-04-28"),
        # Q2/Q4 have no statutory disclosure window, so no unique year exists.
        ("第二季度报告", "quarterly_report", "2025-06-30"),
        ("第四季度报告", "quarterly_report", "2026-01-31"),
        # an amendment may restate an older year; the filing date cannot decide it.
        ("年度报告（更正）", "annual_report", "2025-03-20"),
        ("第一季度报告（调整后）", "quarterly_report", "2025-04-28"),
        ("Q10报告", "quarterly_report", "2025-04-28"),
        # the authoritative category disagrees with the title kind.
        ("年度报告", "quarterly_report", "2025-04-28"),
        # no date, or an unusable date.
        ("年度报告", "annual_report", None),
        ("年度报告", "annual_report", "not-a-date"),
    ],
)
def test_uniqueness_failure_keeps_the_year_unknown(title, category, filing_date):
    from stockinfo_dl.domain.report_metadata import resolve_report_metadata

    resolved = resolve_report_metadata(
        title, category=category, filing_date=filing_date
    )

    assert resolved.fiscal_year is None
    assert resolved.year_basis == "unknown"
    assert resolved.year_evidence is None


@pytest.mark.parametrize(
    "title, period",
    [
        ("2024-2025年年度报告", "FY"),
        ("2024年—2025年年度报告", "FY"),
        ("2024-2025Q3报告", "Q3"),
        ("2024年-2025年中报", "H1"),
    ],
)
def test_cross_year_title_range_stays_unknown(title, period):
    from stockinfo_dl.domain.report_metadata import resolve_report_metadata

    resolved = resolve_report_metadata(title)

    assert resolved.fiscal_period == period

    assert resolved.fiscal_year is None
    assert resolved.year_basis == "ambiguous_year_range"
    assert "2024-2025" in resolved.year_evidence


def test_exact_mode_uses_the_same_category_and_date_fallback():
    from stockinfo_dl.domain.cninfo_records import filter_page

    payload = {
        "totalRecordNum": 1,
        "totalpages": 1,
        "hasMore": False,
        "announcements": [
            {
                "adjunctType": "PDF",
                "adjunctUrl": "finalpage/2025-04-28/9200000001.PDF",
                "announcementId": "9200000001",
                "announcementTime": _cninfo_ms(2025, 4, 28),
                "announcementTitle": "示例公司第一季度报告",
                "orgId": _ORG,
                "secCode": _SEC,
                "secName": _NAME,
            }
        ],
    }

    records, _state, _meta = filter_page(
        payload,
        stock_code=_SEC,
        document_kind="quarterly_report",
        fiscal_year=2025,
    )
    assert [record.announcement_id for record in records] == ["9200000001"]

    wrong_year, _state, _meta = filter_page(
        payload,
        stock_code=_SEC,
        document_kind="quarterly_report",
        fiscal_year=2024,
    )
    assert wrong_year == []


def test_body_only_year_is_not_invented():
    assert report_metadata("年度报告") == (
        "annual_report",
        None,
        "annual_report",
        "FY",
        False,
    )
