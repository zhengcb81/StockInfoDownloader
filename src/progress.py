"""Compatibility import for the owned cli.progress interface."""

from .stockinfo_dl.cli.progress import (
    ProgressTracker,
    log,
)
__all__ = [
    "ProgressTracker",
    "log",
]

