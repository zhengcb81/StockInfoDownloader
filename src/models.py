"""Compatibility import for the owned domain.models interface."""

from .stockinfo_dl.domain.models import (
    DownloadRequest,
    DownloadResult,
    LoadState,
    OrgIdMapping,
    Union,
    VerificationIssue,
    VerificationResult,
)
__all__ = [
    "DownloadRequest",
    "DownloadResult",
    "LoadState",
    "OrgIdMapping",
    "Union",
    "VerificationIssue",
    "VerificationResult",
]

