"""Compatibility import for the owned domain.exceptions interface."""

from .stockinfo_dl.domain.exceptions import (
    BrowserDownloadError,
    BrowserError,
    ConfigError,
    DownloadError,
    DownloaderError,
    MappingError,
    OrgIdError,
    PaginationError,
)
__all__ = [
    "BrowserDownloadError",
    "BrowserError",
    "ConfigError",
    "DownloadError",
    "DownloaderError",
    "MappingError",
    "OrgIdError",
    "PaginationError",
]

