"""Pure CNINFO JSON, disclosure metadata, and pagination facts."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import re
from typing import Any
from urllib.parse import quote

from . import constants as C
from .report_metadata import report_metadata
from .transport_states import LoadState

DETAIL_PAGE_BASE = C.DETAIL_PAGE_BASE
_EM_TAG_RE = re.compile(r"</?em>", re.IGNORECASE)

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
    # Rows dropped by row-level validation on this page (missing or malformed
    # required fields).  A bad row must not abort the whole page read, so the
    # discovery owner counts it here and keeps going.
    skipped_records: int = 0


# Stable coverage-stop reasons carried by DiscoveryReport.coverage_reason when
# ``complete`` is False.  They let callers distinguish "nothing was found" from
# "the read did not finish" without parsing message text.
COVERAGE_PAGE_CAP = "page_cap_reached"
COVERAGE_BUDGET = "budget_exhausted"
COVERAGE_TRANSPORT = "transport_interrupted"
COVERAGE_PAGE_UNREADABLE = "page_unreadable"
COVERAGE_REPEATED_PAGE = "repeated_page"
COVERAGE_SHORT_READ = "short_read"
COVERAGE_CONFLICTING_HEADER = "conflicting_page_header"

# The window probe distinguishes a confirmed-empty read: the company published
# other announcement kinds in the window (``window_empty``) versus no
# announcements in CNINFO's date-unrestricted archive (``no_announcements``).
WINDOW_STATE_EMPTY = "window_empty"
WINDOW_STATE_NO_ANNOUNCEMENTS = "no_announcements"


@dataclass(frozen=True)
class DiscoveryReport:
    """Full discovery outcome: usable records plus honest coverage facts.

    ``records`` are deduplicated valid announcements in stable order.
    ``complete`` means the declared raw window was proven fully read;
    ``coverage_partial`` is its negative form and ``coverage_reason`` names the
    concrete stop cause when the read stopped early (page cap, budget,
    transport, repeated page, or upstream header contradictions).
    """

    records: tuple[CninfoAnnouncement, ...]
    state: LoadState
    complete: bool
    coverage_reason: str | None
    window: str | None
    pages_read: int
    page_cap: int | None
    next_page: int | None
    total_declared: int | None
    covered_raw: int
    skipped_records: int
    duplicates_dropped: int
    window_state: str | None
    diagnostics: tuple[str, ...]

    @property
    def coverage_partial(self) -> bool:
        return not self.complete

    def to_dict(self) -> dict:
        return {
            "state": self.state.value,
            "complete": self.complete,
            "coverage_partial": self.coverage_partial,
            "coverage_reason": self.coverage_reason,
            "window": self.window,
            "pages_read": self.pages_read,
            "page_cap": self.page_cap,
            "next_page": self.next_page,
            "total_declared": self.total_declared,
            "covered_raw": self.covered_raw,
            "skipped_records": self.skipped_records,
            "duplicates_dropped": self.duplicates_dropped,
            "window_state": self.window_state,
            "diagnostics": list(self.diagnostics),
        }

    @classmethod
    def from_compat(
        cls,
        records: list[CninfoAnnouncement],
        state: LoadState,
        *,
        note: str = "coverage synthesized from a compatibility client",
    ) -> "DiscoveryReport":
        """Build a report from a legacy ``(records, state)`` client reply.

        Compatibility clients predating the report entry cannot express
        coverage; their state is the only fact available, so a READY or
        CONFIRMED_EMPTY reply is treated as a complete read and anything else
        as an infrastructure failure with no coverage claim.
        """
        complete = state in (LoadState.READY, LoadState.CONFIRMED_EMPTY)
        return cls(
            records=tuple(records),
            state=state,
            complete=complete,
            coverage_reason=None if complete else "unknown",
            window=None,
            pages_read=0,
            page_cap=None,
            next_page=None,
            total_declared=None,
            covered_raw=len(records),
            skipped_records=0,
            duplicates_dropped=0,
            window_state=None,
            diagnostics=() if complete else (note,),
        )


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
        untyped_total: Any = total
        try:
            total = int(untyped_total)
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
    fiscal_year: int | None,
    fiscal_period: str | None = None,
    form_type: str | None = None,
    cutoff: str | None = None,
) -> tuple[list[CninfoAnnouncement], LoadState, PageMeta]:
    """Filter one exact-window page.

    ``fiscal_period``/``form_type``/``cutoff`` are optional narrowing hints the
    caller may set in exact mode as well; keeping them here (next to the
    latest-mode filters) means the announcement owner, not a downstream
    adapter, decides which records survive (SID-G01).
    """
    total, raw, totalpages, has_more = validated_page(payload)
    out: list[CninfoAnnouncement] = []
    skipped = 0
    for record in raw:
        parsed = _parse_row(record)
        if parsed is None:
            # One malformed row must not abort the page (or the whole batch);
            # it is counted so the caller can audit the skip honestly.
            skipped += 1
            continue
        if parsed.sec_code != stock_code:
            continue
        kind, year, form, period, _amended = report_metadata(
            parsed.title,
            category=document_kind,
            filing_date=parsed.filing_date,
        )
        if document_kind == "prospectus":
            if kind != "prospectus":
                continue
            if not parsed.title.strip() or not parsed.adjunct_url.strip():
                continue
            if parsed.adjunct_type.strip().upper() != "PDF":
                continue
            if fiscal_period is not None:
                continue
        else:
            if fiscal_year is None or year != fiscal_year or kind != document_kind:
                continue
            if fiscal_period is not None and period != fiscal_period:
                continue
        if cutoff is not None and parsed.filing_date > cutoff:
            continue
        if form_type is not None and form != form_type:
            continue
        out.append(parsed)
    meta = PageMeta(
        total=total,
        raw_count=len(raw),
        totalpages=totalpages,
        has_more=has_more,
        skipped_records=skipped,
    )
    empty = total == 0 and not raw and not has_more and (totalpages or 0) <= 1
    state = LoadState.CONFIRMED_EMPTY if empty else LoadState.READY
    return out, state, meta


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
    out: list[CninfoAnnouncement] = []
    skipped = 0
    for record in raw:
        parsed = _parse_row(record)
        if parsed is None:
            skipped += 1
            continue
        if parsed.sec_code != stock_code:
            continue
        kind, year, form, period, _amended = report_metadata(
            parsed.title,
            category=document_kind,
            filing_date=parsed.filing_date,
        )
        if document_kind == "prospectus":
            if kind != "prospectus":
                continue
            if parsed.adjunct_type.strip().upper() != "PDF":
                continue
            if fiscal_period is not None:
                continue
        else:
            if kind != document_kind or year is None:
                continue
            if fiscal_period is not None and period != fiscal_period:
                continue
        if parsed.filing_date > cutoff:
            continue
        if not parsed.title.strip() or not parsed.adjunct_url.strip():
            continue
        if form_type is not None and form != form_type:
            continue
        out.append(parsed)
    meta = PageMeta(
        total=total,
        raw_count=len(raw),
        totalpages=totalpages,
        has_more=has_more,
        skipped_records=skipped,
    )
    return out, meta


def _parse_row(record: dict) -> CninfoAnnouncement | None:
    """Parse one raw announcement row.  ``None`` marks a row-level invalid
    record (missing or malformed required field): the caller skips and counts
    it instead of aborting the whole page read.
    """
    try:
        raw_id = record["announcementId"]
        raw_title = record["announcementTitle"]
        raw_adjunct_url = record["adjunctUrl"]
        if raw_id is None or raw_title is None or raw_adjunct_url is None:
            return None
        announcement_id = str(raw_id)
        announcement_time_ms = int(record["announcementTime"])
        title = _EM_TAG_RE.sub("", str(raw_title))
        # A scoped query is not proof that each returned row belongs to it.
        sec_code = str(record.get("secCode") or "")
        sec_name = str(record.get("secName") or "")
        org_id = str(record.get("orgId") or "")
        raw_adjunct_type = record.get("adjunctType")
        adjunct_type = (
            str(raw_adjunct_type).strip()
            if raw_adjunct_type is not None
            else ""
        ) or "PDF"
        adjunct_url = str(raw_adjunct_url)
    except (KeyError, ValueError, TypeError):
        return None
    # Epoch milliseconds are UTC instants; publication dates and the
    # official detail query use China disclosure time (UTC+08:00).
    dt = datetime.fromtimestamp(announcement_time_ms / 1000.0, tz=timezone(timedelta(hours=8)))
    filing_date = dt.date().isoformat()
    transport_url = f"{C.STATIC_BASE_URL}/{adjunct_url.lstrip('/')}"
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


def parse_announcement(
    record: dict,
    *,
    stock_code: str,
) -> CninfoAnnouncement | None:
    """Parse one raw announcement row for ``stock_code``.

    ``None`` means the row is unusable for this query: either the row itself
    is malformed (missing or malformed required fields — the discovery owner
    skips and counts such rows rather than aborting the page) or the row
    belongs to a different security than the scoped query target.
    """
    parsed = _parse_row(record)
    if parsed is None:
        return None
    if parsed.sec_code != stock_code:
        return None
    return parsed


def merge_duplicate_records(
    prior: CninfoAnnouncement, duplicate: CninfoAnnouncement
) -> tuple[CninfoAnnouncement, str | None]:
    """Deterministically merge two parsed rows sharing one ``announcementId``.

    Returns the canonical record plus a diagnostic line when the two variants
    disagreed.  The outcome is independent of the order in which pages (and
    therefore variants) arrive:

    * same ``adjunct_url`` and announcement time → the same document; mutable
      display fields (title, secName, orgId, adjunctType) reconcile to the
      lexicographically largest observed value so page order cannot change
      the kept record; the diagnostic names the kept value and the dropped
      variant of every diverging field;
    * different bytes or a different time → a genuine identity conflict.  The
      newest variant (by time, then adjunct URL) is kept, and both variants
      are recorded in the diagnostic — nothing is silently overwritten.
    """
    if (
        prior.adjunct_url == duplicate.adjunct_url
        and prior.announcement_time_ms == duplicate.announcement_time_ms
    ):
        reconciled = {
            name: max(getattr(prior, name), getattr(duplicate, name))
            for name in ("title", "sec_name", "org_id", "adjunct_type")
            if getattr(prior, name) != getattr(duplicate, name)
        }
        if not reconciled:
            return prior, None
        merged = replace(prior, **reconciled)
        changed = ", ".join(
            f"{name} kept={getattr(merged, name)!r} dropped="
            f"{getattr(duplicate if getattr(merged, name) == getattr(prior, name) else prior, name)!r}"
            for name in reconciled
        )
        return merged, (
            f"announcement {prior.announcement_id} appeared again with differing "
            f"display fields ({changed}); kept deterministic canonical values"
        )
    if (duplicate.announcement_time_ms, duplicate.adjunct_url) > (
        prior.announcement_time_ms,
        prior.adjunct_url,
    ):
        newest, dropped = duplicate, prior
    else:
        newest, dropped = prior, duplicate
    return newest, (
        f"announcement {prior.announcement_id} conflicting payload: kept "
        f"{newest.adjunct_url} (time {newest.announcement_time_ms} ms); other "
        f"variant recorded but not used: {dropped.adjunct_url} "
        f"(time {dropped.announcement_time_ms} ms)"
    )
