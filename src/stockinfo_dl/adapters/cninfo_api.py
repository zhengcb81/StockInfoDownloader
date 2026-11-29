"""Coordinate CNINFO discovery, identity resolution and selected downloads."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from .cninfo_http import ANNOUNCEMENT_API_ENDPOINT, TRANSPORT_HOSTS, CninfoHttpTransport
from ..domain import constants as C
from ..domain.cninfo_records import (
    CninfoAnnouncement, CninfoApiError, filter_latest_page, filter_page, validated_page,
)
from ..domain.transport_states import LoadState
from ..observability.runtime_steps import checkpoint
from ..ports.acquisition_budget import ProviderAcquisitionBudget


# latest windows start on Jan 1 of ``as_of.year - LATEST_WINDOW_YEARS``.
LATEST_WINDOW_YEARS = 2

# Official periodic categories differ. Quarterly discovery covers both Q1
# and Q3; existing title/period filters select the requested report.
_CATEGORY_PER_KIND = {
    "annual_report": "category_ndbg_szsh",
    "semi_annual_report": "category_bndbg_szsh",
    "quarterly_report": "category_yjdbg_szsh;category_sjdbg_szsh",
}


class CninfoAnnouncementClient:
    """Resolve identities and list disclosures using one owned CNINFO transport."""

    def __init__(
        self,
        *,
        user_agent: str = C.USER_AGENTS[0],
        timeout_seconds: float = 20.0,
        announcement_endpoint: str | None = None,
    ) -> None:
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
        max_pages: int = 5,
        budget: ProviderAcquisitionBudget | None = None,
        as_of_date: str | None = None,
        fiscal_period: str | None = None,
        form_type: str | None = None,
    ) -> tuple[list[CninfoAnnouncement], LoadState]:
        """Discover announcements for one bounded window.

        ``as_of_date is None`` keeps the historical exact behaviour: one
        ``[fy-01-01, fy+1-12-31]`` window filtered on the requested year.
        ``as_of_date`` selects the latest mode: a single three-natural-year
        window ending at ``as_of_date``, completeness proven from raw API
        totals, and a non-retryable ``discovery_incomplete`` when the page cap
        cannot prove full coverage.
        """
        if as_of_date is not None:
            return self._discover_latest(
                stock_code=stock_code,
                org_id=org_id,
                document_kind=document_kind,
                as_of_date=as_of_date,
                fiscal_period=fiscal_period,
                form_type=form_type,
                max_pages=max_pages,
                budget=budget,
            )
        if isinstance(fiscal_year, bool) or not isinstance(fiscal_year, int):
            raise CninfoApiError(
                "exact discovery requires an integer fiscal_year",
                error_code="client_error",
                retryable=False,
            )
        records: list[CninfoAnnouncement] = []
        state = LoadState.INFRASTRUCTURE_FAIL  # default; overridden by valid response
        covered_raw = 0
        for page_num in range(1, max(max_pages, 1) + 1):
            body = self._build_request_body(
                stock_code=stock_code,
                org_id=org_id,
                document_kind=document_kind,
                fiscal_year=fiscal_year,
                page_num=page_num,
                page_size=30,
            )
            checkpoint("announcement-page", "dispatching", page=page_num, sent="unknown")
            raw_json = self._transport.post_json(body, budget=budget)
            page_records, page_state, meta = filter_page(
                raw_json,
                stock_code=stock_code,
                document_kind=document_kind,
                fiscal_year=fiscal_year,
            )
            checkpoint("announcement-page", "observed", page=page_num,
                       candidate_count=meta.raw_count, sent="sent")
            if page_state == LoadState.READY:
                state = LoadState.READY
                records.extend(page_records)
            elif page_state == LoadState.CONFIRMED_EMPTY:
                if not records:
                    state = LoadState.CONFIRMED_EMPTY
            covered_raw += meta.raw_count
            # Pagination follows raw API totals, never a page whose metadata
            # filter happened to return zero records.
            if meta.totalpages is not None and meta.totalpages > 0:
                if page_num >= meta.totalpages:
                    break
            if meta.raw_count == 0 and not meta.has_more:
                break
            if not meta.has_more and covered_raw >= meta.total:
                break
        return records, state

    def _discover_latest(
        self,
        *,
        stock_code: str,
        org_id: str,
        document_kind: str,
        as_of_date: str,
        fiscal_period: str | None,
        form_type: str | None,
        max_pages: int,
        budget: ProviderAcquisitionBudget | None,
    ) -> tuple[list[CninfoAnnouncement], LoadState]:
        try:
            as_of = date.fromisoformat(as_of_date)
        except (TypeError, ValueError) as exc:
            raise CninfoApiError(
                f"as_of_date must be an ISO calendar date: {as_of_date!r}",
                error_code="client_error",
                retryable=False,
            ) from exc
        window_start = date(as_of.year - LATEST_WINDOW_YEARS, 1, 1)
        cutoff = as_of.isoformat()
        se_date = f"{window_start.isoformat()}~{cutoff}"
        page_cap = max(max_pages, 1)

        records: list[CninfoAnnouncement] = []
        covered_raw = 0
        total_declared: int | None = None
        pages_read = 0
        complete = False
        for page_num in range(1, page_cap + 1):
            body = self._build_request_body(
                stock_code=stock_code,
                org_id=org_id,
                document_kind=document_kind,
                fiscal_year=None,
                page_num=page_num,
                page_size=30,
                se_date=se_date,
            )
            checkpoint("announcement-page", "dispatching", page=page_num, sent="unknown")
            raw_json = self._transport.post_json(body, budget=budget)
            try:
                page_records, meta = filter_latest_page(
                    raw_json,
                    stock_code=stock_code,
                    document_kind=document_kind,
                    cutoff=cutoff,
                    fiscal_period=fiscal_period,
                    form_type=form_type,
                )
            except CninfoApiError as exc:
                if exc.error_code != "schema_drift":
                    raise
                # The page is structurally unusable, so coverage of this window
                # can no longer be proven. Report it as an honest gap rather
                # than as a normal (possibly stale) result.
                raise CninfoApiError(
                    f"discovery_incomplete: window {se_date} page {page_num} "
                    f"could not be interpreted: {exc}",
                    error_code="discovery_incomplete",
                    retryable=False,
                ) from exc
            checkpoint("announcement-page", "observed", page=page_num,
                       candidate_count=meta.raw_count, sent="sent")
            pages_read += 1
            if total_declared is None:
                total_declared = meta.total
            elif meta.total != total_declared:
                raise CninfoApiError(
                    f"discovery_incomplete: window {se_date} page {page_num} "
                    f"totalRecordNum {meta.total} disagrees with {total_declared}",
                    error_code="discovery_incomplete",
                    retryable=False,
                )
            covered_raw += meta.raw_count
            records.extend(page_records)
            final_page = meta.totalpages is not None and page_num >= meta.totalpages
            covered_total = covered_raw >= meta.total
            if final_page or covered_total:
                # Terminal pagination facts must agree. A final page alone
                # does not prove that all declared records were received.
                if (
                    covered_raw != meta.total
                    or meta.has_more
                    or (meta.totalpages is not None and page_num < meta.totalpages)
                ):
                    raise CninfoApiError(
                        f"discovery_incomplete: window {se_date} page {page_num} "
                        f"has conflicting completion metadata: covered "
                        f"{covered_raw}/{meta.total}, totalpages={meta.totalpages}, "
                        f"hasMore={meta.has_more}",
                        error_code="discovery_incomplete",
                        retryable=False,
                    )
                complete = True
                break
            if meta.raw_count == 0 and not meta.has_more:
                break
        if not complete:
            raise CninfoApiError(
                f"discovery_incomplete: window {se_date} covered "
                f"{covered_raw}/{total_declared} raw records in {pages_read} "
                f"page(s) under a {page_cap} page cap",
                error_code="discovery_incomplete",
                retryable=False,
            )
        if not records:
            return records, LoadState.CONFIRMED_EMPTY
        return records, LoadState.READY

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
    "ANNOUNCEMENT_API_ENDPOINT", "TRANSPORT_HOSTS",
]

AnnounceMentApiEndpoint = ANNOUNCEMENT_API_ENDPOINT
