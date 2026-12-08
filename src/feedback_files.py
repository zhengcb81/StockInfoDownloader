"""Compatibility import for the owned feedback.feedback_files interface."""

from .stockinfo_dl.feedback.feedback_files import (
    NamedTemporaryFile,
    atomic_bytes,
    atomic_text,
    exclusive_file,
    native_path,
    replace_file,
    sleep,
)
__all__ = [
    "NamedTemporaryFile",
    "atomic_bytes",
    "atomic_text",
    "exclusive_file",
    "native_path",
    "replace_file",
    "sleep",
]

