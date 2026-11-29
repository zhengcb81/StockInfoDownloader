"""Compatibility imports for the SID Playwright browser."""

from .stockinfo_dl.adapters.browser import PlaywrightBrowser
from .stockinfo_dl.domain.exceptions import BrowserDownloadError, BrowserError, PaginationError
