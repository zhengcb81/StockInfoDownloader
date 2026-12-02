"""Pure CNINFO JSON, disclosure metadata, and pagination facts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from . import constants as C
from .report_metadata import report_metadata
from .transport_states import LoadState

DETAIL_PAGE_BASE = C.BASE_URL + "/new/disclosure/detail"

class CninfoApiError(RuntimeError):
    """Typed error carrying stable ``error_code`` + ``retryable`` for upstream
    AdapterProcessError parsing. Never returned silently — always raises.
    """

    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        retryable: bool,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable
        self.http_status = http_status

@dataclass(frozen=True)
class CninfoAnnouncement:
    """Parsed single announcement record."""

    announcement_id: str
    filing_date: str  # disclosure calendar date in China (UTC+08:00)
    title: str
    sec_code: str
    sec_name: str
    org_id: str
    announcement_time_ms: int  # epoch milliseconds UTC
    adjunct_type: str
    adjunct_url: str  # relative path segment for transport URL
    transport_url: str  # frozen https://static.cninfo.com.cn/<adjunct_url>
    detail_url: str  # human-openable official detail page

@dataclass(frozen=True)
class PageMeta:
    """Raw (pre-filter) facts about one announcement page.

    Pagination completeness is decided from these, never from how many records
    survived the metadata filter — a page whose filter yields zero still proves
    nothing about how many raw records remain.
    """

    total: int
    raw_count: int
    totalpages: int | None
    has_more: bool


def validated_page(payload: dict) -> tuple[int, list, int | None, bool]:
    """Validate one page and return ``(total, raw records, totalpages, hasMore)``."""
    if "totalRecordNum" not in payload:
        raise CninfoApiError(
            "API response missing required 'totalRecordNum'",
            error_code="schema_drift",
            retryable=False,
        )
    total = payload.get("totalRecordNum")
    if not isinstance(total, int):
        # Some responses use string; coerce defensively.
        try:
            total = int(total)
        except (TypeError, ValueError) as exc:
            raise CninfoApiError(
                f"API 'totalRecordNum' must be int, got {type(total).__name__}",
                error_code="schema_drift",
                retryable=False,
            ) from exc
    announcements = payload.get("announcements")
    # The cninfo historical-announcement API returns ``announcements=null``
    # when the requested page has no more matches (totalRecordNum==0 on
    # that page). Phase 8 live probe confirmed this. Treat such empty
    # page as CONFIRMED_EMPTY, not schema drift — only require a list when
    # the API claims actual records on this page.
    if announcements is None:
        if total == 0:
            announcements = []
        else:
            raise CninfoApiError(
                "API 'announcements' is null but totalRecordNum>0",
                error_code="schema_drift",
                retryable=False,
            )
    elif not isinstance(announcements, list):
        raise CninfoApiError(
            f"API 'announcements' must be a list, got {type(announcements).__name__}",
            error_code="schema_drift",
            retryable=False,
        )
    raw_totalpages = payload.get("totalpages")
    try:
        totalpages = int(raw_totalpages) if raw_totalpages is not None else None
    except (TypeError, ValueError):
        totalpages = None
    if totalpages is not None and totalpages <= 0:
        totalpages = None
    return total, announcements, totalpages, bool(payload.get("hasMore"))


def filter_page(
    payload: dict,
    *,
    stock_code: str,
    document_kind: str,
    fiscal_year: int,
) -> tuple[list[CninfoAnnouncement], LoadState, PageMeta]:
    total, raw, totalpages, has_more = validated_page(payload)
    meta = PageMeta(
        total=total,
        raw_count=len(raw),
        totalpages=totalpages,
        has_more=has_more,
    )
    # Empty signal: total == 0 → CONFIRMED_EMPTY (regardless of announcements list)
    if total == 0:
        return [], LoadState.CONFIRMED_EMPTY, meta

    out: list[CninfoAnnouncement] = []
    for record in raw:
        parsed = parse_announcement(record, stock_code=stock_code)
        if parsed is None:
            continue
        kind, year, _form_type, _period, _amended = report_metadata(
            parsed.title,
            category=document_kind,
            filing_date=parsed.filing_date,
        )
        if year != fiscal_year or kind != document_kind:
            continue
        out.append(parsed)
    # Total > 0 means valid API response; READY even if filter yields 0.
    return out, LoadState.READY, meta


def filter_announcements(
    payload: dict,
    *,
    stock_code: str,
    document_kind: str,
    fiscal_year: int,
) -> tuple[list[CninfoAnnouncement], LoadState]:
    records, state, _meta = filter_page(
        payload,
        stock_code=stock_code,
        document_kind=document_kind,
        fiscal_year=fiscal_year,
    )
    return records, state


def filter_latest_page(
    payload: dict,
    *,
    stock_code: str,
    document_kind: str,
    cutoff: str,
    fiscal_period: str | None,
    form_type: str | None,
) -> tuple[list[CninfoAnnouncement], PageMeta]:
    total, raw, totalpages, has_more = validated_page(payload)
    meta = PageMeta(
        total=total,
        raw_count=len(raw),
        totalpages=totalpages,
        has_more=has_more,
    )
    if total == 0:
        return [], meta

    out: list[CninfoAnnouncement] = []
    for record in raw:
        parsed = parse_announcement(record, stock_code=stock_code)
        if parsed is None:
            continue
        kind, year, form, period, _amended = report_metadata(
            parsed.title,
            category=document_kind,
            filing_date=parsed.filing_date,
        )
        if kind != document_kind or year is None:
            continue
        if parsed.filing_date > cutoff:
            continue
        if not parsed.title.strip() or not parsed.adjunct_url.strip():
            continue
        if fiscal_period is not None and period != fiscal_period:
            continue
        if form_type is not None and form != form_type:
            continue
        out.append(parsed)
    return out, meta


def parse_announcement(
    record: dict,
    *,
    stock_code: str,
) -> CninfoAnnouncement | None:
    try:
        announcement_id = str(record["announcementId"])
        announcement_time_ms = int(record["announcementTime"])
        title = str(record["announcementTitle"])
        # A scoped query is not proof that each returned row belongs to it.
        sec_code = str(record.get("secCode") or "")
        sec_name = str(record.get("secName") or "")
        org_id = str(record.get("orgId") or "")
        adjunct_type = str(record.get("adjunctType") or "PDF")
        adjunct_url = str(record["adjunctUrl"])
    except (KeyError, ValueError, TypeError) as exc:
        raise CninfoApiError(
            f"announcement record schema drift: {exc}",
            error_code="schema_drift",
            retryable=False,
        ) from exc
    if sec_code != stock_code:
        return None
    # Epoch milliseconds are UTC instants; publication dates and the
    # official detail query use China disclosure time (UTC+08:00).
    dt = datetime.fromtimestamp(announcement_time_ms / 1000.0, tz=timezone(timedelta(hours=8)))
    filing_date = dt.date().isoformat()
    transport_url = f"https://static.cninfo.com.cn/{adjunct_url.lstrip('/')}"
    # detail URL: human-openable official detail page on www.cninfo.com.cn
    detail_time = dt.strftime("%Y-%m-%d %H:%M")
    detail_url = (
        f"{DETAIL_PAGE_BASE}?stockCode={sec_code}"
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
        adjunct_type=adjunct_type,
        adjunct_url=adjunct_url,
        transport_url=transport_url,
        detail_url=detail_url,
    )
