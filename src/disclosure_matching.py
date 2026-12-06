"""Compatibility import for the owned domain.disclosure_matching interface."""

from .stockinfo_dl.domain.disclosure_matching import (
    matches_excluded,
    matches_keywords,
)
__all__ = [
    "matches_excluded",
    "matches_keywords",
]

