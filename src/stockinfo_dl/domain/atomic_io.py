"""Shared durable atomic file I/O, Windows retryable replace, and file locking."""

from __future__ import annotations

from contextlib import contextmanager, suppress
import importlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from typing import IO, Any, Callable, Iterator


_REPLACE_DELAYS = (0.02, 0.04, 0.08)
# Access denied (5), sharing violation (32), lock violation (33).
_WINDOWS_RETRYABLE_ERRORS = frozenset({5, 32, 33})


def _acquire(platform_lock: Any, stream: Any) -> None:
    """Take the byte-0 exclusive lock of the current platform's lock module."""
    if os.name == "nt":
        platform_lock.locking(stream.fileno(), platform_lock.LK_LOCK, 1)
    else:
        platform_lock.flock(stream.fileno(), platform_lock.LOCK_EX)


def _release(platform_lock: Any, stream: Any) -> None:
    """Release the byte-0 lock taken by :func:`_acquire`."""
    if os.name == "nt":
        platform_lock.locking(stream.fileno(), platform_lock.LK_UNLCK, 1)
    else:
        platform_lock.flock(stream.fileno(), platform_lock.LOCK_UN)


def native_path(path: Path, *, descendants: bool = False) -> Path:
    """Use the Win32 namespace for long paths or a whole subtree."""
    if os.name != "nt":
        return path
    absolute = os.path.abspath(path)
    extended = chr(92) * 2 + "?" + chr(92)
    if absolute.startswith(extended):
        return Path(absolute)
    if not descendants and len(absolute.encode("utf-16-le")) // 2 < 240:
        return path
    if absolute.startswith(chr(92) * 2):
        absolute = "UNC" + chr(92) + absolute[2:]
    return Path(extended + absolute)


def replace_file(
    source: Path,
    destination: Path,
    *,
    sleep_fn: Callable[[float], None] | None = None,
) -> None:
    """Publish on the same filesystem, retrying brief Windows sharing/lock failures."""
    native_source = native_path(source)
    native_destination = native_path(destination)
    wait = sleep if sleep_fn is None else sleep_fn
    for delay in _REPLACE_DELAYS:
        try:
            os.replace(native_source, native_destination)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in _WINDOWS_RETRYABLE_ERRORS:
                raise
            wait(delay)
        else:
            return
    os.replace(native_source, native_destination)


@contextmanager
def atomic_text(
    path: Path,
    *,
    encoding: str = "utf-8",
    newline: str | None = "\n",
    replace_fn: Callable[[Path, Path], None] | None = None,
) -> Iterator[IO[str]]:
    """Publish a complete UTF-8 text file with fsync or preserve the previous bytes."""
    target = native_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    publish = replace_file if replace_fn is None else replace_fn
    try:
        with NamedTemporaryFile(
            "w",
            encoding=encoding,
            newline=newline,
            dir=target.parent,
            prefix=".sid-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        # Read-only consumers can temporarily hold a non-sharing Windows handle.
        # A refused publication leaves all durable preexisting state untouched.
        publish(temporary, target)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


@contextmanager
def atomic_bytes(
    path: Path,
    *,
    replace_fn: Callable[[Path, Path], None] | None = None,
) -> Iterator[IO[bytes]]:
    """Publish a complete binary file with fsync or preserve the previous bytes."""
    target = native_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    publish = replace_file if replace_fn is None else replace_fn
    try:
        with NamedTemporaryFile(
            "wb",
            dir=target.parent,
            prefix=".sid-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        publish(temporary, target)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


@contextmanager
def exclusive_file(path: Path) -> Iterator[None]:
    """Serialize a short owner's read/modify/write; the OS frees the lock on exit."""
    lock = native_path(path.with_name(path.name + ".lock"))
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+b") as stream:
        stream.seek(0)
        # The locking module only exists on its own platform, so resolve it by
        # name: the type checker then sees the same code on Windows and POSIX.
        platform_lock: Any = importlib.import_module("msvcrt" if os.name == "nt" else "fcntl")
        _acquire(platform_lock, stream)
        try:
            yield
        finally:
            stream.seek(0)
            _release(platform_lock, stream)


__all__ = [
    "_REPLACE_DELAYS",
    "_WINDOWS_RETRYABLE_ERRORS",
    "atomic_bytes",
    "atomic_text",
    "exclusive_file",
    "native_path",
    "replace_file",
]
