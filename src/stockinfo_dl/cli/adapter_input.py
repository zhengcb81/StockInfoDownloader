"""Decode the public standalone CNINFO CLI's payload and arguments."""

import json
from pathlib import Path
from typing import Any

from ..domain.disclosure_contract import (
    AdapterDiscoveryRequest,
    DisclosureCandidate,
    normalize_iso_date,
)
from ..observability.logger import DiagnosticArgumentParser


def argument_parser() -> DiagnosticArgumentParser:
    parser = DiagnosticArgumentParser(prog="stockinfo-company-wiki-adapter")
    parser.add_argument("action", choices=("discover", "fetch"))
    parser.add_argument("--config")
    parser.add_argument("--staging-dir", type=Path)
    return parser


def parse_payload(raw: str) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("stdin payload must be a JSON object")
    return value


def decode_candidate(value: dict[str, Any]) -> DisclosureCandidate:
    return DisclosureCandidate(
        candidate_id=value["candidate_id"],
        provider=value["provider"],
        provider_document_id=value["provider_document_id"],
        identity_method=value["identity_method"],
        market=value["market"],
        entity=value["entity"],
        title=value["title"],
        source_url=value["source_url"],
        document_kind=value["document_kind"],
        form_type=value["form_type"],
        filing_date=value["filing_date"],
        fiscal_year=value.get("fiscal_year"),
        fiscal_period=value.get("fiscal_period"),
        language=value["language"],
        amended=value["amended"],
        transport_url=value.get("transport_url", ""),
        security_id=value.get("security_id"),
    )


def decode_discovery(
    value: dict[str, Any], *, default_max_pages: int | None = None
) -> AdapterDiscoveryRequest:
    """Validate the CWP request **before** any provider/browser is constructed.

    ``mode``/``as_of_date``/``fiscal_period``/``form_type`` are optional wire
    fields added by G4-SID-LATEST.  A missing or ``null`` ``mode`` keeps the
    historical exact semantics; ``latest_as_of`` additionally requires a real
    calendar ``as_of_date`` and may leave ``fiscal_year`` null.  The compact
    ``YYYYMMDD`` date form is normalized to ISO here instead of being rejected
    (SID-G08).  Unknown modes and malformed dates fail here, so the CLI never
    starts a provider for a request it cannot honour.

    ``default_max_pages`` caps the page walk; ``None`` (the default) reads the
    configured window to the end (SID-G03).  A caller-chosen cap stops with
    the records read so far instead of failing.
    """
    security_id = value.get("security_id")
    if not isinstance(security_id, str) or not security_id.strip():
        raise ValueError("security_id is required for CN discovery")
    mode = value.get("mode")
    mode = "exact" if mode is None else mode
    normalized_mode = mode.strip().lower() if isinstance(mode, str) else mode
    raw_kind = value.get("document_kind")
    normalized_kind = raw_kind.strip().lower() if isinstance(raw_kind, str) else ""
    fiscal_year = value.get("fiscal_year")
    if normalized_mode == "exact":
        if fiscal_year is None:
            if normalized_kind != "prospectus":
                # Historical message kept for legacy exact callers.
                raise ValueError("fiscal_year is required for CN discovery")
        elif isinstance(fiscal_year, bool) or not isinstance(fiscal_year, int):
            # Historical message kept for legacy exact callers.
            raise ValueError("fiscal_year is required for CN discovery")
    raw_as_of = value.get("as_of_date")
    as_of_date = None if raw_as_of is None else normalize_iso_date(raw_as_of)
    raw_since = value.get("discovery_since_date")
    discovery_since_date = (
        None
        if raw_since is None
        else normalize_iso_date(raw_since, field_name="discovery_since_date")
    )
    # Optional provider-local hint.  company-wiki never sends it; when it is
    # present the adapter skips the downloader's org-id resolution path.
    return AdapterDiscoveryRequest(
        stock_code=security_id,
        stock_name=value["entity"],
        document_kind=value["document_kind"],
        fiscal_year=fiscal_year,
        org_id=value.get("org_id"),
        suffix="periodicReports",
        max_pages=default_max_pages,
        mode=mode,
        as_of_date=as_of_date,
        fiscal_period=value.get("fiscal_period"),
        form_type=value.get("form_type"),
        discovery_since_date=discovery_since_date,
        provider_document_id=value.get("provider_document_id"),
    )
