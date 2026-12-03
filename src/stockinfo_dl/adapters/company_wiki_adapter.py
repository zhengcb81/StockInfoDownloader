"""Typed, staging-only CNINFO adapter for company-wiki.

This module deliberately does not choose company-wiki canonical paths.  It
discovers official disclosure identities and downloads one selected asset only
to a caller-allocated staging directory.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import hashlib
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import parse_qs, urlparse

from ..domain import constants as C
from ..domain.report_metadata import report_metadata
from ..domain.disclosure_contract import (
    ADAPTER_NAME, ADAPTER_VERSION, AdapterDiscoveryRequest, AdapterError, DisclosureCandidate, MODE_EXACT,
    MODE_LATEST_AS_OF, StagedDownloadReceipt,
)
from .cninfo_api import LATEST_WINDOW_YEARS, CninfoAnnouncementClient
from .cninfo_identity import OrgIdIdentityResolver
from ..domain.cninfo_records import CninfoApiError, DiscoveryReport
from ..domain.disclosure_matching import matches_excluded, matches_keywords
from ..domain.string_utils import clean_filename

if TYPE_CHECKING:
    from ..ports.acquisition_budget import ProviderAcquisitionBudget


class BorrowedResources(Protocol):
    """Optional pre-existing caller lifecycle, for legacy injected adapters."""

    def cleanup(self) -> None: ...


class OrgIdResolver(Protocol):
    """``resolve_org_id(stock_code, *, budget=None)`` identity seam."""

    def resolve_org_id(
        self,
        stock_code: str,
        *,
        budget: "ProviderAcquisitionBudget | None" = None,
    ) -> str | None: ...


def _first_query_value(query: dict[str, list[str]], *names: str) -> str | None:
    folded = {key.casefold(): value for key, value in query.items()}
    for name in names:
        values = folded.get(name.casefold())
        if values and values[0].strip():
            return values[0].strip()
    return None


def _announcement_identity(source_url: str) -> tuple[str, str]:
    parsed = urlparse(source_url)
    query = parse_qs(parsed.query)
    announcement_id = _first_query_value(
        query,
        "announcementId",
        "announcement_id",
        "docId",
        "documentId",
    )
    if announcement_id:
        return announcement_id, "announcement_id"
    digest = hashlib.sha256(source_url.encode("utf-8")).hexdigest()
    return digest, "derived_from_url_hash"


def _filing_date(source_url: str) -> str | None:
    query = parse_qs(urlparse(source_url).query)
    raw = _first_query_value(query, "announcementTime", "announcementDate", "date")
    if raw is None:
        return None
    normalized = raw.strip().replace("/", "-")
    if re.fullmatch(r"\d{8}", normalized):
        normalized = f"{normalized[:4]}-{normalized[4:6]}-{normalized[6:]}"
    # Real cninfo announcementTime may carry HH:MM[:SS]; canonicalize to date only.
    try:
        parsed = datetime.fromisoformat(normalized)
        return parsed.date().isoformat()
    except ValueError:
        pass
    try:
        parsed = date.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed.isoformat()


# company-wiki 专用 filing request 的默认排除词：仅当调用方未传
# excluded_keywords（None，即默认值）时生效；显式传 () 或自定义元组即完全
# 接管，可读回年报摘要（SID-G02）。
_DEFAULT_EXCLUDED_TOKENS: tuple[str, ...] = ("摘要",)

# Historical private name, kept as a re-export so existing callers and tests
# keep working.  The decision itself lives in the pure domain module so the
# announcement API can use it without importing this adapter.
_report_metadata = report_metadata


class StockInfoCompanyWikiAdapter:
    """API-first CNINFO adapter.

    CW-2.27F / Phase 5: discover() exclusively calls ``CninfoAnnouncementClient``
    (official announcement JSON API) rather than the historical SPA scraper
    (``_navigate_to_stock_page / _switch_tab / _get_links``). ``fetch()`` uses
    the API client's HTTPS PDF transport (``*.part`` + atomic rename) instead
    of the Playwright browser download path.
    """

    name = ADAPTER_NAME
    version = ADAPTER_VERSION

    def __init__(
        self,
        downloader: "BorrowedResources | None" = None,
        *,
        cninfo_client: "CninfoAnnouncementClient | None" = None,
        identity_resolver: OrgIdResolver | None = None,
        latest_window_years: int = LATEST_WINDOW_YEARS,
    ):
        self.downloader = downloader
        if cninfo_client is None:

            cninfo_client = CninfoAnnouncementClient(
                latest_window_years=latest_window_years
            )
        self._cninfo_client = cninfo_client
        if identity_resolver is None:
            identity_resolver = OrgIdIdentityResolver(client=cninfo_client)
        self._identity_resolver = identity_resolver

    def _resolve_org_id(
        self,
        stock_code: str,
        acquisition_budget: "ProviderAcquisitionBudget | None",
    ) -> str:
        """request org_id → read-only local cache → budgeted official query.

        Identity is resolved before any announcement query, so an unresolved
        security fails as an identity error instead of a "covered but empty"
        discovery.  The official lookup runs on the caller's budget: bytes and
        deadline keep accruing across identity and announcements, and the
        legacy ``downloader.mapping`` / browser path is never used.
        """
        try:
            org_id = self._identity_resolver.resolve_org_id(
                stock_code, budget=acquisition_budget
            )
        except CninfoApiError as exc:
            raise AdapterError(
                f"cninfo_identity failed: {exc.error_code}: {exc}",
                code=exc.error_code,
                retryable=exc.retryable,
            ) from exc
        if not org_id:
            raise AdapterError(
                f"cannot resolve org_id for {stock_code}",
                code="org_id_unresolved",
                retryable=False,
            )
        return org_id

    def discover(
        self,
        request: AdapterDiscoveryRequest,
        *,
        acquisition_budget: ProviderAcquisitionBudget | None = None,
    ) -> tuple[DisclosureCandidate, ...]:
        """Historical list compat entry: candidates only.

        The underlying logic is identical to :meth:`discover_with_coverage`;
        callers that also need honest coverage facts should call that entry
        directly.
        """
        candidates, _coverage = self.discover_with_coverage(
            request, acquisition_budget=acquisition_budget
        )
        return candidates

    def discover_with_coverage(
        self,
        request: AdapterDiscoveryRequest,
        *,
        acquisition_budget: ProviderAcquisitionBudget | None = None,
    ) -> tuple[tuple[DisclosureCandidate, ...], DiscoveryReport]:
        """Discover candidates and return them with the discovery report.

        The report carries the queried window, page facts, skipped/duplicate
        counts, completeness and a stable coverage reason, so callers can tell
        "the queried window is empty" from "the read did not finish".  A fully
        read window with no matching candidate returns an empty tuple instead
        of an error (SID-G04).
        """
        if not isinstance(request, AdapterDiscoveryRequest):
            raise TypeError("request must be AdapterDiscoveryRequest")
        if request.org_id:
            org_id = request.org_id
        else:
            org_id = self._resolve_org_id(request.stock_code, acquisition_budget)

        latest = request.mode == MODE_LATEST_AS_OF
        # ``__post_init__`` requires an ISO as_of_date in latest mode; the
        # fallback only keeps the comparisons below typed as plain strings.
        as_of_date = request.as_of_date or ""
        try:
            call_args: dict[str, Any] = {
                "stock_code": request.stock_code,
                "org_id": org_id,
                "document_kind": request.document_kind,
                "max_pages": request.max_pages,
            }
            if latest:
                # latest never narrows on the caller's fiscal_year hint; the
                # real year only comes back from the announcement metadata.
                call_args["as_of_date"] = request.as_of_date
                if request.fiscal_period:
                    call_args["fiscal_period"] = request.fiscal_period
                if request.form_type:
                    call_args["form_type"] = request.form_type
            else:
                call_args["fiscal_year"] = request.fiscal_year
            if acquisition_budget is not None:
                call_args["budget"] = acquisition_budget
            try:
                report = self._cninfo_client.discover_announcements_report(**call_args)
            except AttributeError:
                # Compatibility client without the report entry: same logic,
                # projected onto the legacy two-tuple reply.
                records, state = self._cninfo_client.discover_announcements(**call_args)
                report = DiscoveryReport.from_compat(records, state)
        except CninfoApiError as exc:
            raise AdapterError(
                f"cninfo_api_discover failed: {exc.error_code}: {exc}",
                code=exc.error_code,
                retryable=exc.retryable,
            ) from exc

        # Exclusion keywords (SID-G02): None keeps the adapter's safe default;
        # an explicit tuple — including the empty tuple — is the caller's own
        # choice and is applied verbatim.
        if request.excluded_keywords is None:
            effective_excluded = _DEFAULT_EXCLUDED_TOKENS
        else:
            effective_excluded = tuple(dict.fromkeys(request.excluded_keywords))

        candidates: dict[str, DisclosureCandidate] = {}
        for record in report.records:
            if record.sec_code != request.stock_code:
                continue
            title = record.title
            if matches_excluded(title, effective_excluded):
                continue
            if request.allowed_keywords and not matches_keywords(
                title, list(request.allowed_keywords)
            ):
                continue
            if latest:
                if not title.strip():
                    continue
                if not record.adjunct_url.strip():
                    continue
                if record.filing_date > as_of_date:
                    continue
            kind, year, form_type, fiscal_period, amended = _report_metadata(
                title,
                category=request.document_kind,
                filing_date=record.filing_date,
            )
            # Defense-in-depth: API client already filtered on kind+year, but
            # the adapter re-validates to make double-distance from upstream
            # schema drift.
            if kind != request.document_kind:
                continue
            if year is None:
                # Never invent a fiscal year the announcement does not state
                # and its category + filing date cannot uniquely attribute;
                # exact mode equally rejects it because its year is mandatory.
                continue
            if not latest and year != request.fiscal_year:
                continue
            if request.fiscal_period and fiscal_period != request.fiscal_period:
                continue
            if request.form_type and form_type != request.form_type:
                continue
            candidate_id = f"cninfo:{record.announcement_id}"
            candidate = DisclosureCandidate(
                candidate_id=candidate_id,
                provider="cninfo",
                provider_document_id=record.announcement_id,
                identity_method="announcement_id",
                market="CN",
                entity=request.stock_code,
                title=title,
                source_url=record.detail_url,  # human-openable official detail page
                document_kind=kind,
                form_type=form_type,
                filing_date=record.filing_date,
                fiscal_year=year,
                fiscal_period=fiscal_period,
                language="zh-CN",
                amended=amended,
                transport_url=record.transport_url,  # opaque to company-wiki
                security_id=record.sec_code,
            )
            prior = candidates.get(candidate_id)
            if prior is None:
                candidates[candidate_id] = candidate
            elif prior != candidate:
                # Two payloads for one announcement id: fail loudly instead of
                # letting dict assignment silently keep whichever came last.
                raise AdapterError(
                    f"conflicting announcement payloads for {candidate_id}: "
                    "duplicate records disagree on their content",
                    code="schema_drift",
                    retryable=False,
                )
        result = tuple(candidates[key] for key in sorted(candidates))
        # A fully read window with no matching candidate is a normal,
        # confirmed-empty answer (SID-G04): the report's window_state and
        # total_declared distinguish "the window has no announcement of this
        # kind" from "the company published nothing of any kind".
        return result, report

    def fetch(
        self,
        candidate: DisclosureCandidate,
        staging_dir: Path,
        *,
        acquisition_budget: ProviderAcquisitionBudget | None = None,
    ) -> StagedDownloadReceipt:
        if not isinstance(candidate, DisclosureCandidate):
            raise TypeError("candidate must be DisclosureCandidate")
        if not isinstance(staging_dir, Path):
            raise TypeError("staging_dir must be pathlib.Path")
        if not candidate.transport_url:
            raise AdapterError(
                "candidate missing transport_url",
                code="candidate_missing_transport",
                retryable=False,
            )
        staging_dir.mkdir(parents=True, exist_ok=True)
        allocated = staging_dir.resolve(strict=True)
        safe_title = clean_filename(candidate.title)[:120] or "document"
        safe_id = clean_filename(candidate.provider_document_id)[:80]
        safe_filename = f"{safe_id}__{safe_title}.pdf"

        try:
            fetch_args: dict[str, Any] = {
                "transport_url": candidate.transport_url,
                "staging_dir": allocated,
                "expected_filename": safe_filename,
            }
            if acquisition_budget is not None:
                fetch_args["budget"] = acquisition_budget
            staged_path = self._cninfo_client.fetch_pdf(**fetch_args)
        except CninfoApiError as exc:
            # Carry the upstream identity through the adapter boundary.  A bare
            # AdapterError made the CLI fall back to
            # ``upstream_unavailable/retryable=true`` for permanent failures
            # such as a rejected host or a non-PDF body.
            raise AdapterError(
                f"cninfo_transport failed: {exc.error_code}: {exc}",
                code=exc.error_code,
                retryable=exc.retryable,
            ) from exc

        # Resolve symlinked/case paths for staging edge check.
        try:
            resolved = staged_path.resolve(strict=True)
            resolved.relative_to(allocated)
        except ValueError as exc:
            raise AdapterError(
                "derived destination escaped staging",
                code="staging_escape",
                retryable=False,
            ) from exc

        stat = resolved.stat()
        if stat.st_size <= C.MIN_FILE_SIZE:
            raise AdapterError(
                "staged file is too small",
                code="content_too_small",
                retryable=False,
            )
        with resolved.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise AdapterError(
                    "staged file failed PDF magic validation",
                    code="pdf_magic_invalid",
                    retryable=False,
                )
        digest = hashlib.sha256()
        with resolved.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return StagedDownloadReceipt(
            candidate_id=candidate.candidate_id,
            provider=candidate.provider,
            provider_document_id=candidate.provider_document_id,
            source_url=candidate.source_url,
            staged_path=str(resolved),
            content_sha256=digest.hexdigest(),
            byte_size=stat.st_size,
            mime_type="application/pdf",
            retrieved_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            http_status=200,
            adapter_name=self.name,
            adapter_version=self.version,
        )


__all__ = [
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "AdapterDiscoveryRequest",
    "AdapterError",
    "DisclosureCandidate",
    "OrgIdResolver",
    "StagedDownloadReceipt",
    "StockInfoCompanyWikiAdapter",
]
