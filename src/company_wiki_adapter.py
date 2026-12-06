"""Compatibility import for the owned adapters.company_wiki_adapter interface."""

from .stockinfo_dl.adapters.company_wiki_adapter import (
    ADAPTER_NAME,
    ADAPTER_VERSION,
    AdapterDiscoveryRequest,
    AdapterError,
    DisclosureCandidate,
    MODE_EXACT,
    MODE_LATEST_AS_OF,
    OrgIdResolver,
    StagedDownloadReceipt,
    StockInfoCompanyWikiAdapter,
    asdict,
    clean_filename,
    matches_excluded,
    matches_keywords,
    report_metadata,
    timezone,
)
__all__ = [
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "AdapterDiscoveryRequest",
    "AdapterError",
    "DisclosureCandidate",
    "MODE_EXACT",
    "MODE_LATEST_AS_OF",
    "OrgIdResolver",
    "StagedDownloadReceipt",
    "StockInfoCompanyWikiAdapter",
    "asdict",
    "clean_filename",
    "matches_excluded",
    "matches_keywords",
    "report_metadata",
    "timezone",
]

