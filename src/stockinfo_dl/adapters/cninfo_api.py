"""Coordinate CNINFO discovery, identity resolution and selected downloads."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
from urllib.parse import urlencode

from .cninfo_http import (
    ANNOUNCEMENT_API_ENDPOINT,
    TRANSPORT_HOSTS,
    CninfoHttpTransport,
    FetchedPdf,
)
from ..domain import constants as C
from ..domain.cninfo_records import (
    COVERAGE_BUDGET,
    COVERAGE_CONFLICTING_HEADER,
    COVERAGE_PAGE_CAP,
    COVERAGE_PAGE_UNREADABLE,
    COVERAGE_REPEATED_PAGE,
    COVERAGE_SHORT_READ,
    COVERAGE_TRANSPORT,
    WINDOW_STATE_EMPTY,
    WINDOW_STATE_NO_ANNOUNCEMENTS,
    CninfoAnnouncement,
    CninfoApiError,
    DiscoveryReport,
    PageMeta,
    filter_latest_page,
    filter_page,
    merge_duplicate_records,
    validated_page,
)
from ..domain.transport_states import LoadState
from ..observability.runtime_steps import checkpoint
from ..ports.acquisition_budget import AcquisitionBudgetExceeded, ProviderAcquisitionBudget


# latest windows start on Jan 1 of ``as_of.year - LATEST_WINDOW_YEARS``.
# The default widened from 2 to 3 natural years (SID-G04) so new listings and
# suspended/historical lookups are not rejected out of hand; every client can
# configure its own window via ``latest_window_years``.
LATEST_WINDOW_YEARS = 3
_PROSPECTUS_EPOCH_START = date(1990, 1, 1)
_CHINA_TZ = timezone(timedelta(hours=8))


def _china_today() -> date:
    """Current disclosure calendar date in China (UTC+08:00)."""
    return datetime.now(_CHINA_TZ).date()

# Official periodic categories differ. Quarterly discovery covers both Q1
# and Q3; existing title/period filters select the requested report.
_CATEGORY_PER_KIND = {
    "annual_report": "category_ndbg_szsh",
    "semi_annual_report": "category_bndbg_szsh",
    "quarterly_report": "category_yjdbg_szsh;category_sjdbg_szsh",
    "prospectus": "category_sf_szsh",
}

# Beijing Stock Exchange code prefixes.  A BJ listing is queried under the
# ``bj`` column, not ``szse``: the old "6 -> sse, everything else -> szse"
# mapping sent every BJ security (and every 8xx/43x/92x code) to the wrong
# exchange, so discovery failed (SID-G06).
_BJ_CODE_PREFIXES = ("8", "43", "83", "87", "92")

# The official stock directory names every listed security's ``orgId`` (and its
# current code).  BSE securities are absent from the full-text announcement
# index, so this is the only source that can resolve their identity (SID-G06).
STOCK_DIRECTORY_PATH = C.STOCK_DIRECTORY_PATH
STOCK_DIRECTORY_URL = C.STOCK_DIRECTORY_URL


# Opt-in env flag to run the extra category-free history probe on empty windows.
_ENV_PROBE_EMPTY_WINDOW = "SID_PROBE_EMPTY_WINDOW"


def market_column(stock_code: str) -> str:
    """Return the CNINFO ``column`` for one security code.

    ``sse`` for Shanghai (6xx), ``bj`` for Beijing (8/43/83/87/92 prefixes),
    ``szse`` for Shenzhen (000/001/002/003/300/301 and the rest).
    """
    code = stock_code.strip()
    if code.startswith("6"):
        return "sse"
    if code.startswith(_BJ_CODE_PREFIXES):
        return "bj"
    return "szse"


# Transport-family error codes that may stop a mid-read discovery and hand
# back the records seen so far instead of discarding them.
_TRANSPORT_STOP_CODES = frozenset({"upstream_unavailable", "upstream_timeout", "rate_limited"})


def _page_signature(payload: dict) -> str | None:
    """Stable signature of one raw page's announcement ids.

    Two consecutive pages with the same non-empty signature mean the upstream
    is serving the same rows again — a stop condition that must return the
    records already read instead of looping forever.
    """
    rows = payload.get("announcements")
    if not isinstance(rows, list) or not rows:
        return None
    ids = [
        str(row.get("announcementId"))
        for row in rows
        if isinstance(row, dict)
    ]
    if not ids:
        return None
    return "|".join(ids)


class CninfoAnnouncementClient:
    """Resolve identities and list disclosures using one owned CNINFO transport."""

    def __init__(
        self,
        *,
        user_agent: str = C.USER_AGENTS[0],
        timeout_seconds: float = 20.0,
        announcement_endpoint: str | None = None,
        latest_window_years: int = LATEST_WINDOW_YEARS,
        probe_empty_window: bool | None = None,
        retry_delays: tuple[float, ...] | None = None,
    ) -> None:
        if (
            isinstance(latest_window_years, bool)
            or not isinstance(latest_window_years, int)
            or latest_window_years <= 0
        ):
            raise CninfoApiError(
                "latest_window_years must be a positive integer",
                error_code="client_error",
                retryable=False,
            )
        self._latest_window_years = latest_window_years
        self._probe_empty_window = probe_empty_window
        self._transport = CninfoHttpTransport(
            user_agent=user_agent, timeout_seconds=timeout_seconds,
            announcement_endpoint=announcement_endpoint or ANNOUNCEMENT_API_ENDPOINT,
            retry_delays=retry_delays,
        )
        # ``code -> (orgId, current code)`` built from the official directory.
        # One fetch per client; only Beijing lookups ever populate it.
        self._directory: dict[str, tuple[str, str]] | None = None

    def _should_probe_empty_window(self) -> bool:
        if self._probe_empty_window is not None:
            return bool(self._probe_empty_window)
        return os.environ.get(_ENV_PROBE_EMPTY_WINDOW, "").strip().lower() in {
            "1", "true", "yes", "on",
        }

    def discover_announcements(
        self,
        *,
        stock_code: str,
        org_id: str,
        document_kind: str,
        fiscal_year: int | None = None,
        max_pages: int | None = None,
        budget: ProviderAcquisitionBudget | None = None,
        as_of_date: str | None = None,
        fiscal_period: str | None = None,
        form_type: str | None = None,
        discovery_since_date: str | None = None,
        cutoff_date: str | None = None,
    ) -> tuple[list[CninfoAnnouncement], LoadState]:
        """Discover announcements for one bounded window (list compat entry).

        Same discovery logic as :meth:`discover_announcements_report`; this
        historical two-tuple projection keeps its strict transport contract:
        transport interruptions, budget exhaustion and unusable responses
        raise their typed errors instead of returning partial coverage.
        ``as_of_date is None`` keeps the historical exact behaviour: one
        ``[fy-01-01, fy+1-12-31]`` window filtered on the requested year.
        ``as_of_date`` selects the latest mode: a single multi-natural-year
        window ending at ``as_of_date`` (or ``[discovery_since_date, as_of_date]``
        when an incremental lower bound is supplied).  ``max_pages=None`` (the
        default) reads the window to the end; an explicit cap stops with the
        records read so far and never raises.
        """
        report = self._discover_window(
            stock_code=stock_code,
            org_id=org_id,
            document_kind=document_kind,
            fiscal_year=fiscal_year,
            max_pages=max_pages,
            budget=budget,
            as_of_date=as_of_date,
            fiscal_period=fiscal_period,
            form_type=form_type,
            discovery_since_date=discovery_since_date,
            cutoff_date=cutoff_date,
            lenient=False,
        )
        return list(report.records), report.state

    def discover_announcements_report(
        self,
        *,
        stock_code: str,
        org_id: str,
        document_kind: str,
        fiscal_year: int | None = None,
        max_pages: int | None = None,
        budget: ProviderAcquisitionBudget | None = None,
        as_of_date: str | None = None,
        fiscal_period: str | None = None,
        form_type: str | None = None,
        discovery_since_date: str | None = None,
        cutoff_date: str | None = None,
    ) -> DiscoveryReport:
        """Discover announcements and report honest coverage facts.

        Returns a :class:`DiscoveryReport` whose ``records`` are the deduplicated
        valid announcements and whose coverage fields distinguish "the queried
        window is empty" from "the read did not finish".  When the caller's
        budget runs out, the transport breaks mid-read, or the upstream keeps
        repeating one page, the records seen so far are returned with
        ``coverage_partial=True`` and a stable ``coverage_reason`` instead of an
        exception.  ``window_state`` classifies a confirmed-empty read when
        raw rows were seen or when the optional archive probe is enabled.
        """
        return self._discover_window(
            stock_code=stock_code,
            org_id=org_id,
            document_kind=document_kind,
            fiscal_year=fiscal_year,
            max_pages=max_pages,
            budget=budget,
            as_of_date=as_of_date,
            fiscal_period=fiscal_period,
            form_type=form_type,
            discovery_since_date=discovery_since_date,
            cutoff_date=cutoff_date,
            lenient=True,
        )

    def _discover_window(
        self,
        *,
        stock_code: str,
        org_id: str,
        document_kind: str,
        fiscal_year: int | None,
        max_pages: int | None,
        budget: ProviderAcquisitionBudget | None,
        as_of_date: str | None,
        fiscal_period: str | None,
        form_type: str | None,
        discovery_since_date: str | None = None,
        cutoff_date: str | None = None,
        lenient: bool,
    ) -> DiscoveryReport:
        """One shared pagination engine for exact and latest windows.

        Pagination, invalid-row skipping and cross-page deduplication are
        owned here so every entry point (report, list, adapter, legacy) sees
        identical results.  Upstream total/header contradictions are recorded
        as diagnostics — they never abort a read or discard already-parsed
        pages.
        """
        # An explicit org_id skips identity resolution, so re-check the code
        # here: a pre-migration BSE code returns zero rows for the live feed and
        # would otherwise be reported as a confirmed-empty company (SID-G06).
        stock_code = self._current_bse_code(stock_code, budget)
        since_date: date | None = None
        if discovery_since_date is not None:
            try:
                since_date = date.fromisoformat(discovery_since_date)
            except (TypeError, ValueError) as exc:
                raise CninfoApiError(
                    f"discovery_since_date must be an ISO calendar date: {discovery_since_date!r}",
                    error_code="client_error",
                    retryable=False,
                ) from exc
        cutoff: date | None = None
        if cutoff_date is not None:
            try:
                cutoff = date.fromisoformat(cutoff_date)
            except (TypeError, ValueError) as exc:
                raise CninfoApiError(
                    f"cutoff_date must be an ISO calendar date: {cutoff_date!r}",
                    error_code="client_error",
                    retryable=False,
                ) from exc
        if max_pages is None:
            page_cap: int | None = None
        else:
            if isinstance(max_pages, bool) or not isinstance(max_pages, int):
                raise CninfoApiError(
                    "max_pages must be None or a positive integer",
                    error_code="client_error",
                    retryable=False,
                )
            page_cap = max(max_pages, 1)

        if as_of_date is not None:
            try:
                as_of = date.fromisoformat(as_of_date)
            except (TypeError, ValueError) as exc:
                raise CninfoApiError(
                    f"as_of_date must be an ISO calendar date: {as_of_date!r}",
                    error_code="client_error",
                    retryable=False,
                ) from exc
            if since_date is not None:
                if since_date > as_of:
                    raise CninfoApiError(
                        "discovery_since_date must not be after as_of_date",
                        error_code="client_error",
                        retryable=False,
                    )
                window_start = since_date
            elif document_kind == "prospectus":
                window_start = min(_PROSPECTUS_EPOCH_START, as_of)
            else:
                window_start = date(as_of.year - self._latest_window_years, 1, 1)
            se_date = f"{window_start.isoformat()}~{as_of.isoformat()}"

            def parse_page(raw_json: dict) -> tuple[list[CninfoAnnouncement], PageMeta]:
                return filter_latest_page(
                    raw_json,
                    stock_code=stock_code,
                    document_kind=document_kind,
                    cutoff=as_of.isoformat(),
                    fiscal_period=fiscal_period,
                    form_type=form_type,
                )

            body_year: int | None = None
        elif document_kind == "prospectus" and fiscal_year is None:
            end_date = cutoff if cutoff is not None else _china_today()
            if since_date is not None:
                if since_date > end_date:
                    return DiscoveryReport(
                        records=(),
                        state=LoadState.CONFIRMED_EMPTY,
                        complete=True,
                        coverage_reason=None,
                        window=None,
                        pages_read=0,
                        page_cap=page_cap,
                        next_page=None,
                        total_declared=0,
                        covered_raw=0,
                        skipped_records=0,
                        duplicates_dropped=0,
                        window_state=None,
                        diagnostics=(),
                    )
                start_date = since_date
            else:
                start_date = min(_PROSPECTUS_EPOCH_START, end_date)
            se_date = f"{start_date.isoformat()}~{end_date.isoformat()}"
            cutoff_iso = cutoff.isoformat() if cutoff is not None else None

            def parse_page(raw_json: dict) -> tuple[list[CninfoAnnouncement], PageMeta]:
                records, _state, meta = filter_page(
                    raw_json,
                    stock_code=stock_code,
                    document_kind=document_kind,
                    fiscal_year=None,
                    fiscal_period=fiscal_period,
                    form_type=form_type,
                    cutoff=cutoff_iso,
                )
                return records, meta

            body_year = None
        else:
            if isinstance(fiscal_year, bool) or not isinstance(fiscal_year, int):
                raise CninfoApiError(
                    "exact discovery requires an integer fiscal_year",
                    error_code="client_error",
                    retryable=False,
                )
            start_date = date(fiscal_year, 1, 1)
            end_date = date(fiscal_year + 1, 12, 31)
            if cutoff is not None and cutoff < end_date:
                end_date = cutoff
            if since_date is not None:
                if since_date > end_date:
                    return DiscoveryReport(
                        records=(),
                        state=LoadState.CONFIRMED_EMPTY,
                        complete=True,
                        coverage_reason=None,
                        window=None,
                        pages_read=0,
                        page_cap=page_cap,
                        next_page=None,
                        total_declared=0,
                        covered_raw=0,
                        skipped_records=0,
                        duplicates_dropped=0,
                        window_state=None,
                        diagnostics=(),
                    )
                if since_date > start_date:
                    start_date = since_date
            if start_date > end_date:
                return DiscoveryReport(
                    records=(),
                    state=LoadState.CONFIRMED_EMPTY,
                    complete=True,
                    coverage_reason=None,
                    window=None,
                    pages_read=0,
                    page_cap=page_cap,
                    next_page=None,
                    total_declared=0,
                    covered_raw=0,
                    skipped_records=0,
                    duplicates_dropped=0,
                    window_state=None,
                    diagnostics=(),
                )
            se_date = f"{start_date.isoformat()}~{end_date.isoformat()}"
            cutoff_iso = cutoff.isoformat() if cutoff is not None else None

            def parse_page(raw_json: dict) -> tuple[list[CninfoAnnouncement], PageMeta]:
                records, _state, meta = filter_page(
                    raw_json,
                    stock_code=stock_code,
                    document_kind=document_kind,
                    fiscal_year=fiscal_year,
                    fiscal_period=fiscal_period,
                    form_type=form_type,
                    cutoff=cutoff_iso,
                )
                return records, meta

            body_year = fiscal_year

        records_by_id: dict[str, CninfoAnnouncement] = {}
        order: list[str] = []
        diagnostics: list[str] = []
        skipped = 0
        duplicates = 0
        pages_read = 0
        covered_raw = 0
        total_declared: int | None = None
        complete = False
        reason: str | None = None
        fail_state = LoadState.INFRASTRUCTURE_FAIL
        prev_signature: str | None = None
        page_num = 0
        while True:
            page_num += 1
            if page_cap is not None and page_num > page_cap:
                reason = COVERAGE_PAGE_CAP
                declared = (
                    f"{covered_raw}/{total_declared} declared raw record(s)"
                    if total_declared is not None
                    else f"{covered_raw} raw record(s)"
                )
                diagnostics.append(
                    f"stopped at the {page_cap}-page cap after reading {declared} "
                    f"across {pages_read} page(s)"
                )
                break
            body = self._build_request_body(
                stock_code=stock_code,
                org_id=org_id,
                document_kind=document_kind,
                fiscal_year=body_year,
                page_num=page_num,
                page_size=30,
                se_date=se_date,
            )
            checkpoint("announcement-page", "dispatching", page=page_num, sent="unknown")
            try:
                raw_json = self._transport.post_json(body, budget=budget)
            except AcquisitionBudgetExceeded:
                # A budget stop only hands back partial coverage once at least
                # one page was read; with nothing seen the typed failure keeps
                # its historical contract (page-1 exhaustion still raises).
                if not lenient or pages_read == 0:
                    raise
                reason = COVERAGE_BUDGET
                diagnostics.append(
                    f"page {page_num}: acquisition budget exhausted; returning "
                    f"{len(order)} record(s) from {pages_read} page(s)"
                )
                break
            except CninfoApiError as exc:
                if exc.error_code in _TRANSPORT_STOP_CODES:
                    if not lenient or pages_read == 0:
                        raise
                    reason = COVERAGE_TRANSPORT
                    fail_state = (
                        LoadState.TIMEOUT
                        if exc.error_code == "upstream_timeout"
                        else LoadState.INFRASTRUCTURE_FAIL
                    )
                    diagnostics.append(
                        f"page {page_num}: transport interrupted ({exc.error_code}); "
                        f"returning {len(order)} record(s) from {pages_read} page(s)"
                    )
                    break
                if exc.error_code == "schema_drift" and lenient and pages_read > 0:
                    reason = COVERAGE_PAGE_UNREADABLE
                    diagnostics.append(
                        f"page {page_num}: response unusable ({exc}); returning "
                        f"{len(order)} record(s) from {pages_read} page(s)"
                    )
                    break
                raise
            signature = _page_signature(raw_json)
            if signature is not None and signature == prev_signature:
                reason = COVERAGE_REPEATED_PAGE
                diagnostics.append(
                    f"page {page_num}: upstream repeated the previous page; returning "
                    f"{len(order)} record(s) from {pages_read} page(s)"
                )
                break
            try:
                page_records, meta = parse_page(raw_json)
            except CninfoApiError as exc:
                if exc.error_code == "schema_drift" and lenient and pages_read > 0:
                    reason = COVERAGE_PAGE_UNREADABLE
                    diagnostics.append(
                        f"page {page_num}: response unusable ({exc}); returning "
                        f"{len(order)} record(s) from {pages_read} page(s)"
                    )
                    break
                raise
            checkpoint("announcement-page", "observed", page=page_num,
                       candidate_count=meta.raw_count, sent="sent")
            pages_read += 1
            prev_signature = signature
            if total_declared is not None and meta.total != total_declared:
                diagnostics.append(
                    f"page {page_num}: upstream totalRecordNum changed from "
                    f"{total_declared} to {meta.total}; continuing with a diagnostic"
                )
            total_declared = meta.total
            covered_raw += meta.raw_count
            skipped += meta.skipped_records
            if meta.skipped_records:
                diagnostics.append(
                    f"page {page_num}: skipped {meta.skipped_records} invalid "
                    "record(s) (missing or malformed required fields)"
                )
            for record in page_records:
                prior = records_by_id.get(record.announcement_id)
                if prior is None:
                    records_by_id[record.announcement_id] = record
                    order.append(record.announcement_id)
                    continue
                duplicates += 1
                merged, diagnostic = merge_duplicate_records(prior, record)
                records_by_id[record.announcement_id] = merged
                if diagnostic is not None:
                    diagnostics.append(f"page {page_num}: {diagnostic}")
            final_page = meta.totalpages is not None and page_num >= meta.totalpages
            more_declared_pages = meta.totalpages is not None and not final_page
            inconsistent_zero = meta.total == 0 and (
                covered_raw > 0 or meta.has_more or more_declared_pages
            )
            if inconsistent_zero:
                diagnostics.append(
                    f"page {page_num}: upstream declared zero records with "
                    f"{covered_raw} raw record(s) already received, "
                    f"hasMore={meta.has_more}, totalpages={meta.totalpages}"
                )

            # Decide continuation before evaluating the claimed total. A finite
            # range can contain empty pages or counters reflecting a moving feed.
            if more_declared_pages:
                if not meta.has_more and not inconsistent_zero:
                    diagnostics.append(
                        f"page {page_num}: hasMore=false but totalpages={meta.totalpages}; "
                        "reading the remaining declared pages"
                    )
                continue
            if meta.has_more and not final_page and (meta.raw_count or page_cap is not None):
                continue

            if inconsistent_zero:
                reason = COVERAGE_CONFLICTING_HEADER
                break
            if meta.has_more and final_page:
                reason = COVERAGE_CONFLICTING_HEADER
                diagnostics.append(f"page {page_num}: final declared page has hasMore=true")
                break
            if not meta.has_more and covered_raw >= meta.total:
                complete = True
                break
            if final_page or meta.raw_count == 0:
                reason = COVERAGE_SHORT_READ
                diagnostics.append(
                    f"page {page_num}: no usable continuation with only "
                    f"{covered_raw}/{meta.total} declared raw record(s) received"
                )
                break
            # There are still declared records, and this page made progress
            # despite the missing continuation signal.
            diagnostics.append(
                f"page {page_num}: hasMore=false with only "
                f"{covered_raw}/{meta.total} declared raw record(s); continuing"
            )
        records = [records_by_id[key] for key in order]
        if not complete:
            state = fail_state if not records else LoadState.READY
        elif not records:
            state = LoadState.CONFIRMED_EMPTY
        else:
            state = LoadState.READY
        window_state: str | None = None
        if complete and not records:
            if self._should_probe_empty_window():
                window_state, probe_diagnostic = self._probe_window_state(
                    stock_code=stock_code,
                    org_id=org_id,
                    budget=budget,
                )
                if probe_diagnostic is not None:
                    diagnostics.append(probe_diagnostic)
            elif covered_raw > 0:
                window_state = WINDOW_STATE_EMPTY
        return DiscoveryReport(
            records=tuple(records),
            state=state,
            complete=complete,
            coverage_reason=reason,
            window=se_date,
            pages_read=pages_read,
            page_cap=page_cap,
            next_page=None if complete else pages_read + 1,
            total_declared=total_declared,
            covered_raw=covered_raw,
            skipped_records=skipped,
            duplicates_dropped=duplicates,
            window_state=window_state,
            diagnostics=tuple(diagnostics),
        )

    def _stock_directory(
        self, budget: ProviderAcquisitionBudget | None
    ) -> dict[str, tuple[str, str]]:
        """Official ``code -> (orgId, current code)`` directory, fetched once.

        Beijing securities are missing from the full-text announcement index, so
        the announcement query can never resolve them; the published stock
        directory names each security's ``orgId`` and its current code (BSE
        re-coded 43/83/87 → 92).  The payload is a few hundred kilobytes, so it
        is read through the caller's byte budget once per client and reused.
        """
        if self._directory is not None:
            return self._directory
        payload = self._transport.get_json(STOCK_DIRECTORY_URL, budget=budget)
        rows = payload.get("stockList")
        if not isinstance(rows, list):
            raise CninfoApiError(
                "official stock directory is missing 'stockList'",
                error_code="schema_drift",
                retryable=False,
            )
        entries: dict[str, str] = {}
        current_bse_code: dict[str, str] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            code = str(row.get("code") or "").strip()
            org_id = str(row.get("orgId") or "").strip()
            if not code or not org_id:
                continue
            entries[code] = org_id
            if code.startswith("92"):
                current_bse_code.setdefault(org_id, code)
        directory = {
            code: (org_id, current_bse_code.get(org_id, code))
            for code, org_id in entries.items()
        }
        self._directory = directory
        return directory

    def _current_bse_code(
        self, stock_code: str, budget: ProviderAcquisitionBudget | None
    ) -> str:
        """Return the code CNINFO publishes for this security today.

        A pre-migration Beijing code (43/83/87) now returns zero rows from the
        announcement feed, which would look like a confirmed-empty company.
        Refuse it with the current code instead of answering "no documents"
        (SID-G06).  Non-Beijing and already-current codes never touch the
        directory.
        """
        code = stock_code.strip()
        if market_column(code) != "bj" or code.startswith("92"):
            return code
        entry = self._stock_directory(budget).get(code)
        if entry is None or entry[1] == code:
            return code
        raise CninfoApiError(
            f"cninfo publishes Beijing security {code} as {entry[1]} "
            "(BSE code migration); query the current code instead",
            error_code="stock_code_migrated",
            retryable=False,
        )

    def _probe_window_state(
        self,
        *,
        stock_code: str,
        org_id: str,
        budget: ProviderAcquisitionBudget | None,
    ) -> tuple[str | None, str | None]:
        """Check whether CNINFO has any archive entries for this company.

        The discovery window and filters still govern every returned
        candidate. A failed history probe leaves the distinction unverified.
        """
        sc = stock_code.strip()
        column = market_column(sc)
        body = urlencode(
            {
                "pageNum": "1",
                "pageSize": "30",
                "column": column,
                "tabName": "fulltext",
                "stock": f"{stock_code},{org_id}",
                "seDate": "",
                "category": "",
                "isHLtitle": "true",
            }
        ).encode("utf-8")
        checkpoint("window-probe", "dispatching", sent="unknown")
        try:
            payload = self._transport.post_json(body, budget=budget)
            total, raw, total_pages, has_more = validated_page(payload)
        except (AcquisitionBudgetExceeded, CninfoApiError) as exc:
            checkpoint("window-probe", "observed", sent="sent", classified=False)
            kind = getattr(exc, "error_code", None) or type(exc).__name__
            return None, f"window probe failed ({kind}); empty-window classification left unverified"
        conflicting_empty = total == 0 and (bool(raw) or has_more or (total_pages or 0) > 1)
        checkpoint("window-probe", "observed", sent="sent",
                   classified=not conflicting_empty, total=total)
        if conflicting_empty:
            return None, "window probe returned contradictory totals; archive classification left unverified"
        if total == 0:
            return WINDOW_STATE_NO_ANNOUNCEMENTS, None
        return WINDOW_STATE_EMPTY, None

    def resolve_org_id(
        self,
        stock_code: str,
        *,
        budget: ProviderAcquisitionBudget | None = None,
    ) -> str | None:
        """Official, budgeted org-id lookup for one stock code.

        One page of the same announcement query the legacy ``src.orgid`` module
        used, issued through ``_post_json`` so the request is streamed through
        the caller's ``ProviderAcquisitionBudget`` with ``timeout`` capped by
        the remaining deadline.  The category is deliberately empty, and a
        Beijing security is resolved from the official stock directory instead:
        identity only needs ``secCode`` → ``orgId``, the full-text index does not
        contain BSE codes, and restricting the query to annual reports made every
        listing younger than one annual report cycle fail
        ``org_id_unresolved`` (SID-G06).  ``None`` means the response did not
        unambiguously identify ``stock_code`` — a wrong security, several
        distinct org ids, or no match are all "unresolved"; the first record is
        never trusted.  Malformed payloads raise ``schema_drift`` and network
        problems keep their explicit ``CninfoApiError`` code/retryability.
        """
        code = self._current_bse_code(stock_code, budget)
        if market_column(code) == "bj":
            entry = self._stock_directory(budget).get(code)
            return entry[0] if entry is not None else None
        body = urlencode(
            {
                "pageNum": "1",
                "pageSize": "30",
                "tabName": "fulltext",
                "stock": f"{code},",
                "searchkey": code,
                "column": market_column(code),
                "category": "",
                "seDate": "",
                "isHLtitle": "true",
            }
        ).encode("utf-8")
        checkpoint("identity-query", "dispatching", stock_code=code, sent="unknown")
        payload = self._transport.post_json(body, budget=budget)
        _total, raw, _totalpages, _has_more = validated_page(payload)
        checkpoint("identity-query", "observed", stock_code=code, candidate_count=len(raw), sent="sent")
        matches: set[str] = set()
        for record in raw:
            if not isinstance(record, dict):
                raise CninfoApiError(
                    "identity record is not a JSON object",
                    error_code="schema_drift",
                    retryable=False,
                )
            if str(record.get("secCode") or "") != code:
                continue
            org_id = record.get("orgId")
            if isinstance(org_id, str) and org_id.strip():
                matches.add(org_id.strip())
        if len(matches) > 1:
            return None
        return matches.pop() if matches else None

    def _build_request_body(
        self,
        *,
        stock_code: str,
        org_id: str,
        document_kind: str,
        page_num: int,
        page_size: int,
        fiscal_year: int | None = None,
        se_date: str | None = None,
    ) -> bytes:
        sc = stock_code.strip()
        # Shanghai 6xx -> sse, Beijing 8/43/83/87/92 -> bj, otherwise Shenzhen.
        column = market_column(sc)
        category = _CATEGORY_PER_KIND.get(document_kind, "category_ndbg_szsh")
        if se_date is None:
            if document_kind == "prospectus" and fiscal_year is None:
                se_date = f"{_PROSPECTUS_EPOCH_START.isoformat()}~{_china_today().isoformat()}"
            else:
                # Annual reports for FY{N} are typically published in Mar-Apr of
                # FY{N+1}; use [fy-01-01, fy+1-12-31] window so independent clients
                # capture them. latest callers pass an explicit as-of window instead.
                if isinstance(fiscal_year, bool) or not isinstance(fiscal_year, int):
                    raise CninfoApiError(
                        "exact discovery requires an integer fiscal_year",
                        error_code="client_error",
                        retryable=False,
                    )
                se_date = f"{fiscal_year}-01-01~{fiscal_year + 1}-12-31"
        params = {
            "pageNum": str(page_num),
            "pageSize": str(page_size),
            "column": column,
            "tabName": "fulltext",
            "stock": f"{stock_code},{org_id}",
            "seDate": se_date,
            "category": category,
            "isHLtitle": "false" if document_kind == "prospectus" else "true",
        }
        if document_kind == "prospectus":
            params["searchkey"] = "招股说明书"
        return urlencode(params).encode("utf-8")

    def fetch_pdf(
        self,
        transport_url: str,
        staging_dir: Path,
        *,
        expected_filename: str | None = None,
        budget: ProviderAcquisitionBudget | None = None,
    ) -> FetchedPdf:
        return self._transport.fetch_pdf(
            transport_url, staging_dir, expected_filename=expected_filename, budget=budget,
        )


__all__ = [
    "CninfoAnnouncementClient", "CninfoAnnouncement", "CninfoApiError",
    "DiscoveryReport", "ANNOUNCEMENT_API_ENDPOINT", "TRANSPORT_HOSTS",
]

AnnounceMentApiEndpoint = ANNOUNCEMENT_API_ENDPOINT
