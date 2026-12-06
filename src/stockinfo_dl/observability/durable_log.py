"""Durable JSONL diagnostic events shared by every SID entry point.

The text sink in :mod:`stockinfo_dl.observability.logger` is optimised for
human-readable run logs.  Operational events need machine-readable records that
survive a crash, a full disk and a second process rotating at the same time.
This module owns that channel:

* one JSON object per line, written under the repo's cross-process file lock;
* ``os.fsync`` after every flushed record;
* rollover that defers (and keeps the current event) on a transient sharing
  violation instead of dropping it; and
* a fallback directory plus a deduplicated stderr warning when the primary
  directory is permanently unusable.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Mapping

from ..feedback.feedback_files import exclusive_file, native_path
from .redaction import redact

DEFAULT_MAX_BYTES = 1024 * 1024
DEFAULT_BACKUP_COUNT = 20
# Deployment-configurable sinks: primary first, then one diagnostic fallback.
ENV_LOG_DIR = "SID_DIAGNOSTIC_LOG_DIR"
ENV_FALLBACK_DIR = "SID_DIAGNOSTIC_FALLBACK_DIR"
EVENT_FILE = "diagnostics.jsonl"

_LOCK_ATTEMPTS = 5
_LOCK_RETRY_SECONDS = 0.01
_TRANSIENT_WINERRORS = frozenset({5, 32, 33})
# EDEADLK is what msvcrt reports when its bounded lock retries are exhausted:
# contention, not a permanent fault, so the event must still be written.
_TRANSIENT_ERRNOS = frozenset({errno.EAGAIN, errno.EACCES, errno.EBUSY, errno.EDEADLK})


def is_transient_lock_error(exc: OSError) -> bool:
    """A live reader or a concurrent writer may hold the file for a moment."""
    if getattr(exc, "winerror", None) in _TRANSIENT_WINERRORS:
        return True
    return exc.errno in _TRANSIENT_ERRNOS


def _stderr_warning(message: str) -> None:
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(redact(f"warning: {message}\n"))
        stream.flush()
    except (OSError, ValueError):
        return


class DurableJsonlLog:
    """Append durable JSONL events to one of two candidate files."""

    def __init__(
        self,
        target: Path,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
        fallback: Path | None = None,
        warn: Callable[[str], None] | None = None,
    ) -> None:
        self.target = Path(target)
        self.max_bytes = max_bytes
        self.backup_count = backup_count
        self.fallback = Path(fallback) if fallback is not None else None
        self.active = self.target
        self._warn = warn or _stderr_warning
        self._reported = False

    # -- public -----------------------------------------------------------
    def write(self, event: Mapping[str, Any]) -> bool:
        """Append one event; return ``False`` instead of raising on I/O failure."""
        payload = (
            json.dumps(dict(event), ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
        ).encode("utf-8")
        last_error: OSError | None = None
        for candidate in self._candidates():
            for attempt in range(_LOCK_ATTEMPTS):
                try:
                    self._append(candidate, payload)
                except OSError as exc:
                    last_error = exc
                    if not is_transient_lock_error(exc) or attempt == _LOCK_ATTEMPTS - 1:
                        break
                    # A peer holds the lock for a moment; the event is still ours
                    # to persist, so wait briefly instead of dropping it.
                    time.sleep(_LOCK_RETRY_SECONDS * (attempt + 1))
                    continue
                self.active = candidate
                return True
        reason = "no-candidate"
        if last_error is not None:
            reason = (
                f"{type(last_error).__name__}:errno={last_error.errno}"
                f":winerror={getattr(last_error, 'winerror', None)}"
            )
        self._diagnose(f"diagnostic event log unavailable ({reason})")
        return False

    # -- internals --------------------------------------------------------
    def _candidates(self) -> tuple[Path, ...]:
        if self.fallback is None or self.fallback == self.active:
            return (self.active,)
        if self.active == self.target:
            return (self.target, self.fallback)
        return (self.fallback, self.target)

    def _diagnose(self, message: str) -> None:
        # A permanent fault is reported once; a broken sink must not spam.
        if self._reported:
            return
        self._reported = True
        self._warn(message)

    def _append(self, target: Path, payload: bytes) -> None:
        target = native_path(target)
        with exclusive_file(target):
            try:
                size = target.stat().st_size
            except FileNotFoundError:
                # A peer finished rotating between the existence check and the
                # stat; the append below recreates the active file.
                size = 0
            if self.max_bytes > 0 and self.backup_count > 0 and size and size + len(payload) > self.max_bytes:
                try:
                    self._rotate(target)
                    size = 0
                except OSError as exc:
                    if not is_transient_lock_error(exc):
                        raise
                    # A reader (or a peer mid-rotation) holds the active file.
                    # Keep this record in the active file; the next write retries.
                    del size
            with target.open("ab+") as stream:
                stream.seek(0, os.SEEK_END)
                if stream.tell() > 0:
                    # A torn tail must not swallow the next record.
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        stream.write(b"\n")
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())

    def _rotate(self, target: Path) -> None:
        for index in range(self.backup_count - 1, 0, -1):
            source = target.with_name(f"{target.name}.{index}")
            if source.exists():
                try:
                    os.replace(source, target.with_name(f"{target.name}.{index + 1}"))
                except FileNotFoundError:
                    # A peer shifted this generation while we held the lock
                    # through the same family; its result is equivalent.
                    continue
        try:
            os.replace(target, target.with_name(f"{target.name}.1"))
        except FileNotFoundError:
            # A peer rotated the active file between our size check and this
            # move.  Nothing is lost: the append recreates the active file.
            return


def configured_log_dirs() -> tuple[Path | None, Path | None]:
    """Read the operator-configured primary and fallback diagnostic dirs."""
    primary = os.environ.get(ENV_LOG_DIR, "").strip()
    fallback = os.environ.get(ENV_FALLBACK_DIR, "").strip()
    return (
        Path(primary) if primary else None,
        Path(fallback) if fallback else None,
    )


def diagnostic_log() -> DurableJsonlLog | None:
    """Build the durable event sink for this deployment, if one is configured."""
    primary, fallback = configured_log_dirs()
    if primary is None:
        return None
    return DurableJsonlLog(
        primary / EVENT_FILE,
        fallback=fallback / EVENT_FILE if fallback is not None else None,
    )


def emit(event: Mapping[str, Any]) -> bool:
    """Write one operational event; a missing channel is simply ``False``."""
    sink = diagnostic_log()
    if sink is None:
        return False
    return sink.write(event)


__all__ = [
    "DEFAULT_BACKUP_COUNT",
    "DEFAULT_MAX_BYTES",
    "EVENT_FILE",
    "ENV_FALLBACK_DIR",
    "ENV_LOG_DIR",
    "DurableJsonlLog",
    "configured_log_dirs",
    "diagnostic_log",
    "emit",
    "is_transient_lock_error",
]
