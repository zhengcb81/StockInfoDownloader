"""Local file operations shared by SID's download and feedback paths.

The canonical implementation lives in :mod:`stockinfo_dl.domain.atomic_io`.
This module re-exports the historical surface so existing callers and tests
keep working unchanged.
"""

from __future__ import annotations

from contextlib import contextmanager
import os as os
from pathlib import Path
from tempfile import NamedTemporaryFile as NamedTemporaryFile
from time import sleep
from typing import IO, Iterator

from ..domain import atomic_io as _atomic_io
from ..domain.atomic_io import (
    _REPLACE_DELAYS as _REPLACE_DELAYS,
    _WINDOWS_RETRYABLE_ERRORS as _WINDOWS_RETRYABLE_ERRORS,
    exclusive_file as exclusive_file,
    native_path as native_path,
)


def replace_file(source: Path, destination: Path) -> None:
    """Publish on the same filesystem, retrying brief Windows sharing/lock failures."""
    _atomic_io.replace_file(source, destination, sleep_fn=sleep)


@contextmanager
def atomic_text(path: Path) -> Iterator[IO[str]]:
    """Publish a complete UTF-8 file or preserve the previous bytes."""
    with _atomic_io.atomic_text(path, replace_fn=replace_file) as stream:
        yield stream


@contextmanager
def atomic_bytes(path: Path) -> Iterator[IO[bytes]]:
    """Publish a complete binary file or preserve the previous bytes."""
    with _atomic_io.atomic_bytes(path, replace_fn=replace_file) as stream:
        yield stream


__all__ = [
    "NamedTemporaryFile",
    "_REPLACE_DELAYS",
    "_WINDOWS_RETRYABLE_ERRORS",
    "atomic_bytes",
    "atomic_text",
    "exclusive_file",
    "native_path",
    "os",
    "replace_file",
    "sleep",
]
