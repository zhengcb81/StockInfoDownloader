"""Coordinate CNINFO discovery, identity resolution and selected downloads."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from .cninfo_http import ANNOUNCEMENT_API_ENDPOINT, TRANSPORT_HOSTS, CninfoHttpTransport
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

# Official periodic categories differ. Quarterly discovery covers both Q1
# and Q3; existing title/period filters select the requested report.
_CATEGORY_PER_KIND = {
    "annual_report": "category_ndbg_szsh",
    "semi_annual_report": "category_bndbg_szsh",
    "quarterly_report": "category_yjdbg_szsh;category_sjdbg_szsh",
}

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
        self._transport = CninfoHttpTransport(
            user_agent=user_agent, timeout_seconds=timeout_seconds,
            announcement_endpoint=announcement_endpoint or ANNOUNCEMENT_API_ENDPOINT,
        )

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
    ) -> tuple[list[CninfoAnnouncement], LoadState]:
        """Discover announcements for one bounded window (list compat entry).

        Same discovery logic as :meth:`discover_announcements_report`; this
        historical two-tuple projection keeps its strict transport contract:
        transport interruptions, budget exhaustion and unusable responses
        raise their typed errors instead of returning partial coverage.
        ``as_of_date is None`` keeps the historical exact behaviour: one
        ``[fy-01-01, fy+1-12-31]`` window filtered on the requested year.
        ``as_of_date`` selects the latest mode: a single multi-natural-year
        window ending at ``as_of_date``.  ``max_pages=None`` (the default)
        reads the window to the end; an explicit cap stops with the records
        read so far and never raises.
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
    ) -> DiscoveryReport:
        """Discover announcements and report honest coverage facts.

        Returns a :class:`DiscoveryReport` whose ``records`` are the deduplicated
        valid announcements and whose coverage fields distinguish "the queried
        window is empty" from "the read did not finish".  When the caller's
        budget runs out, the transport breaks mid-read, or the upstream keeps
        repeating one page, the records seen so far are returned with
        ``coverage_partial=True`` and a stable ``coverage_reason`` instead of an
        exception.  ``window_state`` classifies a confirmed-empty read as
        ``window_empty`` (CNINFO has announcements, with no match for the
        requested window and filters) or ``no_announcements`` (CNINFO's
        date-unrestricted history contains no announcements for the company).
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
        lenient: bool,
    ) -> DiscoveryReport:
        """One shared pagination engine for exact and latest windows.

        Pagination, invalid-row skipping and cross-page deduplication are
        owned here so every entry point (report, list, adapter, legacy) sees
        identical results.  Upstream total/header contradictions are recorded
        as diagnostics — they never abort a read or discard already-parsed
        pages.
        """
        if as_of_date is not None:
            try:
                as_of = date.fromisoformat(as_of_date)
            except (TypeError, ValueError) as exc:
                raise CninfoApiError(
                    f"as_of_date must be an ISO calendar date: {as_of_date!r}",
                    error_code="client_error",
                    retryable=False,
                ) from exc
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
        else:
            if isinstance(fiscal_year, bool) or not isinstance(fiscal_year, int):
                raise CninfoApiError(
                    "exact discovery requires an integer fiscal_year",
                    error_code="client_error",
                    retryable=False,
                )
            se_date = f"{fiscal_year}-01-01~{fiscal_year + 1}-12-31"

            def parse_page(raw_json: dict) -> tuple[list[CninfoAnnouncement], PageMeta]:
                records, _state, meta = filter_page(
                    raw_json,
                    stock_code=stock_code,
                    document_kind=document_kind,
                    fiscal_year=fiscal_year,
                )
                return records, meta

            body_year = fiscal_year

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
            if meta.total == 0 and covered_raw > meta.total:
                # A later page collapsing to zero contradicts records already
                # received; keep the parsed pages and stop honestly.
                reason = COVERAGE_CONFLICTING_HEADER
                diagnostics.append(
                    f"page {page_num}: upstream declared zero records contradicting "
                    f"{covered_raw} raw record(s) already received"
                )
                break
            if meta.total == 0:
                if meta.has_more or (meta.totalpages is not None and meta.totalpages > 1):
                    reason = COVERAGE_CONFLICTING_HEADER
                    diagnostics.append(
                        f"page {page_num}: upstream declared zero records but "
                        f"hasMore={meta.has_more}, totalpages={meta.totalpages}"
                    )
                    break
                complete = True
                break
            final_page = meta.totalpages is not None and page_num >= meta.totalpages
            if not meta.has_more:
                if covered_raw >= meta.total:
                    if not final_page and meta.totalpages is not None:
                        diagnostics.append(
                            f"page {page_num}: hasMore=false with all {meta.total} "
                            f"declared raw record(s) received although upstream "
                            f"declared totalpages={meta.totalpages}"
                        )
                    complete = True
                    break
                if final_page or meta.raw_count == 0:
                    reason = COVERAGE_SHORT_READ
                    diagnostics.append(
                        f"page {page_num}: hasMore=false with only "
                        f"{covered_raw}/{meta.total} declared raw record(s) received"
                    )
                    break
                # hasMore=false contradicts the upstream's own declaration that
                # more records and pages exist.  Keep paging with a diagnostic
                # instead of discarding what the remaining pages may hold
                # (SID-G03); a following empty page stops the read honestly.
                diagnostics.append(
                    f"page {page_num}: hasMore=false although {covered_raw}/{meta.total} "
                    f"declared raw record(s) received and totalpages={meta.totalpages}; "
                    "continuing"
                )
            elif meta.raw_count == 0:
                reason = COVERAGE_SHORT_READ
                diagnostics.append(
                    f"page {page_num}: upstream announced another page but returned no rows"
                )
                break
            elif final_page:
                reason = COVERAGE_CONFLICTING_HEADER
                diagnostics.append(
                    f"page {page_num}: final declared page reached with hasMore=true "
                    f"and {covered_raw}/{meta.total} raw record(s) received"
                )
                break
            # Otherwise the upstream still declares more pages: keep paging.
        records = [records_by_id[key] for key in order]
        if not complete:
            state = fail_state if not records else LoadState.READY
        elif not records:
            state = LoadState.CONFIRMED_EMPTY
        else:
            state = LoadState.READY
        window_state: str | None = None
        if complete and not records:
            window_state, probe_diagnostic = self._probe_window_state(
                stock_code=stock_code,
                org_id=org_id,
                budget=budget,
            )
            if probe_diagnostic is not None:
                diagnostics.append(probe_diagnostic)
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
        sc = stock_code.lstrip()
        column = "sse" if sc.startswith("6") else "szse"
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
        the remaining deadline.  ``None`` means the response did not
        unambiguously identify ``stock_code`` — a wrong security, several
        distinct org ids, or no match are all "unresolved"; the first record is
        never trusted.  Malformed payloads raise ``schema_drift`` and network
        problems keep their explicit ``CninfoApiError`` code/retryability.
        """
        body = urlencode(
            {
                "pageNum": "1",
                "pageSize": "30",
                "tabName": "fulltext",
                "stock": f"{stock_code},",
                "searchkey": stock_code,
                "column": "sse" if stock_code.startswith("6") else "szse",
                "category": "category_ndbg_szsh;",
                "seDate": "",
                "isHLtitle": "true",
            }
        ).encode("utf-8")
        checkpoint("identity-query", "dispatching", stock_code=stock_code, sent="unknown")
        payload = self._transport.post_json(body, budget=budget)
        _total, raw, _totalpages, _has_more = validated_page(payload)
        checkpoint("identity-query", "observed", stock_code=stock_code, candidate_count=len(raw), sent="sent")
        matches: set[str] = set()
        for record in raw:
            if not isinstance(record, dict):
                raise CninfoApiError(
                    "identity record is not a JSON object",
                    error_code="schema_drift",
                    retryable=False,
                )
            if str(record.get("secCode") or "") != stock_code:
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
        sc = stock_code.lstrip()
        # Shanghai stock codes start with 6; everything else defaults to Shenzhen.
        column = "sse" if sc.startswith("6") else "szse"
        category = _CATEGORY_PER_KIND.get(document_kind, "category_ndbg_szsh")
        if se_date is None:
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
            "isHLtitle": "true",
        }
        return urlencode(params).encode("utf-8")

    def fetch_pdf(
        self,
        transport_url: str,
        staging_dir: Path,
        *,
        expected_filename: str | None = None,
        budget: ProviderAcquisitionBudget | None = None,
    ) -> Path:
        return self._transport.fetch_pdf(
            transport_url, staging_dir, expected_filename=expected_filename, budget=budget,
        )


__all__ = [
    "CninfoAnnouncementClient", "CninfoAnnouncement", "CninfoApiError",
    "DiscoveryReport", "ANNOUNCEMENT_API_ENDPOINT", "TRANSPORT_HOSTS",
]

AnnounceMentApiEndpoint = ANNOUNCEMENT_API_ENDPOINT
