"""Compatibility import for the owned feedback.feedback_candidate_capture interface."""

from .stockinfo_dl.feedback.feedback_candidate_capture import (
    CAPTURE,
    CAPTURE_DIR,
    CAPTURE_ENV,
    CAPTURE_REF,
    IDENTITY,
    atomic_text,
    canonical_bytes,
    capture_missing_identity,
    cninfo_announcement_ref,
    digest,
    native_path,
    repaired_candidate,
    urlsplit,
)
__all__ = [
    "CAPTURE",
    "CAPTURE_DIR",
    "CAPTURE_ENV",
    "CAPTURE_REF",
    "IDENTITY",
    "atomic_text",
    "canonical_bytes",
    "capture_missing_identity",
    "cninfo_announcement_ref",
    "digest",
    "native_path",
    "repaired_candidate",
    "urlsplit",
]

