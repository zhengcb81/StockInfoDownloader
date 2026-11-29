"""Compatibility import for the owned adapters.downloader interface."""

from .stockinfo_dl.adapters.downloader import (
    BrowserDownloadError,
    BrowserError,
    DownloadError,
    DownloadRequest,
    DownloadResult,
    FailedDownloadLogger,
    LoadState,
    Lock,
    MappingManager,
    OrgIdError,
    PaginationError,
    PlaywrightBrowser,
    StockDownloader,
    VerificationIssue,
    VerificationResult,
    atomic_text,
    checkpoint,
    clean_filename,
    exception_types,
    exclusive_file,
    log,
    matches_excluded,
    matches_keywords,
    native_path,
    redact,
)

from .stockinfo_dl.feedback.download_failure_journal import FailedDownloadLogger, read_failed_records
