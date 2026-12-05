"""Compatibility import for the owned adapters.orgid interface."""

from .stockinfo_dl.adapters.orgid import (
    CninfoAnnouncementClient,
    CninfoApiError,
    OrgIdCrawler,
    PlaywrightBrowser,
    log,
    standardize_stock_code,
)
__all__ = [
    "CninfoAnnouncementClient",
    "CninfoApiError",
    "OrgIdCrawler",
    "PlaywrightBrowser",
    "log",
    "standardize_stock_code",
]

