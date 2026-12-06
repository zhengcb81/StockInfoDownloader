"""Compatibility import for the owned adapters.mapping interface."""

from .stockinfo_dl.adapters.mapping import (
    JsonStorage,
    MappingManager,
    OrgIdCrawler,
    OrgIdMapping,
    log,
    standardize_stock_code,
)
__all__ = [
    "JsonStorage",
    "MappingManager",
    "OrgIdCrawler",
    "OrgIdMapping",
    "log",
    "standardize_stock_code",
]

