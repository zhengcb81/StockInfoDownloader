"""Compatibility import for the owned adapters.cninfo_identity interface."""

from .stockinfo_dl.adapters.cninfo_identity import (
    LocalOrgIdCache,
    OrgIdIdentityResolver,
    candidate_paths,
    log,
    standardize_stock_code,
)
__all__ = [
    "LocalOrgIdCache",
    "OrgIdIdentityResolver",
    "candidate_paths",
    "log",
    "standardize_stock_code",
]

